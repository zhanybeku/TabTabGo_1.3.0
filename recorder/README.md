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
- participants record in their own accounts, so labels are redacted as they are recorded: Gmail's
  account button (`Google Account: <name> (<address>)`) becomes `Google Account`, which is what
  `cleanLabel()` / `click_tables.py` turn it into anyway, and any other email address becomes `[email]`

## Code shared with TabTab Go

- The candidate extractor is imported from `src/tabtabgologic/` at build time, so the candidates match.
- The click capture and `buildClickContext()` / `getPageState()` are copied from `src/content.js`
  into `recorder/src/content.js`. If you change them there, change them here too.
