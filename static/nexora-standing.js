/* What a course's grade panel says, in ONE place.
 *
 * Two screens show the official result of the same course -- the workspace's
 * Grade Intelligence tab and the grade calculator -- and both read
 * `_compute_official_result`, which is why they cannot disagree about a PASS.
 * They disagreed about everything else. Measured on one seeded course, same
 * minute, three of five components marked:
 *
 *   workspace    OFFICIAL RESULT · INCOMPLETE · 84.67% so far
 *   calculator   OFFICIAL RESULT · INCOMPLETE · —
 *
 * Neither is wrong about the OFFICIAL grade -- it genuinely is undecided
 * until the final is marked. One says so usefully and the other says nothing
 * at all, under the same words in the same size. The engine has always
 * returned `current_on_completed` and `completed_weight`; the fix was display
 * only on the workspace, and keeping it there made the calculator the screen
 * with the dash on it.
 *
 * So the display rule lives here, loaded by both, for the same reason
 * `classifyContent` lives in `classify.js` once and the rail's links live in
 * `_railnav.html` once. A copy per page is how the two came to differ.
 */
(function () {
  'use strict';

  function escText(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;',
              "'": '&#39;'}[c];
    });
  }

  /* The running standing, or null when there is nothing honest to report.
     Returns {value, line} -- never a bare number, because the figure is
     meaningless without the sentence saying what share of the course it
     covers. */
  function standingNote(d) {
    if (!d) return null;

    // Once there IS an official grade, that is the answer and this says
    // nothing. Two numbers in one panel is the bug this exists to remove.
    if (d.official_grade !== null && d.official_grade !== undefined) return null;

    if (d.mode === 'multiple_options') {
      /* Which scheme will apply is genuinely unknown while marks are
         outstanding, so Nexora never picks one to print large -- that would
         be choosing a grading scheme on the student's behalf and showing the
         result as though it were theirs. Where every eligible scheme agrees
         there is one figure; where they do not, the RANGE is the honest
         answer, and the cards below break it down per scheme. */
      var live = (d.options || []).filter(function (o) {
        return o.eligible && o.standing !== null && o.standing !== undefined
          && o.counted_weight > 0;
      });
      if (!live.length) return null;
      var values = live.map(function (o) { return Number(o.standing); });
      var lo = Math.min.apply(null, values);
      var hi = Math.max.apply(null, values);
      /* How much of the course the figure rests on, in the same words the
         single-scheme branch uses. A percentage with no share beside it is
         the number a student mistakes for their transcript, and the two
         branches said it differently -- one stated the share and one did
         not, on the same screen in the same size. Where the eligible schemes
         count different amounts, the share is a range too. */
      var weights = live.map(function (o) { return Number(o.counted_weight); })
        .filter(function (w) { return w > 0; });
      var share = '';
      if (weights.length) {
        var wlo = Math.min.apply(null, weights);
        var whi = Math.max.apply(null, weights);
        share = (whi - wlo) < 0.5 ? wlo.toFixed(0) + '%'
                                  : wlo.toFixed(0) + '–' + whi.toFixed(0) + '%';
      }
      return {
        value: (hi - lo) < 0.005 ? lo.toFixed(2) + '%'
                                 : lo.toFixed(2) + '–' + hi.toFixed(2) + '%',
        line: (live.length === 1
          ? 'Your average under '
            + escText(live[0].option_name || 'your grading scheme')
          : 'Your average across the grading schemes you are still eligible '
            + 'for')
          + (share ? ', over the ' + share + ' of the course that has been '
                   + 'marked.' : '.'),
      };
    }

    /* `current_on_completed` is 0 rather than null when nothing has been
       marked, so the WEIGHT is what decides whether there is anything to
       report. Gating on the figure itself puts "0.00% so far" on a course
       nobody has been graded in -- a confidently wrong number, and worse than
       the dash it replaced. `_evaluate_pass_rules` again: "nothing to say"
       and "a bad answer" are different facts. */
    if (!(Number(d.completed_weight) > 0)) return null;
    if (d.current_on_completed === null || d.current_on_completed === undefined) {
      return null;
    }
    return {
      value: Number(d.current_on_completed).toFixed(2) + '%',
      line: 'Your average across the ' + Number(d.completed_weight).toFixed(0)
            + '% of the course that has been marked.',
    };
  }

  /* The headline: the official grade when there is one, the running standing
     when there is not. The "so far" is doing real work -- it is the whole
     difference between a number a student can plan with and one they would
     mistake for their transcript. */
  function headlineHtml(d, note) {
    /* A reading that missed most of the outline has no figure to print. The
       server decides this (`_scheme_looks_incomplete`); what lives here is
       the consequence, in the one place every screen's headline comes from --
       ELEC2607A's labs-only analysis printed a confident percentage on four
       screens, and a copy of this rule per page is how three of them would
       have kept printing it. */
    if (schemeWarning(d)) return '—';
    if (d && d.official_grade !== null && d.official_grade !== undefined) {
      /* Two decimals, because the standing beside it has them and the same
         80 read as `80%` on one screen and `80.00%` on the other. A smaller
         disagreement than the dash, and the same kind. */
      return Number(d.official_grade).toFixed(2) + '%'
        + (d.letter_grade ? ' · ' + escText(d.letter_grade) : '');
    }
    return note ? note.value + '<small> so far</small>' : '—';
  }

  /* The sentence under the headline. FAIL and PASS are answers in their own
     right; everything else defers to the note, and says nothing rather than
     something useless when there is no note. */
  function standingLine(d, note) {
    /* Deliberately takes no per-page wording. Both screens carried their own
       phrasings, so one said "Enter the remaining required marks" where the
       other said "Enter the remaining marks to get an official result" --
       the same answer in two voices, which is the disagreement in miniature.
       A multi-option PASS names the winning scheme from the response rather
       than from a caller, for the same reason. */
    /* Before PASS and before FAIL. A verdict rests on the whole scheme, so
       where most of the scheme is missing the verdict is the loudest thing
       on the screen that nothing supports. */
    var thin = schemeWarning(d);
    if (thin) return thin;
    var status = (d && d.official_status) || 'INCOMPLETE';
    if (status === 'FAIL') return 'A mandatory rule in this outline is not '
      + 'satisfied, even though the numeric grade may be above the pass mark.';
    if (status === 'PASS') {
      var best = d && d.best_option && d.best_option.option_name;
      return best ? 'Best valid result: ' + escText(best)
                  : 'Every mandatory rule in this outline is satisfied.';
    }
    if (!note) return 'Enter the remaining marks to get an official result.';
    if (d && d.mode === 'multiple_options') {
      /* It used to end "the schemes BELOW show what each one is still
         waiting on". The scheme cards are not below any more -- on the
         workspace they moved behind the "How Nexora read your outline"
         toggle -- and a sentence that tells a student to look somewhere
         there is nothing is rule 3 in miniature: a claim that was true when
         written is still a false claim once the screen changes. So it names
         no part of any page, which is also why this file takes no per-page
         wording. */
      return note.line + ' Not your official grade yet: which scheme applies '
        + 'is decided once the outstanding marks are in.';
    }
    var left = Number(d && d.remaining_weight);
    return note.line + (left > 0
      ? ' This is not your official grade: ' + left.toFixed(0)
        + '% of the course is still to come.'
      : ' This is not your official grade.');
  }

  /* The confirm card's sentence: what this policy would say, if it is right.
     It lives here for the same reason `standingLine` does -- the workspace
     and the calculator both ask a student to confirm a detected policy, and
     a phrasing per page is how one screen came to say "Enter the remaining
     required marks" while the other said "Enter the remaining marks to get
     an official result".

     **Every branch is conditional, and that is not decoration.** The figure
     comes from the same engine with the confirmed check skipped, so it is
     genuinely what they will get -- but until they say the policy is right
     it is a reading of their outline and not their grade.
     `_compute_official_result` refuses every other caller for exactly that
     reason, and a sentence here that dropped the "if" would undo that
     refusal on the one screen where the student has least reason to doubt
     it. */
  function previewLine(d) {
    if (!d) return 'Confirm this and Nexora will calculate your grade as marks arrive.';
    /* The one moment a student has least reason to doubt the reading is the
       moment they are being asked to confirm it, so this is where a thin
       reading has to be said rather than a figure printed. */
    var thin = schemeWarning(d);
    if (thin) return thin;
    var note = standingNote(d);
    if (d.official_status === 'FAIL') {
      return 'If this is right, a mandatory rule in it is not satisfied. '
        + 'Check the rule before you confirm.';
    }
    if (d.official_grade !== null && d.official_grade !== undefined) {
      return 'If this is right, your grade for the course is '
        + Number(d.official_grade).toFixed(2) + '%'
        + (d.letter_grade ? ' (' + escText(d.letter_grade) + ')' : '') + '.';
    }
    if (note) {
      return 'If this is right, you are at ' + note.value + ' so far — '
        + note.line.charAt(0).toLowerCase() + note.line.slice(1);
    }
    /* Nothing marked yet, which is the normal state in September and the
       commonest moment to be confirming. `current_on_completed` is 0 rather
       than null here, so printing the figure would say "0.00% so far" on a
       course nobody has been graded in -- the trap `standingNote` already
       guards, and the reason this branch says nothing numeric at all. */
    return 'Nothing has been marked yet. Confirm this and Nexora will '
      + 'calculate your grade as marks arrive.';
  }

  /* "These weights add up to 124%, not 100%" -- or '' when they do.

     The SENTENCE is the server's (`_weights_do_not_total`), because the same
     warning appears on the outline section's review chips, on both grade
     panels and on the confirm card, and four wordings of one fact is the
     disagreement this whole module exists to remove. What lives here is the
     accessor, so no page reaches into the field's shape and a later
     refinement lands in one place. */
  function weightsWarning(d) {
    var w = d && d.weights_suspect;
    return (w && w.message) ? String(w.message) : '';
  }

  /* "This outline was read as only 20% of the course" -- or '' when the
     reading is whole enough to report. The server's sentence again, for
     `weightsWarning`'s reasons, and the accessor is here so that the two
     places that ACT on it (the headline, which withholds the figure, and the
     line under it) read one field in one shape. */
  function schemeWarning(d) {
    var s = d && d.scheme_incomplete;
    return (s && s.message) ? String(s.message) : '';
  }

  window.NexoraStanding = {
    standingNote: standingNote,
    weightsWarning: weightsWarning,
    schemeWarning: schemeWarning,
    headlineHtml: headlineHtml,
    standingLine: standingLine,
    previewLine: previewLine,
  };
})();
