#!/usr/bin/env python3
"""
example_format.py - The one training/evaluation example format every dataset is converted to.

One example = one click: the page the user was on, their last few actions, every action the page
offered, and which one they took. Every source (Mind2Web, WebLINX, GUIDE, AndroidControl, our own
Gmail recordings) is written as JSON Lines in this format, so one training script handles them all.

The fields are what the extension itself has when it asks for a ranking (see content.js, getJevRanking):
  page        the extension's pageState  -> described with describe_page(), like Jev's prompt
  history     last <=5 {action, page}    -> like loadSessionHistory()
  candidates  the page's distinct actions, in page order, as action ids ('open-email', 'Compose')
Anything the extension can't see while running (screenshots, coordinates, raw HTML) is not stored.
The task text some datasets have is kept in `goal`, only for the with/without-goal ablation.

See training/FORMAT.md for the reasoning behind each choice.
"""

from __future__ import annotations  # `dict | None` on Python 3.9

import json
import os
import random
import sys
from dataclasses import asdict, dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
from jev_replay import describe_page  # noqa: E402

from labels import action_text, is_usable_action  # noqa: E402

SCHEMA_VERSION = 1
SOURCES = {'tabtabgo', 'simulated', 'mind2web', 'weblinx', 'guide', 'androidcontrol', 'miniwob', 'agentnet'}
MAX_HISTORY = 5         # JEV_HISTORY_MAX in content.js
TRAIN_CANDIDATES = 40   # JEV_MAX_OPTIONS: candidates per training example after sampling


@dataclass
class Example:
    id: str                 # unique, '<source>:<dataset ids>'
    source: str             # one of SOURCES
    group: str              # the unit train/test splits are made by: participant, website or app
    page: dict | None       # pageState shape: site, path, folder, emailOpen, composeOpen, dialogOpen
    history: list           # [{'action': action id, 'page': state_key(page)}], oldest first, <= MAX_HISTORY
    candidates: list        # distinct action ids, page order; NOT capped (evaluation ranks them all)
    label: int              # index into candidates of the action the user took
    goal: str | None = None  # the dataset's task text, if any (ablation only; the extension never has it)
    meta: dict = field(default_factory=dict)  # anything for debugging/analysis; never a model input
    version: int = SCHEMA_VERSION

    @property
    def target(self):
        return self.candidates[self.label]

    def to_json(self):
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, line):
        return cls(**json.loads(line))


# ---------------------------------------------------------------- validation

def problems(ex):
    """(errors, warnings) for one example. Errors make the example unusable; warnings are worth a look."""
    errors, warnings = [], []
    if not ex.id:
        errors.append('empty id')
    if ex.source not in SOURCES:
        errors.append(f'unknown source {ex.source!r}')
    if not ex.group:
        errors.append('empty group (needed for participant/website splits)')
    if ex.page is not None and not isinstance(ex.page, dict):
        errors.append('page must be a dict or null')
    if ex.version != SCHEMA_VERSION:
        errors.append(f'schema version {ex.version}, expected {SCHEMA_VERSION}')

    if not isinstance(ex.history, list) or len(ex.history) > MAX_HISTORY:
        errors.append(f'history must be a list of at most {MAX_HISTORY}')
    else:
        for h in ex.history:
            if not isinstance(h, dict) or not h.get('action') or not isinstance(h.get('page'), str):
                errors.append(f'bad history entry {h!r}')

    c = ex.candidates
    if not isinstance(c, list) or len(c) < 2:
        errors.append('need at least 2 candidates')
    elif any(not isinstance(a, str) or not a for a in c):
        errors.append('empty or non-text candidate')
    elif len(set(c)) != len(c):
        errors.append('duplicate candidates (actions must be distinct)')
    elif not isinstance(ex.label, int) or not 0 <= ex.label < len(c):
        errors.append(f'label {ex.label!r} out of range')
    else:
        if not is_usable_action(ex.target):
            errors.append(f'target {ex.target!r} is not a usable label')
        unusable = [a for a in c if not is_usable_action(a)]
        if unusable:
            warnings.append(f'{len(unusable)} unusable candidate label(s), e.g. {unusable[0]!r}')
    if ex.goal is not None and not isinstance(ex.goal, str):
        errors.append('goal must be text or null')
    return errors, warnings


