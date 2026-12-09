# Training example format (v1)

Every dataset — Mind2Web, WebLINX, GUIDE, AndroidControl, and our own Gmail recordings — is converted
into this one format, written as JSON Lines (one example per line). One training script then handles all of them.

**Rule behind every choice:** an example contains only what the extension itself has when it asks
for a ranking. If the live extension can't see something (screenshots, click coordinates, raw HTML,
the user's goal), the model must not learn to rely on it.

## One example = one click

```json
{"id": "tabtabgo:P1_S2:1732801234567", "source": "tabtabgo", "group": "P1",
 "page": {"site": "gmail", "folder": "inbox", "emailOpen": false, "composeOpen": false, "dialogOpen": false},
 "history": [{"action": "open-email", "page": "inbox · list"},
             {"action": "Back to list", "page": "inbox · email open"}],
 "candidates": ["Compose", "Inbox", "Starred", "open-email", "select-email", "star-email", "Settings"],
 "label": 3, "goal": null, "meta": {}, "version": 1}
```

| Field | What it is | Same as in the extension |
|---|---|---|
| `id` | unique, `<source>:<dataset ids>` | – |
| `source` | `tabtabgo`, `simulated`, `mind2web`, `weblinx`, `guide`, `androidcontrol`, `miniwob`, `agentnet` | – |
| `group` | the unit train/test splits are made by: participant (ours), website (web data), app (Android) | – |
| `page` | page state; non-Gmail sites use `site`, `path`, `dialogOpen` | `pageState`, described by `describePage()` |
| `history` | up to 5 earlier actions, oldest first, each with its page's `state_key` | `loadSessionHistory()` |
| `candidates` | the page's **distinct actions**, page order, as action ids | `pageActions()` |
| `label` | index of the action taken | – |
| `goal` | the dataset's task text, or `null` | never available live; for the ablation only |
| `meta` | anything for debugging (URL, element ids, …); **never** a model input | – |

## Decisions

1. **Candidates are action ids, not display text.** `open-email`, `Back to list`, `Compose`, exactly what
   `candidate_action()` produces. Display text is added at encoding time (`action_text()`), so the
   grouping rules and the wording can change without reconverting data.
2. **Other websites are labelled the way Dynamic detection labels them.** `training/labels.py` ports
   `roleOf`/`nameOf`/`isInteractive` (pageReader.js) and `candidateLabel()` (content.js), and reuses
   `clean_label`/`candidate_action` from `analysis/click_tables.py`. Converters should keep only elements
   where `is_candidate()` is true: the extension couldn't offer the others, so the model shouldn't learn from them.
   Converters still have to check what labels.py can't (it needs the whole page): visibility, the 6 px minimum
   size, and nested elements with the same name.
3. **Steps whose target has no usable label are dropped.** An empty label or a bare tag name (`div`, `button`)
   is an error for the target; for other candidates it's only a warning (Gmail rules can produce them, and
   live Jev sees them too).
4. **Candidates aren't capped in the files.** Evaluation ranks every action on the page (as Jev does with its
   tournament). Training samples down to 40 per example with `sample_candidates()`: the target, up to half
   hard negatives, the rest random, page order kept.
5. **The query leaves out Jev's prompt wording.** `"The user is navigating by keyboard"` and the question are
   the same in every example, so they carry no information. (They also differ between the live extension —
   "navigating by keyboard" — and `jev_replay.py` — "using the mouse".)
6. **The goal is stored but off by default.** `encode_query(ex, use_goal=True)` adds it for the
   with/without-goal ablation.
7. **Splits are by `group`.** Never put the same participant or website in both train and test.

## What the model reads

`encode_query()` and `encode_candidate()` produce the two texts of each cross-encoder pair. For example:

```
Gmail web app. Folder: inbox. The email list is shown. Previous actions, oldest first:
Open an email from the list [inbox · list]; Back to the email list [inbox · email open].
```
paired with each of `Compose`, `Open an email from the list`, `Star or unstar an email`, …

These two functions will have to be ported to JavaScript unchanged when the model runs in the extension.

## Files and checks

- `training/example_format.py`: `Example`, `problems()`, encoding, sampling, `read_jsonl`/`write_jsonl`
  (refuses invalid examples). `python3 training/example_format.py data/*/*.jsonl` checks files.
- `training/labels.py`: element labelling (`Element`, `element_from_html()` for raw HTML, needs lxml).
- `training/test_training_format.py`: `python3 -m pytest training/ -q`. The parity test runs the extension's
  real JavaScript in jsdom on 41 test elements and compares it with labels.py. It needs
  `npm install --save-dev jsdom`, and is skipped without it.
