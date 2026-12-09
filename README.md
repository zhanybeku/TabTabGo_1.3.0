# TabTab Go

TabTab Go is a Chrome extension that enables **keyboard-only navigation in Gmail** by replacing continuous pointer movement with **sequential focus transitions**. It is designed for research and evaluation of keyboard-based interaction, and includes optional session/task logging and JSON export.


---

## Key features

- **Region-based navigation** in Gmail (cycle through interface regions first, then drill down to individual elements)
- **Keyboard shortcuts** for forward/backward navigation, activation, and exiting navigation.
- **Two modes for experiments**:
    - **Trackpad** (normal interaction; used for baseline logging)
    - **TabTabGo** (keyboard navigation enabled)
- **Session UI (popup)** to start a session, see elapsed time, and mark tasks as complete/skip.
- **Permissions used**: `storage`, `downloads`, `tabs` (needed for state + exporting JSON + tab messaging).

---

## Keyboard controls

These shortcuts are also shown inside the extension popup (“How to” → Keyboard Shortcuts).

### Navigation
- **Move forward:** `Tab` **or** `D`
- **Move backward:** `Shift + Tab` **or** `S`

### Actions
- **Activate / Select:** `Enter` **or** `Space` **or** `W`
- **Close navigation:** `Esc` **or** `A`

> Tip: TabTab Go intentionally **does not intercept Tab inside text inputs** (e.g., when typing in Gmail search, composing, etc.).

---

## Installation (load unpacked)

1. Open Chrome and navigate to `chrome://extensions/`
2. Enable **Developer mode** (toggle in the top-right)
3. Click **Load unpacked** → select the **`dist/`** folder
4. Close and restart the browser
5. Open Gmail and use **Tab** / **Enter** to navigate and select items (see shortcuts above)

---

## Build / rebuild (when code changes)

If you modify any source files, rebuild the extension so the latest version is placed into `dist/`:

```bash
npm install
npm run build
```

---

## TabTabGo + local model mode

This mode orders regions and elements like the Jev modes, but the ranking comes from our own model,
which was trained with `training/train_ranker.py final` and runs on this computer. The extension sends the
page, the session's last 5 actions and the page's actions to a small server at `http://127.0.0.1:8765`,
which scores every action and sends the scores back. If the server isn't running, the popup won't start
the session. If the server stops during a session, navigation falls back to page order.

On a new computer, set it up once from the repo root. `runs/` is not in git (the model was trained on
participants' sessions), so copy the `runs/final` folder over yourself:

```bash
python3 -m venv .venv                         # Python 3.12
.venv/bin/pip install -r requirements.txt
```

Before a session in this mode, start the server and keep it running:

```bash
.venv/bin/python training/serve_ranker.py                 # serves runs/final/model
.venv/bin/python training/serve_ranker.py --model <folder> # or another trained model
```

Then choose **TabTabGo + local model** in the popup. Each keyboard selection logs the model's
ranking in the same `jev` field as the Jev modes; its `model` value shows which model made it.