# ---------------------------------------------------------------- what the model reads

def describe(page):
    """describe_page(), except that a website page without a known path (Mind2Web has no URLs) is described
    by its site only, instead of as the site's home page"""
    if page and page.get('site') != 'gmail' and not page.get('path'):
        return f"Website: {page.get('site', 'unknown')}." + (' A dialog is open.' if page.get('dialogOpen') else '')
    return describe_page(page)


def encode_query(ex, use_goal=False):
    """The text the model reads about the situation. Port this to JavaScript unchanged for the extension.
    Leaves out Jev's prompt wording ('The user is ...', the question): it is the same in every example."""
    parts = [describe(ex.page)]
    if use_goal and ex.goal:
        parts.append(f'Goal: {ex.goal.strip()}')
    if ex.history:
        steps = '; '.join(f"{action_text(h['action'])} [{h['page']}]" for h in ex.history)
        parts.append(f'Previous actions, oldest first: {steps}.')
    return ' '.join(parts)


def encode_candidate(action):
    """The text the model reads about one candidate action"""
    return action_text(action)


def pairs(ex, use_goal=False):
    """(query, candidate text) per candidate: the cross-encoder's inputs, in candidate order"""
    query = encode_query(ex, use_goal)
    return [(query, encode_candidate(a)) for a in ex.candidates]


# ---------------------------------------------------------------- training-time candidate sampling

def sample_candidates(ex, k=TRAIN_CANDIDATES, rng=None, hard=None):
    """A copy of ex with at most k candidates: the target, the `hard` negatives (if given, up to half
    of the rest), and random others. Keeps page order. Evaluation examples are never sampled."""
    if len(ex.candidates) <= k:
        return ex
    rng = rng or random.Random(0)
    others = [i for i in range(len(ex.candidates)) if i != ex.label]
    hard_ids = [i for i in others if hard and ex.candidates[i] in hard][: (k - 1) // 2]
    rest = [i for i in others if i not in hard_ids]
    keep = sorted([ex.label, *hard_ids, *rng.sample(rest, k - 1 - len(hard_ids))])
    copy = Example(**{**asdict(ex), 'candidates': [ex.candidates[i] for i in keep], 'label': keep.index(ex.label)})
    copy.meta = {**ex.meta, 'sampled_from': len(ex.candidates)}
    return copy


# ---------------------------------------------------------------- files

def write_jsonl(path, examples):
    """Writes examples, refusing any with errors. Returns the number written."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    seen, n = set(), 0
    with open(path, 'w', encoding='utf-8') as f:
        for ex in examples:
            errors, _ = problems(ex)
            if errors:
                raise ValueError(f'{ex.id}: {"; ".join(errors)}')
            if ex.id in seen:
                raise ValueError(f'duplicate id {ex.id}')
            seen.add(ex.id)
            f.write(ex.to_json() + '\n')
            n += 1
    return n


def read_jsonl(path):
    with open(path, encoding='utf-8') as f:
        return [Example.from_json(line) for line in f if line.strip()]


def main():
    """Checks JSONL files: python3 training/example_format.py data/mind2web/train.jsonl ..."""
    status = 0
    for path in sys.argv[1:]:
        examples = read_jsonl(path)
        n_err = n_warn = 0
        for ex in examples:
            errors, warnings = problems(ex)
            for e in errors:
                print(f'  ❌ {ex.id}: {e}')
            n_err += bool(errors)
            n_warn += bool(warnings)
        sizes = sorted(len(ex.candidates) for ex in examples) or [0]
        print(f'{path}: {len(examples)} examples, {n_err} with errors, {n_warn} with warnings, '
              f'candidates median {sizes[len(sizes) // 2]} / max {sizes[-1]}, '
              f'groups {len({ex.group for ex in examples})}')
        status |= n_err > 0
    sys.exit(status)


if __name__ == '__main__':
    main()
