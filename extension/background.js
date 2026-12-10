// ONE definition of what kind of thing an item is, shared with the
// injected content script. See classify.js.
importScripts('classify.js');
const ALARM_NAME = 'nexora-auto-sync';
const KEEPALIVE_ALARM = 'nexora-keepalive';

// Every Brightspace instance, whoever hosts it, serves its app under /d2l/ and
// exposes the same /d2l/api/le/ REST API. That path is the reliable signal --
// the domain is not, because most universities self-host on their own.
const D2L_PATH = /\/d2l\//i;
const DEFAULT_ORIGIN = '';

// A student should never have to type this. It is still editable under
// Advanced for anyone running their own copy.
const DEFAULT_API_BASE = 'https://uni-helper-project.onrender.com';

const clean = value => String(value ?? '').replace(/\s+/g, ' ').trim();
// An IANA name like "America/Toronto", or '' where Intl is unavailable. The
// server validates it and ignores anything it cannot resolve.
const browserTimezone = () => {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; }
  catch (_) { return ''; }
};
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function getConfig() {
  const v = await chrome.storage.sync.get([
    'apiBase', 'token', 'autoSyncEnabled', 'intervalMinutes', 'brightspaceOrigin',
    'includeFinished', 'importScope', 'importTerm'
  ]);
  // Nexora imports EVERYTHING, always. The choice used to be the student's,
  // and it was the wrong thing to ask: a term named once stayed named, so a
  // choice made in first year quietly kept every later term out of the app --
  // and nothing said so, because a sync that imports nothing looks exactly
  // like one that worked. The dashboard already opens on the current term and
  // keeps the rest a click away, so "everything" costs a student nothing.
  // The stored keys are still written so a downgrade to 3.4 behaves.
  const scope = 'all';
  return {
    apiBase: String(v.apiBase || DEFAULT_API_BASE).replace(/\/$/, ''),
    token: String(v.token || ''),
    autoSyncEnabled: v.autoSyncEnabled !== false,
    intervalMinutes: Math.max(15, Number(v.intervalMinutes) || 30),
    brightspaceOrigin: normalizeOrigin(v.brightspaceOrigin || DEFAULT_ORIGIN),
    includeFinished: true,
    importScope: scope,
    importTerm: ''
  };
}

function normalizeOrigin(value) {
  try {
    return new URL(String(value || '')).origin;
  } catch (_) {
    return DEFAULT_ORIGIN;   // '' until the student's own Brightspace is seen
  }
}

// Has the student granted us their university's domain? Needed for background
// sync; a click on the toolbar icon covers the active tab on its own.
async function hasOriginPermission(origin) {
  if (!origin) return false;
  try {
    return await chrome.permissions.contains({ origins: [`${origin}/*`] });
  } catch (_) {
    return false;
  }
}

// A Manifest V3 worker is collected after roughly thirty seconds without an
// event, and a full sync runs for minutes. Touching an extension API on an
// interval resets that timer, so a sync survives the popup closing and the
// student clicking elsewhere. Held only while work is genuinely in flight.
let keepAliveTimer = null;
let keepAliveDepth = 0;

function holdWorkerAwake() {
  keepAliveDepth += 1;
  if (!keepAliveTimer) {
    keepAliveTimer = setInterval(() => {
      chrome.runtime.getPlatformInfo().catch(() => {});
    }, 20000);
    // setInterval lives inside the worker, so it dies with the very worker it
    // was supposed to keep alive -- which is why a sync still stopped when the
    // popup was closed. An alarm is held by Chrome, not by the worker: it
    // fires whether or not the worker is running, and starts one if it is not.
    chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.5 });
  }
}

function releaseWorker() {
  keepAliveDepth = Math.max(0, keepAliveDepth - 1);
  if (keepAliveDepth === 0 && keepAliveTimer) {
    clearInterval(keepAliveTimer);
    keepAliveTimer = null;
    chrome.alarms.clear(KEEPALIVE_ALARM).catch(() => {});
  }
}

/* ---- resuming a sync the worker did not live to finish ----
   Closing the popup does not stop the work, but a collected worker does, and
   nothing then restarted it: the student saw "Ready to sync" on reopening and
   reasonably concluded it had given up. The marker below outlives the worker,
   and the keepalive alarm is what notices and picks the sync back up. */
const SYNC_GIVE_UP_MS = 20 * 60 * 1000;

async function markSyncInFlight(trigger) {
  await chrome.storage.local.set({ syncInFlight: { trigger, startedAt: Date.now() } });
}
async function clearSyncInFlight() {
  await chrome.storage.local.remove('syncInFlight');
}
async function resumeSyncIfDropped() {
  if (keepAliveDepth > 0) return;            // this worker is already on it
  const { syncInFlight } = await chrome.storage.local.get('syncInFlight');
  if (!syncInFlight) return;
  if (Date.now() - Number(syncInFlight.startedAt || 0) > SYNC_GIVE_UP_MS) {
    await clearSyncInFlight();
    await setStatus({ running: false, phase: 'error', error: 'The sync was interrupted and did not finish. Open Brightspace and sync again.' });
    return;
  }
  // Already-scanned courses are cheap the second time -- scanCourseDirect
  // compares against what the server holds -- so restarting the whole run is
  // simpler and safer than trying to resume from a saved index.
  try { await syncAllCourses(syncInFlight.trigger || 'resumed'); }
  catch (_) { /* setStatus in runSyncAllCourses has already recorded why */ }
}

// Chrome tears the popup down the instant the permission prompt appears, so the
// `await chrome.permissions.request(...)` in popup.js never resumes. The
// student pressed Allow, saw nothing happen, and had to open the popup and
// press Import a second time -- on the very first thing anyone does with this
// extension. The popup writes down what it was about to do; this finishes it.
const PENDING_IMPORT_MS = 5 * 60 * 1000;

chrome.permissions.onAdded.addListener(added => {
  finishPendingImport(added).catch(() => {});
});

async function finishPendingImport(added) {
  const { pendingImport } = await chrome.storage.local.get('pendingImport');
  if (!pendingImport?.origin) return;
  if (Date.now() - Number(pendingImport.at || 0) > PENDING_IMPORT_MS) {
    await chrome.storage.local.remove('pendingImport');
    return;
  }
  // Only act on the grant we actually asked for. Chrome fires this for any
  // permission the student adds, including from the extensions page.
  const origins = added?.origins || [];
  if (origins.length && !origins.some(o => String(o).startsWith(pendingImport.origin))) return;

  // Claim it before doing anything: on the platforms where the popup survives
  // the prompt, it is racing us, and two concurrent runs would walk every
  // course twice against the university's servers.
  await chrome.storage.local.remove('pendingImport');
  const { syncStatus } = await chrome.storage.local.get('syncStatus');
  if (syncStatus?.running) return;

  holdWorkerAwake();
  try {
    if (pendingImport.kind === 'canvas') {
      await setStatus({ running: true, phase: 'finding-courses', error: '' });
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      await syncCanvasThroughSession(tab);
      return;
    }
    await chrome.storage.sync.set({ brightspaceOrigin: pendingImport.origin });
    await setStatus({ running: true, phase: 'finding-courses', error: '' });
    await discoverCourses();
    await syncAllCourses('permission-granted');
  } catch (error) {
    await setStatus({ running: false, phase: 'error', error: error?.message || String(error) });
  } finally {
    releaseWorker();
  }
}

