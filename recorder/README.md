# TabTab Go Recorder

A separate Chrome extension that only records: participants install it, record their own Gmail use,
and send you the JSON file. It has no TabTab Go navigation, no tasks and no network access.

## Build and send

```sh
npm run zip:recorder    # builds recorder/dist, then writes recorder/tabtabgo-recorder-<version>.zip
```

Send the zip. It holds one folder, `TabTab Go Recorder` (a copy of `recorder/dist` under a name
participants will recognise and keep: Chrome loads the extension from it). `INSTALL.txt` inside walks
participants through installing (Developer mode → Load unpacked), recording and sending the file back.
`npm run build:recorder` builds without zipping, e.g. to load `recorder/dist` in your own Chrome. Give each participant their own number: it becomes the
`participantId` (`P7`) that `training/export_tabtabgo.py` uses as the participant's group.

Bump `version` in `manifest.json` for every zip you send; each recording stores it under `recorder.version`.

## Output

The file has the layout of a TabTab Go "Free recording" session, so it goes straight into the existing
scripts (`analysis/click_tables.py`, `analysis/jev_replay.py`, `training/export_tabtabgo.py`,
`analysis/session_viewer.html`):

- `mode: "record"`, `detection: "gmail-rules"`, one task `free_recording` with no targets
- every click in `tasks[0].interactions`, with the same `context` (page state, previous page state,
  candidate labels, clicked index) TabTab Go logs
- file name `P<n>_S<k>_record_<date>_<time>.json`, which `.gitignore` already excludes
- one extra top-level field, `recorder: {name, version}`

Differences from TabTab Go's record mode:

- no 15-minute limit: a recording runs until the participant stops it (it survives closing Chrome)
- session numbers count up per participant number on that participant's browser (`P7_S1`, `P7_S2`, …),
  so a participant who reinstalls starts again at `S1`. Files are still told apart by name and timestamps
- only `https://mail.google.com/*` is recorded (change `matches` and `host_permissions` in `manifest.json`
  to widen it)
- no sync screen (`syncData: null`)
- participants record in their own accounts, so the contents of their emails are kept out of the file
  (from 1.0.2; before, only email addresses and the account name). Labels and clicked text go through
  `redact()` in `src/tabtabgologic/redaction.js`, which TabTab Go uses too:
  - an email row, and the subject link inside it → `Email row (sender, subject, snippet)`. It must stay
    longer than 20 characters: `ROW_LABEL_MIN_CHARS` tells a row's star from the Starred folder by its
    neighbours' length. The row's star and buttons (Unsubscribe) keep their labels
  - a link or button in a message's body → `Link in email`, other text of the body and the subject →
    `Email text`, a person's name (sender, recipients) → `Person`
  - attachment names are dropped (`Preview attachment`), the account button becomes `Google Account`,
    any other email address `[email]`
  - a click on no option, whose text was read from the page (e.g. a collapsed message in a
    conversation), is logged as `Page text`
  - Gmail's own buttons, folders and the participant's labels keep their names. Kept on purpose too,
    though they say a little about an email: buttons Gmail adds to some rows (`Review Activity`) and
    the translation bar's language (`Don't translate Russian`)

  The scripts turn rows into `open-email` and attachments into `preview-attachment` etc. as before;
  a link in a message is now one action, `Link in email`, instead of one per link text.

## Code shared with TabTab Go

- The candidate extractor and `redaction.js` are imported from `src/tabtabgologic/` at build time, so the
  candidates and their labels match.
- The click capture and `buildClickContext()` / `getPageState()` are copied from `src/content.js`
  into `recorder/src/content.js`. If you change them there, change them here too.
