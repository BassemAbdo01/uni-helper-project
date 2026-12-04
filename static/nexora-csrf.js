/* One definition of how a state-changing request proves it came from our page.
 *
 * There are ~70 `fetch()` calls across twelve templates. Adding a header at
 * each of them would be seventy chances to forget one, and the symptom of
 * forgetting is a feature that silently 400s -- so the header is added once,
 * here, by wrapping `fetch`. This is the same reasoning as `ai_limit` being a
 * decorator rather than fifteen hand-written limits, and as the rail's links
 * living in one include: a rule applied in one place cannot drift.
 *
 * Loaded from <head> in every shell, BEFORE any page script, so no fetch can
 * run before the wrapper is in place.
 *
 * Ordinary HTML forms carry a hidden `csrf_token` field from Jinja instead, so
 * logging in and out, feedback and the feed form all keep working with
 * JavaScript turned off entirely.
 */
(() => {
  "use strict";

  const meta = document.querySelector('meta[name="csrf-token"]');
  const token = meta ? (meta.getAttribute("content") || "") : "";
  if (!token || typeof window.fetch !== "function") return;

  // The methods that cannot change anything, matching `_CSRF_SAFE_METHODS` on
  // the server. Two lists, one rule: if they ever disagree the app rejects its
  // own requests, so `tests/test_csrf.py` pins that they match.
  const SAFE = /^(GET|HEAD|OPTIONS|TRACE)$/i;

  /* Only ever our own origin. The token is a credential: sending it to another
   * host would hand it to whoever runs that host, which is a worse bug than
   * the one this file fixes. A relative URL resolves against our own page and
   * so passes; anything that will not parse is treated as foreign. */
  const ours = url => {
    try { return new URL(url, document.baseURI).origin === window.location.origin; }
    catch (_) { return false; }
  };

  const original = window.fetch;

  window.fetch = function (input, init) {
    const isRequest = (typeof Request !== "undefined") && (input instanceof Request);
    const url = isRequest ? input.url : String(input);
    const method = (init && init.method) || (isRequest ? input.method : "GET");

    if (SAFE.test(method) || !ours(url)) return original.call(this, input, init);

    try {
      if (isRequest && !init) {
        // A Request object carries its own headers, so it is cloned with ours
        // added rather than having an init merged onto it. Nothing in the app
        // calls fetch this way today; this is here so that the day something
        // does, it is protected rather than quietly rejected.
        const headers = new Headers(input.headers);
        headers.set("X-CSRF-Token", token);
        return original.call(this, new Request(input, { headers }));
      }
      const next = Object.assign({}, init);
      const headers = new Headers(next.headers || (isRequest ? input.headers : undefined));
      headers.set("X-CSRF-Token", token);
      next.headers = headers;
      return original.call(this, input, next);
    } catch (_) {
      // A browser that cannot do any of the above still gets to make the
      // request. It will be refused by the server, which is the safe end to
      // fail at -- never silently unprotected.
      return original.call(this, input, init);
    }
  };

  /* Any form built by JavaScript rather than by Jinja. The nine template forms
   * already have the field; this catches one assembled at runtime, which is
   * the kind of thing that is added later and tested by hand on the one path
   * somebody remembered. */
  document.addEventListener("submit", event => {
    const form = event.target;
    if (!form || form.tagName !== "FORM") return;
    const method = (form.getAttribute("method") || "GET");
    if (SAFE.test(method)) return;
    if (!ours(form.getAttribute("action") || window.location.href)) return;
    if (form.querySelector('input[name="csrf_token"]')) return;
    const field = document.createElement("input");
    field.type = "hidden";
    field.name = "csrf_token";
    field.value = token;
    form.appendChild(field);
  }, true);           // capture, so it runs before any handler that submits
})();
