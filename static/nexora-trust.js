/* The behaviour behind `templates/_gradestrust.html`, loaded by both Grades
 * screens for the reason the markup is shared: two copies is how two screens
 * come to disagree, and a disclaimer that works on one page and silently
 * fails on the other is worse than one that works on neither, because
 * nobody looks again.
 *
 * Three jobs, none of them clever:
 *   - dismiss the first-visit notice, once, on the ACCOUNT
 *   - open the report sheet, send it, say what happened
 *   - nothing at all when the markup is not on the page
 *
 * `fetch` is wrapped by `static/nexora-csrf.js` in the head of both shells,
 * so the token rides along without this file knowing about it.
 */
(function () {
  'use strict';

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;',
              "'": '&#39;'}[c];
    });
  }

  function ready(fn) {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', fn);
    } else {
      fn();
    }
  }

  ready(function () {
    /* ---- the first-visit notice ---------------------------------------- */
    var notice = document.getElementById('gradesFirstNotice');
    var ok = document.getElementById('gradesNoticeOk');
    if (notice && ok) {
      ok.addEventListener('click', function () {
        /* Hidden first and recorded second. The student has decided; making
           them wait for a round trip to see their click register would be
           the app arguing with them, and a failed POST only means they are
           shown it once more -- the harmless direction. */
        notice.hidden = true;
        fetch('/api/grades-notice', {method: 'POST'}).catch(function () {});
      });
    }

    /* ---- report a mistake ----------------------------------------------- */
    var sheet = document.getElementById('trustReportSheet');
    var form = document.getElementById('trustReportForm');
    if (!sheet || !form) return;
    var text = document.getElementById('trustReportText');
    var status = document.getElementById('trustReportStatus');
    var course = '';

    function close() {
      sheet.hidden = true;
      if (status) { status.textContent = ''; }
    }

    /* The calculator prints ONE trust line over a whole term and then loads
       a course underneath it, so the report link has to learn which course
       it is now about. The workspace never calls this: its line is rendered
       inside one course's panel and the attribute is already right. */
    window.NexoraTrust = {
      setCourse: function (code) {
        var buttons = document.querySelectorAll('.trust-report');
        for (var i = 0; i < buttons.length; i += 1) {
          buttons[i].setAttribute('data-course', code || '');
        }
      },
    };

    document.addEventListener('click', function (ev) {
      var open = ev.target.closest && ev.target.closest('.trust-report');
      if (open) {
        ev.preventDefault();
        /* Read off the button, not off the page's own idea of which course
           it is showing: the overview prints one line per course and the
           report has to name the one that was clicked. */
        course = open.getAttribute('data-course') || '';
        sheet.hidden = false;
        if (text) { text.focus(); }
        return;
      }
      if (ev.target.closest && ev.target.closest('.trust-cancel')) {
        ev.preventDefault();
        close();
      }
    });

    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var message = (text && text.value || '').trim();
      if (!message) {
        if (status) { status.textContent = 'Write what looks wrong first.'; }
        return;
      }
      var send = form.querySelector('button[type="submit"]');
      if (send) { send.disabled = true; }
      if (status) { status.textContent = 'Sending…'; }
      fetch('/api/grades/report', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({course: course, message: message}),
      }).then(function (r) {
        return r.json().catch(function () { return {}; });
      }).then(function (d) {
        if (send) { send.disabled = false; }
        if (!status) { return; }
        if (d && d.ok) {
          /* Said plainly, and no promise about when anyone will answer --
             there is no support rota behind this and claiming one would be
             the app saying something it does not do. */
          status.textContent = 'Sent. Thank you — this is how Nexora gets '
            + 'the case right next time.';
          if (text) { text.value = ''; }
        } else {
          status.innerHTML = esc((d && d.error)
            || 'That did not send. Try again in a moment.');
        }
      }).catch(function () {
        if (send) { send.disabled = false; }
        if (status) {
          status.textContent = 'That did not send. Try again in a moment.';
        }
      });
    });
  });
})();