- `training/export_tabtabgo.py`: our recordings → `data/tabtabgo/` (`all.jsonl`, `summary.json`, and with
  `--test-groups P3 P4` also `train.jsonl`/`test.jsonl`). It scores the same clicks as `jev_replay.py`. Clicks
  that can't become examples are counted in `summary.json`, so accuracy can still be reported over all usable
  clicks, as for Jev. Study task titles become `goal`; free recording has none.
- `training/convert_mind2web.py`: Mind2Web → `data/mind2web/` (`train.jsonl`, `val.jsonl` with whole websites
  held out, `summary.json`). CLICK steps become examples; TYPE/SELECT steps only feed the history. Page
  elements are found from `raw_html` with the extension's own rules (selector, visibility from the bounding
  box, 6 px minimum, nameless and nested same-name elements dropped), not taken from Mind2Web's candidate
  lists. Mind2Web has no URLs, so its pages are described as `Website: <site>.`
- `training/simulate_gmail.py`: made-up participants doing the study tasks → e.g. `data/simulated/rate-0.1.jsonl`
  (`source: simulated`, groups `SIM01`, …). Only the clicks are made up: each click's page and candidates are
  copied from a recorded page in the same state, by default from P1 only (`--page-groups`), so P2 stays an
  untouched test. `--rate` is the chance of leaving the script before a step (wrong folder, a repeated folder
  click, a wrong email opened and left, …; listed in the file); `--rate 0 --order study` reproduces P1's
  sessions. Simulated examples are for training only: `train_ranker.py crossval --extra-train` adds them to
  every round and never tests on them.
- Layout: `data/<source>/<split>.jsonl`, e.g. `data/mind2web/train.jsonl`, `data/tabtabgo/test.jsonl`.
  `data/` is in `.gitignore`: it holds participants' sessions.

## Getting Mind2Web

```bash
uv pip install -U huggingface_hub          # or: python3 -m pip install -U huggingface_hub
hf download osunlp/Mind2Web --repo-type dataset --include "data/train/*" --local-dir data/raw/mind2web
# quick look first (a few minutes), then everything:
python3 training/convert_mind2web.py data/raw/mind2web/data/train/*.json --limit-tasks 20
python3 training/convert_mind2web.py data/raw/mind2web/data/train/*.json
```

If the download asks for access, open the dataset's page on Hugging Face, accept its terms, and sign in
with `hf auth login`. Older versions of the tool are called `huggingface-cli download` with the same options.
The raw files go in `data/raw/`, which `.gitignore` keeps out of git with the rest of `data/`.

## Training and scoring

`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` (PyTorch and transformers), then:

```bash
# 1. Learn on Mind2Web: checks itself on the held-out websites after each epoch, keeps the best model
python3 training/train_ranker.py pretrain --out runs/m2w
# 2. Score on Gmail, one session held out at a time, next to page order and the lookup table
python3 training/train_ranker.py crossval --model runs/m2w/best --out runs/gmail-from-m2w
# 3. The same without Mind2Web (does pretraining help?)
python3 training/train_ranker.py crossval --out runs/gmail-from-scratch
```

How much does leaving the script hurt? Train on P1 plus simulated participants who leave it more and more
often, test on P2 (the loop is in `simulate_gmail.py`'s docstring):

```bash
python3 training/simulate_gmail.py --rate 0.1 --out data/simulated/rate-0.1.jsonl
python3 training/train_ranker.py crossval --by group --only P2 --extra-train data/simulated/rate-0.1.jsonl \
    --epochs 10 --lr 5e-5 --out runs/sim-rate-0.1
python3 training/train_ranker.py crossval --by group --only P2 --epochs 10 --lr 5e-5 --out runs/p1-only   # no simulated data
```

- `ranker.py`: the model (a cross-encoder: one score per situation + action; default
  `cross-encoder/ms-marco-MiniLM-L6-v2`, 22.7M parameters) and the metrics (top-1, top-3, MRR).
- `baselines.py`: page order (no prediction) and the lookup table (page state + last action).
- Training is listwise: each example's actions (40 sampled) compete in a softmax; evaluation ranks every
  action on the page. `pretrain` picks its best epoch on Mind2Web's val only; its Gmail numbers are reported,
  never used to choose. `--use-goal` lets the model read the task (ablation only).
- On a Mac it uses the GPU (`mps`). If an operation isn't supported there, run with
  `PYTORCH_ENABLE_MPS_FALLBACK=1` in front, or `--device cpu`.
- `runs/` holds models and results; `.gitignore` keeps it out of git.