async function notify(title, message) {
  // The popup is usually gone by the time a sync finishes; without this the
  // student has no way to know it worked.
  try {
    await chrome.notifications.create({
      type: 'basic',
      iconUrl: chrome.runtime.getURL('icons/icon128.png'),
      title,
      message,
      priority: 0
    });
  } catch (_) {}
}

async function setStatus(patch) {
  const old = await chrome.storage.local.get(['syncStatus']);
  const syncStatus = { ...(old.syncStatus || {}), ...patch };
  await chrome.storage.local.set({ syncStatus, lastSync: new Date().toISOString() });
  await updateBadge(syncStatus);
}

async function updateBadge(status) {
  try {
    if (status.running) {
      await chrome.action.setBadgeText({ text: '…' });
      await chrome.action.setBadgeBackgroundColor({ color: '#5b5ce2' });
    } else if (status.connectionExpired || status.error) {
      await chrome.action.setBadgeText({ text: '!' });
      await chrome.action.setBadgeBackgroundColor({ color: '#c0392b' });
    } else {
      await chrome.action.setBadgeText({ text: '' });
    }
  } catch (_) {}
}

async function api(path, options = {}) {
  const cfg = await getConfig();
  if (!cfg.apiBase || !cfg.token) throw new Error('Configure the Nexora URL and extension key first.');
  const response = await fetch(`${cfg.apiBase}${path}`, {
    method: options.method || 'GET',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${cfg.token}`
    },
    body: options.body ? JSON.stringify(options.body) : undefined
  });
  let data = {};
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(data.error || `Nexora returned ${response.status}`);
  return data;
}

/* What KIND of failure this was, in the server's vocabulary.
   The extension classifies (it is the only thing that can see a missing tab
   or a refused permission) and the SERVER writes the sentence, which is the
   rule the whole extension follows -- and here it also means the wording of
   what to do about a failing sync can be corrected on a deploy instead of
   waiting on a Web Store review. */
function troubleCode(error) {
  const text = String((error && error.message) || '');
  if (error && error.code === 'AUTH_EXPIRED') return 'expired';
  if (/connection expired|sign in again/i.test(text)) return 'expired';
  if (/open your university|in a tab/i.test(text)) return 'no_tab';
  if (/permission|allow/i.test(text)) return 'permission';
  if (/extension key|does not recognise|401/i.test(text)) return 'token';
  if (/failed to fetch|networkerror|timed out|econn/i.test(text)) return 'network';
  return 'server';
}

/* Report a sync that never reached any other endpoint, and take back the
   sentence to show. Never allowed to throw: a reporter that breaks the error
   path is worse than the error, and this runs inside a catch. */
async function reportSyncFailure(error) {
  try {
    const answer = await api('/api/sync/failed', {
      method: 'POST',
      body: { code: troubleCode(error), message: String((error && error.message) || '').slice(0, 300) }
    });
    return (answer && answer.trouble) || null;
  } catch (_) {
    return null;
  }
}

async function brightspaceFetch(path, options = {}) {
  const cfg = await getConfig();
  const origin = normalizeOrigin(options.origin || cfg.brightspaceOrigin);
  const url = new URL(path, origin).href;
  const response = await fetch(url, {
    method: options.method || 'GET',
    credentials: 'include',
    redirect: 'follow',
    cache: 'no-store',
    headers: {
      Accept: options.accept || 'application/json, text/plain, */*',
      ...(options.headers || {})
    }
  });

  const finalUrl = response.url || url;
  const contentType = response.headers.get('content-type') || '';
  if (response.status === 401 || response.status === 403 || /\/login|\/d2l\/login/i.test(finalUrl)) {
    const error = new Error('Brightspace connection expired. Open Brightspace and sign in again.');
    error.code = 'AUTH_EXPIRED';
    throw error;
  }
  if (!response.ok) throw new Error(`Brightspace returned ${response.status} for ${new URL(url).pathname}`);
  return { response, contentType, finalUrl, origin };
}

async function brightspaceJson(path, origin) {
  const { response, contentType, finalUrl } = await brightspaceFetch(path, { origin, accept: 'application/json' });
  if (!/json/i.test(contentType)) {
    const text = await response.text();
    if (/sign in|login|authenticate/i.test(text.slice(0, 6000))) {
      const error = new Error('Brightspace connection expired. Open Brightspace and sign in again.');
      error.code = 'AUTH_EXPIRED';
      throw error;
    }
    throw new Error(`Expected JSON but received ${contentType || 'unknown content type'} at ${finalUrl}`);
  }
  return response.json();
}

function withBookmark(path, bookmark) {
  const separator = path.includes('?') ? '&' : '?';
  return `${path}${separator}bookmark=${encodeURIComponent(bookmark)}`;
}

// Mirrors content.js's fetchAllPages: the background/direct-session sync path hits the same
// bookmark-paginated dropbox/quiz/news endpoints, so it needs the same cursor-following fix
// or large courses silently lose everything past page one here too.
async function brightspaceJsonAllPages(path, origin, { maxPages = 40 } = {}) {
  const merged = [];
  let nextPath = path;
  let pages = 0;
  while (nextPath && pages < maxPages) {
    const data = await brightspaceJson(nextPath, origin);
    pages++;
    const pageItems = listFromPaged(data);
    merged.push(...pageItems);
    const pagingInfo = data?.PagingInfo || data?.pagingInfo || null;
    const hasMore = !!(pagingInfo && (pagingInfo.HasMoreItems || pagingInfo.hasMoreItems));
    const bookmark = pagingInfo && (pagingInfo.Bookmark || pagingInfo.bookmark);
    nextPath = hasMore && bookmark ? withBookmark(path, bookmark) : null;
    if (hasMore && bookmark && pageItems.length === 0) break;
  }
  return { items: merged, pages, truncated: pages >= maxPages };
}

// Canvas, for students whose university forbids them a token. The browser can
// read what the server cannot, so the extension fetches and the server parses.
async function syncCanvasThroughSession(tab) {
  holdWorkerAwake();
  try {
    if (!tab?.id) throw new Error('Open Canvas in a tab first.');
    await ensureBrightspaceContentScript(tab);   // same injection, any LMS page

    const collected = await chrome.tabs.sendMessage(tab.id, { type: 'NEXORA_CANVAS_COLLECT' });
    if (!collected?.ok) throw new Error(collected?.error || 'Could not read Canvas from this page.');

    const result = await api('/api/canvas/ingest', {
      method: 'POST',
      body: { base_url: collected.base_url, pages: collected.pages }
    });
    await chrome.storage.local.set({ lastFullSync: Date.now() });
    return result;
  } finally {
    releaseWorker();
  }
}


async function findBrightspaceTab() {
  // Look at every open tab and pick the one that is actually Brightspace,
  // whatever domain the university runs it on. A tab sitting on /d2l/home or
  // deeper wins over one merely parked on the login page.
  const tabs = await chrome.tabs.query({});
  const candidates = tabs.filter(t => D2L_PATH.test(t.url || ''));
  if (!candidates.length) return null;
  return candidates.find(t => /\/d2l\/(home|le|lms)\b/i.test(t.url || ''))
      || candidates.find(t => t.active)
      || candidates[0];
}

async function pingBrightspaceContentScript(tabId) {
  try {
    const result = await chrome.tabs.sendMessage(tabId, { type: 'NEXORA_CONTENT_PING' });
    return result?.ok === true;
  } catch (_) {
    return false;
  }
}

async function ensureBrightspaceContentScript(tab) {
  if (!tab?.id) throw new Error('Brightspace tab is unavailable.');
  if (await pingBrightspaceContentScript(tab.id)) return;
  try {
    // Brightspace puts My Courses in a widget iframe, so the top document alone
    // is the one place the course cards are guaranteed not to be.
    await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true },
      files: ['classify.js', 'content.js']
    });
  } catch (error) {
    const origin = normalizeOrigin(tab.url);
    if (origin && !(await hasOriginPermission(origin))) {
      throw new Error(`Nexora needs your permission for ${origin}. Open the Nexora Sync popup while that tab is in front and press "Allow this Brightspace".`);
    }
    throw new Error(`Nexora could not activate on this Brightspace page: ${error?.message || 'script injection failed'}`);
  }
  for (let attempt = 0; attempt < 8; attempt++) {
    if (await pingBrightspaceContentScript(tab.id)) return;
    await sleep(250);
  }
  throw new Error('Nexora activated on Brightspace, but the page did not respond. Refresh Brightspace once and try again.');
}

async function sendToBrightspace(message, retries = 2) {
  const tab = await findBrightspaceTab();
  if (!tab) throw new Error('Open your university\'s Brightspace in a tab and sign in, then try again.');
  let lastError;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      await ensureBrightspaceContentScript(tab);
      return await chrome.tabs.sendMessage(tab.id, message);
    } catch (error) {
      lastError = error;
      if (attempt < retries) {
        await sleep(500 + attempt * 500);
        try { await chrome.tabs.reload(tab.id); } catch (_) {}
        await sleep(900);
      }
    }
  }
  throw new Error(`Could not communicate with Brightspace: ${lastError?.message || 'unknown error'}`);
}

async function discoverCourses() {
  holdWorkerAwake();
  try {
    return await runDiscoverCourses();
  } finally {
    releaseWorker();
  }
}


async function runDiscoverCourses() {
  const tab = await findBrightspaceTab();
  if (!tab) throw new Error('Open your university\'s Brightspace My Courses page and sign in first.');
  const origin = normalizeOrigin(tab.url);
  await chrome.storage.sync.set({ brightspaceOrigin: origin });

  const config = await getConfig();
  const result = await sendToBrightspace({
    type: 'NEXORA_DISCOVER_COURSES',
    // Always every term. See getConfig.
    scope: 'all',
    term: '',
    includeFinished: true
  });
  if (!result?.ok) throw new Error(result?.error || 'Brightspace course discovery failed.');
  const courses = result.courses || [];
  // replace lets the server drop courses an earlier sync stored that the
  // student's current choice does not include -- otherwise picking one term
  // only ever adds to the pile. `complete` is false when discovery fell back
  // to reading the page, which sees a single term tab and must never be
  // treated as the whole picture.
  const imported = await api('/api/sync/courses', {
    method: 'POST',
    body: { courses, replace: true, complete: result.complete === true, origin }
  });
  await chrome.storage.local.set({ detectedCourses: courses });
  // found is what the page offered, stored is what Nexora now holds. They differ
  // when two sections share a course code or a course carries a removal
  // tombstone, and showing the first while the dashboard shows the second is
  // what produced "62 here, 60 there".
  const courseDiscovery = { found: courses.length, ...imported, term: result.term || '' };
  await setStatus({
    phase: 'courses-imported',
    courseDiscovery,
    connectionExpired: false,
    error: ''
  });
  return { courses, imported, courseDiscovery, term: result.term || '' };
}

function htmlToText(value) {
  if (!value) return '';
  const html = typeof value === 'string' ? value : value.Html || value.Text || value.html || value.text || '';
  return clean(String(html)
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, ' ')
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, ' ')
    .replace(/<br\s*\/?\s*>/gi, '\n')
    .replace(/<\/p\s*>/gi, '\n')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'")
  ).slice(0, 120000);
}

function dateValue(value) {
  if (!value) return '';
  if (typeof value === 'string') return value;
  return clean(value.Date || value.date || value.StartDate || value.startDate || '');
}

// An empty href is not a link. `new URL('', base)` resolves to the BASE -- the
// Brightspace front page here, and whatever page the scraper happened to be on
// in the content script -- and that string is truthy, so a topic with no URL of
// its own linked somewhere real and completely unrelated. Found by running this
// against a topic that has no Url; a link that confidently opens the wrong
// thing is the same class of failure as a wrong date.
function absolute(origin, href) {
  if (!String(href || '').trim()) return '';
  try { return new URL(href, origin).href; } catch (_) { return ''; }
}

// moduleContext is the module/folder breadcrumb the item lives under. See content.js for the
// full rationale — the item's own title alone was missing lecture material filed under a
// numbered folder, and loose "assignment"/"quiz" keyword matches were duplicating real
// dropbox/quiz entries with unrelated instructions/rubric pages.
function itemUid(courseId, type, id, fallback) {
  return clean(`${courseId}|${type}|${id || fallback}`).slice(0, 255);
}

function fileInfoFromTopic(topic, course, version, origin) {
  const url = topic.Url || topic.URL || topic.ContentUrl || topic.ContentURL || topic.Location || '';
  const absoluteUrl = absolute(origin, url);
  const title = clean(topic.Title || topic.Name || 'Untitled content');
  const extension = ((title.match(/\.([a-z0-9]{1,8})\b/i) || absoluteUrl.match(/\.([a-z0-9]{1,8})(?:$|[?#])/i) || [])[1] || '').toLowerCase();
  const topicId = topic.Id || topic.TopicId || topic.Identifier || '';
  // D2L's own viewer for this topic. The API `/file` endpoint below is for a
  // fetch carrying the student's session; opening it as a link answers
  // `{ Errors: [ {Message: "Forbidden"} ] }` on a blank page, which is what
  // every lecture link in Nexora used to do.
  const viewUrl = topicId ? `${origin}/d2l/le/content/${course.source_uid}/viewContent/${topicId}/View` : '';
  const downloadUrl = topicId ? `${origin}/d2l/api/le/${version}/${course.source_uid}/content/topics/${topicId}/file` : '';
  // D2L's own download route, read out of the markup of D2L's own content page
  // rather than invented, and the only one of the three that actually SAVES the
  // file. Measured on a real Carleton lecture (ELEC2501, topic 4894237):
  //   topics/files/download/<id>/DirectFileTopicDownload -> 200 application/pdf,
  //                                        Content-Disposition: attachment  <- saves
  //   topic.Url (/content/enforced/.../Lecture_3.pdf)    -> 200, no disposition,
  //                                        so the browser opens its PDF viewer
  //   api/le/<v>/<ou>/content/topics/<id>/file           -> fine as a fetch,
  //                                        Forbidden as a top-level navigation
  // Gated on D2L's OWN TypeIdentifier: a topic is just as often an HTML page, a
  // link or a quiz, and this route means nothing for those -- the old code
  // preferred the API endpoint for EVERY topic with an id, which is why a
  // stored link says nothing about whether the item is a file.
  const fileUrl = (topicId && /^file$/i.test(clean(topic.TypeIdentifier || '')))
    ? `${origin}/d2l/le/content/${course.source_uid}/topics/files/download/${topicId}/DirectFileTopicDownload`
    : '';
  // classify_url keeps the extension-bearing URL. classifyContent reads the file
  // extension off the link, and the download route carries no ".pdf" -- handing it
  // the download URL would file every lecture as a `page`.
  return { source_url: fileUrl || absoluteUrl || viewUrl, classify_url: absoluteUrl || viewUrl,
           view_url: viewUrl, download_url: downloadUrl, file_name: title, file_ext: extension };
}

function flattenToc(toc, course, version, origin) {
  const items = [];
  const seen = new Set();   // walking every child array can reach a node twice
  const walk = (nodes, parentPath = []) => {
    if (!Array.isArray(nodes)) return;
    for (const node of nodes) {
      const title = clean(node.Title || node.Name || 'Untitled');
      const id = node.Id || node.ModuleId || node.TopicId || node.Identifier || title;
      const isModule = Array.isArray(node.Modules) || Array.isArray(node.Topics) || Number(node.Type) === 0 || /module/i.test(clean(node.Type));
      if (isModule) {
        const nextPath = title ? [...parentPath, title] : parentPath;
        // All four, not `Modules || Children`. An empty array is TRUTHY in
        // JavaScript, so a module carrying `Modules: []` alongside a filled
        // `Children` walked the empty one and the whole subtree vanished --
        // silently, with no error and no count to notice it by. Reported as
        // "sometimes it doesn't even put the lecture at all". Duplicates are
        // collapsed by source_uid below, so walking all four is free.
        walk(node.Modules || [], nextPath);
        walk(node.Children || [], nextPath);
        walk(node.Topics || [], nextPath);
        walk(node.Content || [], nextPath);
        continue;
      }
      const file = fileInfoFromTopic(node, course, version, origin);
      const activity = node.ActivityType || node.TypeIdentifier || node.Type || '';
      const moduleContext = parentPath.join(' › ');
      const uid = itemUid(course.source_uid, 'content', id, file.source_url || title);
      if (seen.has(uid)) continue;                  // every child array is walked now
      seen.add(uid);
      items.push({
        course: course.code,
        source_uid: uid,
        title,
        content_type: classifyContent(title, file.classify_url, activity, moduleContext),
        source_url: file.source_url || file.view_url,
        download_url: file.download_url,
        file_name: file.file_name,
        file_ext: file.file_ext,
        module_name: moduleContext,
        content_text: htmlToText(node.Description || node.Body || node.Instructions || ''),
        published_at: dateValue(node.StartDate || node.LastModifiedDate || node.ModifiedDate),
        smart_sync: true
      });
    }
  };
  walk(Array.isArray(toc) ? toc : toc.Modules || toc.Items || toc.Content || toc.Objects || []);
  return items;
}

function listFromPaged(data) {
  if (Array.isArray(data)) return data;
  return data?.Objects || data?.Items || data?.Results || data?.objects || data?.items || [];
}

function assignmentItems(data, course, origin) {
  return listFromPaged(data).map(row => {
    const id = row.Id || row.FolderId || row.Identifier || row.Name;
    const title = clean(row.Name || row.Title || 'Assignment');
    return {
      course: course.code,
      source_uid: itemUid(course.source_uid, 'assignment', id, title),
      title,
      content_type: 'assignment',
      // Exactly where D2L's OWN Assignments list sends a student. Verified
      // signed in against two real Carleton courses: every folder in
      // folders_list.d2l links to folder_submit_files.d2l, and that page
      // opens the assignment.
      //
      // This briefly built `/d2l/le/dropbox/<ou>/<db>/View` instead, on the
      // theory that the upload form is the "action" endpoint. That route does
      // not exist at Carleton -- it redirects to /d2l/error/404 -- so it broke
      // every assignment link on the dashboard. A folder that accepts no file
      // still answers "Internal Error" here, but D2L's own list links there
      // too, so that is Brightspace's behaviour and not ours to invent around.
      source_url: `${origin}/d2l/lms/dropbox/user/folder_submit_files.d2l`
        + `?db=${encodeURIComponent(id)}&grpid=0&isprv=0&bp=0&ou=${course.source_uid}`,
      module_name: clean(row.Category?.Name || row.CategoryName || 'Assignments'),
      content_text: htmlToText(row.Instructions || row.Description || ''),
      published_at: dateValue(row.DueDate || row.EndDate || row.StartDate),
      due_at: dateValue(row.DueDate),
      smart_sync: true
    };
  }).filter(x => x.title);
}

function quizItems(data, course, origin) {
  return listFromPaged(data).map(row => {
    const id = row.QuizId || row.Id || row.Identifier || row.Name;
    const title = clean(row.Name || row.Title || 'Quiz');
    return {
      course: course.code,
      source_uid: itemUid(course.source_uid, 'quiz', id, title),
      title,
      content_type: 'quiz',
      source_url: `${origin}/d2l/lms/quizzing/user/quiz_summary.d2l?qi=${encodeURIComponent(id)}&ou=${course.source_uid}`,
      module_name: clean(row.Category?.Name || row.CategoryName || 'Quizzes'),
      content_text: htmlToText(row.Description || row.Header || ''),
      published_at: dateValue(row.StartDate || row.DueDate || row.EndDate),
      due_at: dateValue(row.DueDate || row.EndDate),
      smart_sync: true
    };
  }).filter(x => x.title);
}

function announcementItems(data, course, origin) {
  return listFromPaged(data).map(row => {
    const id = row.Id || row.NewsItemId || row.Identifier || row.Title;
    const title = clean(row.Title || row.Name || 'Announcement');
    return {
      course: course.code,
      source_uid: itemUid(course.source_uid, 'announcement', id, title),
      title,
      content_type: 'announcement',
      source_url: `${origin}/d2l/lms/news/main.d2l?ou=${course.source_uid}`,
      module_name: 'Announcements',
      content_text: htmlToText(row.Body || row.Content || row.Description || ''),
      published_at: dateValue(row.StartDate || row.CreatedDate || row.LastModifiedDate),
      smart_sync: true
    };
  }).filter(x => x.title);
}

async function detectApiVersions(origin) {
  const candidates = [];
  try {
    const versions = await brightspaceJson('/d2l/api/versions/', origin);
    const rows = Array.isArray(versions) ? versions : versions?.Versions || versions?.versions || [];
    for (const row of rows) {
      const product = clean(row.ProductCode || row.productCode || row.Product || '').toLowerCase();
      const version = clean(row.LatestVersion || row.Version || row.version || '');
      if (version && (!product || /le|lp/.test(product))) candidates.push(version);
    }
  } catch (_) {}
  for (const version of ['1.96', '1.95', '1.90', '1.82', '1.75', '1.74', '1.67', '1.60', '1.50', '1.48', '1.44']) {
    if (!candidates.includes(version)) candidates.push(version);
  }
  return candidates;
}

async function firstWorking(builders, versions, origin) {
  const errors = [];
  for (const version of versions) {
    for (const build of builders) {
      const path = build(version);
      try { return { data: await brightspaceJson(path, origin), version, path }; }
      catch (error) {
        if (error.code === 'AUTH_EXPIRED') throw error;
        errors.push(`${path}: ${error.message}`);
      }
    }
  }
  throw new Error(errors.slice(-4).join(' | ') || 'No compatible endpoint found');
}

async function scanCourseDirect(course, origin) {
  const versions = await detectApiVersions(origin);
  const diagnostics = { versionsTried: versions.slice(0, 10), endpoints: {}, errors: {}, truncated: {} };
  const items = [];
  let successfulSections = 0;

  // 'content' (lectures) is a single-shot fetch — D2L's TOC endpoint returns the whole module
  // tree in one response. The other three are bookmark-paginated list endpoints, so they need
  // to follow the cursor via brightspaceJsonAllPages or courses with more than one page of
  // assignments/quizzes/announcements quietly lose everything past page one.
  const sections = [
    ['content', [v => `/d2l/api/le/${v}/${course.source_uid}/content/toc`], (data, v) => flattenToc(data, course, v, origin), false],
    ['assignments', [v => `/d2l/api/le/${v}/${course.source_uid}/dropbox/folders/`], items => assignmentItems(items, course, origin), true],
    ['quizzes', [v => `/d2l/api/le/${v}/${course.source_uid}/quizzes/`], items => quizItems(items, course, origin), true],
    ['announcements', [v => `/d2l/api/le/${v}/${course.source_uid}/news/`], items => announcementItems(items, course, origin), true]
  ];

  for (const [name, builders, transform, paginated] of sections) {
    try {
      if (paginated) {
        let result = null;
        const errors = [];
        for (const version of versions) {
          for (const build of builders) {
            const path = build(version);
            try { result = { ...(await brightspaceJsonAllPages(path, origin)), path }; break; }
            catch (error) {
              if (error.code === 'AUTH_EXPIRED') throw error;
              errors.push(`${path}: ${error.message}`);
            }
          }
          if (result) break;
        }
        if (!result) throw new Error(errors.slice(-4).join(' | ') || 'No compatible endpoint found');
        diagnostics.endpoints[name] = result.path;
        diagnostics.truncated[name] = result.truncated;
        const rows = transform(result.items);
        items.push(...rows);
        successfulSections++;
        diagnostics[`${name}Count`] = rows.length;
      } else {
        const result = await firstWorking(builders, versions, origin);
        diagnostics.endpoints[name] = result.path;
        const rows = transform(result.data, result.version);
        items.push(...rows);
        successfulSections++;
        diagnostics[`${name}Count`] = rows.length;
      }
    } catch (error) {
      if (error.code === 'AUTH_EXPIRED') throw error;
      diagnostics.errors[name] = error.message;
    }
  }

  // Grades are not content items, so they travel to their own endpoint and
  // the server does every line of the interpreting -- the same rule the
  // Canvas path follows. Three fetches, all of which answered 200 on 39 of 39
  // of one student's real courses.
  //
  // `grades/final/values/myGradeValue` is deliberately NOT among them: it
  // 404s on 34 of those 39 and is wrong where it answers, returning 0/110 for
  // a course with marks in it. Nexora computes the grade itself.
  const grades = { definitions: [], values: [], categories: [], ok: false };
  try {
    const defs = await firstWorking(
      [v => `/d2l/api/le/${v}/${course.source_uid}/grades/`], versions, origin);
    grades.definitions = listFromPaged(defs.data);
    grades.ok = true;
    diagnostics.endpoints.grades = defs.path;
    for (const [key, path] of [
      ['values', `/d2l/api/le/${defs.version}/${course.source_uid}/grades/values/myGradeValues/`],
      ['categories', `/d2l/api/le/${defs.version}/${course.source_uid}/grades/categories/`]
    ]) {
      try { grades[key] = listFromPaged(await brightspaceJson(path, origin)); }
      catch (error) {
        if (error.code === 'AUTH_EXPIRED') throw error;
        // The definitions alone are still worth sending: they carry the
        // weights, the categories a student can read off the item names, and
        // the tool ids that map a grade item to its assignment.
        diagnostics.errors[`grade-${key}`] = error.message;
      }
    }
  } catch (error) {
    if (error.code === 'AUTH_EXPIRED') throw error;
    diagnostics.errors.grades = error.message;
  }

  const deduped = new Map();
  for (const item of items) deduped.set(item.source_uid, item);
  const contentOk = !diagnostics.errors.content;
  const nothingTruncated = !Object.values(diagnostics.truncated).some(Boolean);
  return {
    ok: successfulSections > 0,
    authenticated: true,
    // Grades are deliberately left out of `complete`. That flag decides
    // whether the server may REPLACE a course's content rows, and a course
    // with no grade book at all -- which 11 of 28 measured courses have -- is
    // not an incomplete scan of anything.
    complete: successfulSections >= 3 && contentOk && nothingTruncated,
    method: 'background-session-api',
    diagnostics: { ...diagnostics, successfulSections },
    items: [...deduped.values()],
    grades,
    error: successfulSections ? '' : 'Brightspace API routes were unavailable for this session.'
  };
}

async function verifySession(origin) {
  try {
    // A JSON endpoint is safer than guessing from homepage HTML.
    await brightspaceJson('/d2l/api/versions/', origin);
    return { ok: true };
  } catch (error) {
    if (error.code === 'AUTH_EXPIRED') return { ok: false, expired: true, error: error.message };
    // Some tenants restrict the versions route even while signed in; use home as a fallback.
    try {
      const { response, finalUrl } = await brightspaceFetch('/d2l/home', { origin, accept: 'text/html' });
      const text = await response.text();
      const signedOut = /\/login|sign in|authenticate/i.test(finalUrl) || (/sign in|login|authenticate/i.test(text.slice(0, 7000)) && !/logout|my courses|course home/i.test(text.slice(0, 7000)));
      return signedOut ? { ok: false, expired: true, error: 'Brightspace connection expired. Open Brightspace and sign in again.' } : { ok: true };
    } catch (fallbackError) {
      return { ok: false, expired: fallbackError.code === 'AUTH_EXPIRED', error: fallbackError.message };
    }
  }
}

async function syncAllCourses(trigger = 'manual') {
  holdWorkerAwake();
  await markSyncInFlight(trigger);
  try {
    return await runSyncAllCourses(trigger);
  } finally {
    await clearSyncInFlight();
    releaseWorker();
  }
}


async function runSyncAllCourses(trigger = 'manual') {
  const cfg = await getConfig();
  if (!cfg.apiBase || !cfg.token) throw new Error('Configure Nexora Sync first.');
  const origin = cfg.brightspaceOrigin;

  await setStatus({ running: true, phase: 'checking-session', trigger, error: '', connectionExpired: false, currentCourse: '', progress: '' });
  const session = await verifySession(origin);
  if (!session.ok) {
    await setStatus({ running: false, phase: 'reconnect-required', connectionExpired: !!session.expired, error: session.error });
    throw new Error(session.error);
  }

  const status = await api('/api/sync/status');
  const courses = status.courses || [];
  if (!courses.length) throw new Error('No imported courses found. Run “Detect & clean courses” first.');

  const summary = {
    courses: courses.length,
    scanned: 0,
    failed: 0,
    itemsFound: 0,
    added: 0,
    updated: 0,
    unchanged: 0,
    preserved: 0,
    gradeItems: 0,
    gradesApplied: 0,
    gradeConflicts: 0,
    gradesUnmapped: 0,
    details: [],
    method: 'background-smart-sync',
    trigger
  };

  for (let i = 0; i < courses.length; i++) {
    const course = courses[i];
    await setStatus({ running: true, phase: 'smart-sync', trigger, currentCourse: course.code, progress: `${i + 1}/${courses.length}` });
    try {
      const scan = await scanCourseDirect(course, origin);
      const items = Array.isArray(scan.items) ? scan.items : [];
      const trustworthy = scan.ok === true && scan.complete === true && scan.authenticated === true;
      const replaceCourses = trustworthy && items.length > 0 ? [course.code] : [];
      // Always report back to Nexora, even when the scan found nothing --
      // otherwise a total failure (every Brightspace API call failing for
      // one specific course) never reaches the website at all, and the
      // course just looks silently empty with no explanation.
      const imported = await api('/api/sync/content', {
        method: 'POST',
        body: {
          items,
          course: course.code,
          replace_courses: replaceCourses,
          // The browser knows the student's timezone and this request usually
          // arrives before they have opened a Nexora page. Without it the
          // first import -- the one that creates every deadline -- was dated
          // in UTC, and an 11:59 PM deadline landed on the following day.
          timezone: browserTimezone(),
          scan_meta: { method: scan.method, complete: trustworthy, diagnostics: scan.diagnostics || {}, trigger }
        }
      });
      // The outline Brightspace files as a PDF, fetched while we are here and
      // signed in. The SERVER decides which document that is and whether it
      // still needs reading -- `content_type` is this extension's answer and
      // the ranking is Nexora's, so this carries a document it was named
      // rather than choosing one. Never allowed to fail the course, for the
      // grade book's reason below: a student whose outline could not be
      // downloaded still needs their deadlines.
      for (const request of (imported.fetch_bodies || []).slice(0, 2)) {
        try {
          await fetchAndProcessLecture(request);
          summary.outlinesRead = (summary.outlinesRead || 0) + 1;
        } catch (error) {
          if (error.code === 'AUTH_EXPIRED') throw error;
          scan.diagnostics = scan.diagnostics || {};
          scan.diagnostics.errors = { ...(scan.diagnostics.errors || {}), outlineFetch: error.message };
        }
      }
      // Posted separately and never allowed to fail the course. A grade book
      // a student cannot read is a missing feature; a content sync that stops
      // because of one loses their deadlines.
      if (scan.grades && scan.grades.ok) {
        try {
          const marks = await api('/api/sync/grades', {
            method: 'POST',
            body: {
              course: course.code,
              definitions: scan.grades.definitions,
              values: scan.grades.values,
              categories: scan.grades.categories
            }
          });
          summary.gradeItems += marks.items || 0;
          summary.gradesApplied += marks.applied || 0;
          summary.gradeConflicts += marks.conflicts || 0;
          summary.gradesUnmapped += marks.unmapped || 0;
        } catch (error) {
          if (error.code === 'AUTH_EXPIRED') throw error;
          scan.diagnostics = scan.diagnostics || {};
          scan.diagnostics.errors = { ...(scan.diagnostics.errors || {}), gradeSync: error.message };
        }
      }

      if (!scan.ok) throw new Error(scan.error || 'Brightspace did not return any content for this course.');

      summary.scanned++;
      summary.itemsFound += items.length;
      summary.added += imported.added || 0;
      summary.updated += imported.updated || 0;
      summary.unchanged += imported.unchanged || 0;
      if (!replaceCourses.length) summary.preserved++;
      summary.details.push({ course: course.code, items: items.length, method: scan.method, complete: trustworthy, diagnostics: scan.diagnostics || {} });
    } catch (error) {
      if (error.code === 'AUTH_EXPIRED') {
        await setStatus({ running: false, phase: 'reconnect-required', connectionExpired: true, error: error.message });
        throw error;
      }
      summary.failed++;
      summary.details.push({ course: course.code, items: 0, error: error.message });
    }
  }

  await setStatus({
    running: false,
    phase: 'complete',
    trigger,
    currentCourse: '',
    progress: '',
    lastContentSync: new Date().toISOString(),
    connectionExpired: false,
    contentSummary: summary,
    error: summary.failed === courses.length ? 'Every course failed. Open Brightspace once to verify your session.' : ''
  });
  // Stamped only on a completed pass. Without it the staleness check reads
  // undefined, treats the data as infinitely old, and syncs on every single
  // page view -- the hammering the check exists to prevent.
  await chrome.storage.local.set({ lastFullSync: Date.now() });
  // Only failure earns an OS notification. Auto-sync runs on a timer, so
  // announcing every success meant a desktop notification every half hour
  // saying nothing had changed. The popup already carries the result, which
  // is where someone looks when they want it.
  if (summary.failed === courses.length) {
    await notify('Nexora Sync could not finish',
                 'Open Brightspace and sign in again, then sync.');
  }
  return summary;
}

async function configureAlarm() {
  const { autoSyncEnabled, intervalMinutes } = await getConfig();
  await chrome.alarms.clear(ALARM_NAME);
  if (autoSyncEnabled) {
    await chrome.alarms.create(ALARM_NAME, {
      delayInMinutes: Math.min(1, intervalMinutes),
      periodInMinutes: intervalMinutes
    });
  }
}


async function responseLooksLikeLogin(blob, finalUrl = '') {
  if (/\/login|\/d2l\/login|saml|authenticate/i.test(finalUrl || '')) return true;
  const preview = (await blob.slice(0, 20000).text()).toLowerCase();
  return /sign in|log in|single sign-on|samlrequest|authentication required/.test(preview);
}

function extractDownloadCandidates(html, baseUrl) {
  const candidates = [];
  const patterns = [
    /(?:href|src)=["']([^"']+(?:download|file|content\/topics)[^"']*)["']/gi,
    /["'](\/d2l\/api\/le\/[^"']+\/content\/topics\/[^"']+\/file)["']/gi,
    /["'](\/d2l\/common\/dialogues\/quickLink\/quickLink\.d2l[^"']+)["']/gi
  ];
  for (const pattern of patterns) {
    let match;
    while ((match = pattern.exec(html)) && candidates.length < 12) {
      try { candidates.push(new URL(match[1].replace(/&amp;/g, '&'), baseUrl).href); } catch (_) {}
    }
  }
  return [...new Set(candidates)];
}

async function downloadLectureBlob(request, cfg) {
  const urls = [...new Set([request.download_url, request.source_url].filter(Boolean))];
  let lastError = null;
  for (const url of urls) {
    try {
      const fetched = await brightspaceFetch(url, {
        origin: cfg.brightspaceOrigin,
        accept: 'application/pdf,application/vnd.openxmlformats-officedocument.presentationml.presentation,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain,*/*'
      });
      let blob = await fetched.response.blob();
      if (!blob.size) throw new Error('Brightspace returned an empty file.');
      if (/text\/html/i.test(fetched.contentType)) {
        if (await responseLooksLikeLogin(blob, fetched.finalUrl)) {
          const error = new Error('Brightspace connection expired. Open Brightspace and sign in again.');
          error.code = 'AUTH_EXPIRED';
          throw error;
        }
        const html = await blob.text();
        const candidates = extractDownloadCandidates(html, fetched.finalUrl);
        for (const candidate of candidates) {
          try {
            const nested = await brightspaceFetch(candidate, { origin: cfg.brightspaceOrigin, accept: '*/*' });
            const nestedBlob = await nested.response.blob();
            if (nestedBlob.size && !/text\/html/i.test(nested.contentType)) {
              return { ...nested, blob: nestedBlob };
            }
          } catch (_) {}
        }
        throw new Error('Brightspace returned a page instead of the file. Run “Scan every course now” using Nexora Sync v3.0 so the direct file link is refreshed.');
      }
      return { ...fetched, blob };
    } catch (error) {
      if (error.code === 'AUTH_EXPIRED') throw error;
      lastError = error;
    }
  }
  throw lastError || new Error('No downloadable Brightspace file URL was available for this lecture.');
}

async function fetchAndProcessLecture(request) {
  const cfg = await getConfig();
  if (!request?.source_uid || !(request?.source_url || request?.download_url)) {
    throw new Error('Nexora did not provide a valid lecture file reference. Run a fresh Smart Sync.');
  }
  const { response, contentType, finalUrl, blob } = await downloadLectureBlob(request, cfg);
  if (blob.size > 30 * 1024 * 1024) throw new Error('This lecture is larger than Nexora’s 30 MB processing limit.');

  const fallbackName = clean(request.file_name || request.title || 'lecture-file');
  let fileName = fallbackName;
  try {
    const disposition = response.headers.get('content-disposition') || '';
    const utf = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    const basic = disposition.match(/filename=["']?([^"';]+)/i);
    if (utf) fileName = decodeURIComponent(utf[1].trim());
    else if (basic) fileName = basic[1].trim();
    else {
      const pathName = new URL(finalUrl).pathname.split('/').pop();
      if (pathName && /\.[a-z0-9]{2,6}$/i.test(pathName)) fileName = decodeURIComponent(pathName);
    }
  } catch (_) {}
  if (!/\.[a-z0-9]{2,6}$/i.test(fileName)) {
    const ext = /pdf/i.test(contentType) ? '.pdf'
      : /presentation|powerpoint/i.test(contentType) ? '.pptx'
      : /wordprocessingml|msword/i.test(contentType) ? '.docx'
      : /text\//i.test(contentType) ? '.txt' : '.bin';
    fileName += ext;
  }

  const form = new FormData();
  form.append('source_uid', request.source_uid);
  form.append('source_url', request.source_url || request.download_url || '');
  form.append('file', blob, fileName);
  const uploaded = await fetch(`${cfg.apiBase}/api/sync/process-content`, {
    method: 'POST', headers: { Authorization: `Bearer ${cfg.token}` }, body: form
  });
  const raw = await uploaded.text();
  let data = {};
  try { data = JSON.parse(raw); } catch (_) { data = { error: raw.slice(0, 500) }; }
  if (!uploaded.ok) {
    const stage = data.stage ? ` (${data.stage})` : '';
    throw new Error((data.error || `Nexora returned ${uploaded.status}`) + stage);
  }
  return data;
}

chrome.runtime.onInstalled.addListener(async () => {
  const c = await chrome.storage.sync.get(['autoSyncEnabled', 'intervalMinutes', 'brightspaceOrigin']);
  await chrome.storage.sync.set({
    autoSyncEnabled: c.autoSyncEnabled !== false,
    intervalMinutes: Math.max(15, Number(c.intervalMinutes) || 30),
    brightspaceOrigin: normalizeOrigin(c.brightspaceOrigin || DEFAULT_ORIGIN)
  });
  await configureAlarm();
});

chrome.runtime.onStartup.addListener(configureAlarm);

chrome.alarms.onAlarm.addListener(async alarm => {
  if (alarm.name === KEEPALIVE_ALARM) { await resumeSyncIfDropped(); return; }
  if (alarm.name !== ALARM_NAME) return;
  const { autoSyncEnabled } = await getConfig();
  if (!autoSyncEnabled) return;
  try { await syncAllCourses('automatic'); }
  catch (error) {
    const old = await chrome.storage.local.get(['syncStatus']);
    if (!old.syncStatus?.connectionExpired) {
      await setStatus({ running: false, phase: 'error', error: error.message });
    }
  }
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  (async () => {
    try {
      // The popup cannot reach a Brightspace tab itself, so the terms a student
      // can choose between come back through here.
      if (message?.type === 'NEXORA_LIST_TERMS') {
        sendResponse(await sendToBrightspace({ type: 'NEXORA_LIST_TERMS' }));
        return;
      }
      if (message?.type === 'NEXORA_SCAN_OPEN_TABS') {
        sendResponse({ ok: true, ...(await discoverCourses()) });
        return;
      }
      if (message?.type === 'NEXORA_SYNC_ALL_COURSES') {
        sendResponse({ ok: true, summary: await syncAllCourses('manual') });
        return;
      }
      if (message?.type === 'NEXORA_START_IMPORT') {
        const cfg = await getConfig();
        if (!cfg.brightspaceOrigin) {
          throw new Error('Nexora does not know your university yet. Open your Brightspace in a tab and press "Allow this Brightspace" first.');
        }
        const tab = await chrome.tabs.create({ url: `${cfg.brightspaceOrigin}/d2l/home`, active: true });
        sendResponse({ ok: true, tabId: tab.id });
        return;
      }
      // The popup asks for the permission (it needs a user gesture) and then
      // hands the origin here to be remembered as this student's university.
      if (message?.type === 'NEXORA_SET_ORIGIN') {
        const origin = normalizeOrigin(message.origin || '');
        if (!origin) throw new Error('That tab does not look like a Brightspace page.');
        await chrome.storage.sync.set({ brightspaceOrigin: origin });
        sendResponse({ ok: true, origin, granted: await hasOriginPermission(origin) });
        return;
      }
      if (message?.type === 'NEXORA_FETCH_AND_PROCESS_LECTURE') {
        sendResponse({ ok: true, result: await fetchAndProcessLecture(message.request || {}) });
        return;
      }
      // The website hands the key over directly, so nobody copies a token.
      // The page can only reach here through the bridge content script, which
      // runs on the Nexora origin and nowhere else.
      if (message?.type === 'NEXORA_PAIR') {
        const token = String(message.token || '').trim();
        if (!token) throw new Error('Nexora did not return a key.');
        const apiBase = String(message.apiBase || DEFAULT_API_BASE).replace(/\/$/, '');
        const current = await getConfig();
        // Every signed-in Nexora page offers its account's key, so this runs
        // often and must be free when nothing changed.
        if (current.token === token && current.apiBase === apiBase) {
          sendResponse({ ok: true, apiBase, unchanged: true });
          return;
        }
        // A different key is a different account. Everything the extension
        // remembers about the last one -- which courses it found, when it
        // last synced, "37 courses in Nexora" -- is about someone else now,
        // and the next sync must be a first sync. The worst version of this
        // was a shared computer: one student's Brightspace pushed into the
        // account another student had left signed in.
        const switched = Boolean(current.token) && current.token !== token;
        await chrome.storage.sync.set({ token, apiBase });
        if (switched) {
          await chrome.storage.local.remove(['detectedCourses', 'lastFullSync', 'pendingImport']);
          await setStatus({ running: false, phase: 'idle', lastSync: '', lastContentSync: '',
                            contentSummary: null, courseDiscovery: null, currentCourse: '',
                            progress: '', connectionExpired: false, error: '' });
          // setStatus stamps a top-level lastSync of "now"; for a new account
          // there has been no sync at all.
          await chrome.storage.local.remove(['lastSync']);
        }
        await configureAlarm();
        sendResponse({ ok: true, apiBase, switched });
        return;
      }

      // "Detect courses" then "scan every course" was never two decisions a
      // student needed to make; it is one button now.
      if (message?.type === 'NEXORA_CANVAS_SESSION_SYNC') {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        sendResponse({ ok: true, result: await syncCanvasThroughSession(tab) });
        return;
      }

      if (message?.type === 'NEXORA_SYNC_EVERYTHING') {
        await setStatus({ running: true, phase: 'finding-courses', error: '' });
        // One button, either LMS. Brightspace needs a /d2l/ tab; if there is not
        // one, the active tab may be Canvas, which a student whose university
        // forbids access tokens can only reach this way.
        if (!(await findBrightspaceTab())) {
          const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
          const result = await syncCanvasThroughSession(tab);
          sendResponse({ ok: true, canvas: true, discovery: { courseDiscovery: { stored: result.courses } }, summary: {} });
          return;
        }
        const discovery = await discoverCourses();
        const summary = await syncAllCourses('manual');
        sendResponse({ ok: true, discovery, summary });
        return;
      }

      // The bridge reports that the student is looking at Nexora. Freshness
      // matters at that moment and almost never in between, which is why this
      // exists instead of a faster alarm: a minute-by-minute poll would walk
      // every course's content tree thousands of times an hour against the
      // university's servers, and Chrome throttles short alarms regardless.
      if (message?.type === 'NEXORA_VIEWING') {
        const cfg = await getConfig();
        const local = await chrome.storage.local.get(['lastFullSync']);
        const age = Date.now() - Number(local.lastFullSync || 0);
        if (cfg.autoSyncEnabled && age > cfg.intervalMinutes * 60 * 1000) {
          syncAllCourses('viewing').catch(() => {});   // never block the page
          sendResponse({ ok: true, started: true });
          return;
        }
        sendResponse({ ok: true, started: false });
        return;
      }

      if (message?.type === 'NEXORA_CONFIG_CHANGED') {
        await configureAlarm();
        sendResponse({ ok: true });
        return;
      }
      if (message?.type === 'NEXORA_STATUS') {
        const config = await getConfig();
        const local = await chrome.storage.local.get(['syncStatus', 'lastSync', 'detectedCourses']);
        sendResponse({
          ok: true,
          configured: !!(config.apiBase && config.token),
          originGranted: await hasOriginPermission(config.brightspaceOrigin),
          config,
          ...local
        });
        return;
      }
      sendResponse({ ok: true });
    } catch (error) {
      const expired = error.code === 'AUTH_EXPIRED' || /connection expired|sign in again/i.test(error.message || '');
      /* The second time the same thing fails, "sign in again" has already
         been tried and has not worked. The server counts the run and hands
         back what to say; the popup prints it instead of repeating itself. */
      const trouble = await reportSyncFailure(error);
      await setStatus({ running: false, phase: expired ? 'reconnect-required' : 'error',
                        connectionExpired: expired, error: error.message, trouble });
      sendResponse({ ok: false, error: error.message, connectionExpired: expired, trouble });
    }
  })();
  return true;
});
