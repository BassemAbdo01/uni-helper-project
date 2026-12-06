# Chrome Web Store listing — Nexora Sync

Everything the submission form asks for. Copy the fields straight across.

---

## Item name

```
Nexora Sync
```

## Summary (132 characters max — this one is 108)

```
Bring your Brightspace courses, deadlines and lectures into Nexora. Works with any university's Brightspace.
```

## Category

`Education`

## Language

`English (United Kingdom)`

---

## Description

```
Nexora Sync brings everything from your university's Brightspace into one place,
so you stop living in twelve browser tabs.

Press it once and your courses, deadlines, assignments, quizzes and announcements
appear in Nexora — grouped by term, sorted by what is due next.

WORKS AT ANY UNIVERSITY
Most universities host Brightspace on their own domain. Nexora Sync recognises
Brightspace by the page itself, not by a list of schools, so it works wherever
yours lives. You grant access to your own university's address and nothing else.

NOTHING TO SET UP
No keys to copy, no addresses to type. Press Connect, and Nexora links itself to
your account. Then press Import my courses. That is the whole setup.

WHAT IT BRINGS ACROSS
· Courses, with their real names, terms and images
· Assignments, quizzes and every due date
· Announcements and course updates
· Lecture and outline text — only for the file you ask Nexora to work on

WHAT IT DOES WITH IT
Inside Nexora, the same material turns into things you can actually use:
a grade calculator built from your course outline's real weighting, summaries,
flashcards, practice quizzes and study guides generated from your own lectures,
and a calendar of every deadline in one view.

YOUR PASSWORD IS NEVER INVOLVED
Nexora Sync reads Brightspace through the session you are already signed into.
It never asks for, sees, or stores your university password. It only reads —
it never submits work, posts, or changes anything in your LMS.

NEXORA IS NOT YOUR UNIVERSITY
Nexora can make mistakes. Your official grade is always what your university
and Brightspace show. Any grade Nexora calculates is worked out from your
course outline and the marks in your LMS — check it against your official
grades before making big decisions, and tell us if something looks wrong.

Nexora is free while you study.
```

> That last paragraph is the same promise as `GRADES_DISCLAIMER` and
> `GRADES_FIRST_NOTICE` in `app.py`, which is what the app prints under every
> grade and the first time a student opens a Grades screen, and what
> `/terms` quotes. **If you change one, change all four.** A store listing
> that claims more than the app does is the same failure as a page that
> does, and it is the one copy nobody re-reads.

---

## Privacy

**Single purpose**

```
Nexora Sync imports a student's own course material from their university's
Brightspace into their Nexora account, so that their coursework, deadlines and
lecture content are available in one place.
```

**Permission justifications**

| Permission | Justification to paste |
|---|---|
| `storage` | Stores the student's Nexora address, their sync preference, and the key linking the extension to their account. No browsing data is stored. |
| `tabs` | Locates the Brightspace tab the student already has open, so the extension can read the course pages they asked to import. |
| `scripting` | Runs the reader on that Brightspace page when the student presses Import. Injection is programmatic and only on a page the student granted. |
| `alarms` | Schedules the optional background refresh, if the student turns auto-sync on. |
| `notifications` | Nexora Sync can refresh a student's courses in the background while the popup is closed. If that refresh fails completely -- almost always because their university session has expired -- the extension shows one notification telling them to sign in to Brightspace again. Without it there is no way for the student to know their coursework has stopped updating. Successful syncs raise no notification; the result is shown in the extension popup instead. |
| `optional_host_permissions` (`https://*/*`) | Universities host Brightspace on their own domains, so the set cannot be known in advance. Nothing is granted at install: the student grants one origin, their own university's, from the popup. |
| Remote code | None. All code is in the package; nothing is fetched or evaluated at runtime. |

> The `notifications` row was missing when the item was first submitted, and the
> store blocks publishing with "A justification for notifications is required".
> Every permission in `manifest.json` needs a row here; check the two lists match
> before submitting a version.

**Data usage disclosures — tick these**

- [x] Website content — *course titles, due dates, announcements and lecture text from the student's own LMS*
- [ ] **Everything else, including Personally identifiable information** — verified: the
      extension captures no name, email or profile field anywhere. Do not tick PII.
      Do not tick Authentication information either; it never sees the university password.

Then affirm all three certifications: data is not sold, not used for unrelated
purposes, and not used to determine creditworthiness.

**Privacy policy URL**

```
https://uni-helper-project.onrender.com/privacy
```

## Additional fields

| Field | Value |
|---|---|
| Official URL | leave **None** — it only lists sites verified in Search Console |
| Homepage URL | `https://uni-helper-project.onrender.com` |
| Support URL | `https://uni-helper-project.onrender.com/support` |
| Contact email | `nexora.notify@gmail.com` — publicly displayed on the listing, so never a personal address |
| Mature content | off |

---

## Screenshots (1280×800, in `store/screenshots/`)

| File | Shows |
|---|---|
| `1-connect-in-two-clicks.png` | The popup on first run |
| `2-works-at-any-university.png` | The popup connected to a university |
| `3-everything-in-one-pass.png` | The popup after a sync |
| `4-your-semester-in-one-place.png` | The Nexora dashboard after a sync |
| `5-every-course-organised.png` | A course workspace with imported material |

Also available: `promo-small-440x280.png` and `promo-marquee-1400x560.png`.

## Store icon

`store/icon128.png` — 128×128.

---

## Submitting

1. Register once at https://chrome.google.com/webstore/devconsole — $5, one time.
2. **Add new item**, upload `store/nexora-sync.zip`.
3. Fill in the fields above, upload the three screenshots and the icon.
4. Submit. First review usually takes a few days.

Bump `version` in `extension/manifest.json` for every future upload — the store
rejects a re-upload with a version it has already seen.
