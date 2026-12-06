#!/usr/bin/env python3
"""
simulate_gmail.py - Made-up participants doing the study tasks, written as training examples (FORMAT.md).

Only the clicks are made up. Every page a simulated participant clicks on is a real recorded page:
its page fields and its whole candidate list are copied from a recorded example in the same page state
('inbox · list', 'drafts · compose', ...), by default from participant P1 only, so P2 stays an untouched test.
The simulator can therefore only visit states and take actions that were recorded: no search, no new pages.

Each simulated participant does the 10 study tasks of src/sessionManager.js (STUDY_TASKS), in shuffled
order (--order study keeps the protocol's order), with the protocol's steps. Before each step, with
probability --rate, they leave the script in one of these ways:

  wrong_folder   go to another folder first, then the right one
  repeat_nav     click a folder link twice, or although its folder is already shown
  skip_hop       leave out a folder on the way (an open email -> Starred, without Inbox first)
  back_button    leave an open email with "Back to list" instead of a folder link
  wrong_email    open an email, leave it again, then open the right one
  select_row     tick the row's checkbox before opening the email
  double_toggle  star, unstar, then star again

They come from how people slip up in general, not from a recording. Two of them do happen in P2's session
(repeat_nav, select_row; P1 also shows repeat_nav): leave them out with --kinds to keep every deviation
unseen in P2. Each participant favours some kinds over others (random weights per participant).
With --rate 0 --order study, every participant follows the protocol exactly, like P1.

One simplification: after select_row, the page is still a recorded page without a ticked row (P1 never ticked
one), so the selection toolbar's actions are missing from the candidates.

Usage:
  python3 training/simulate_gmail.py --rate 0.1 --out data/simulated/rate-0.1.jsonl

  # accuracy on P2 against how often people leave the script (trained on P1 + simulated, tested on P2)
  for r in 0 0.05 0.1 0.2 0.3; do
    python3 training/simulate_gmail.py --rate $r --out data/simulated/rate-$r.jsonl
    python3 training/train_ranker.py crossval --by group --only P2 --extra-train data/simulated/rate-$r.jsonl \\
        --epochs 10 --lr 5e-5 --out runs/sim-rate-$r
  done
  # the same without simulated data: trained on P1 alone, tested on P2
  python3 training/train_ranker.py crossval --by group --only P2 --epochs 10 --lr 5e-5 --out runs/p1-only

Writes the examples and, next to them, <name>.summary.json (deviations per kind, pages used).
"""

import argparse
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from example_format import MAX_HISTORY, Example, read_jsonl, write_jsonl  # noqa: E402
from export_tabtabgo import SESSION_MANAGER, study_task_titles  # noqa: E402

KINDS = ('wrong_folder', 'repeat_nav', 'skip_hop', 'back_button', 'wrong_email', 'select_row', 'double_toggle')

# The protocol's steps per task kind (sessionManager.js), as the action ids the recordings give those clicks
STEPS = {
    'readDraftTask': ['Drafts', 'open-email', 'Save & close', 'Inbox'],
    'starTask': ['Inbox', 'open-email', 'star-email', 'Inbox', 'Starred', 'open-email', 'star-email', 'Inbox'],
    'composeTask': ['Compose', 'Discard draft', 'Inbox'],
}
FOLDERS = {'Inbox': 'inbox', 'Drafts': 'drafts', 'Starred': 'starred'}   # folder link -> folder
START = 'inbox · list'


class SimulationError(Exception):
    pass


def study_tasks(path=SESSION_MANAGER):
    """[(taskId, kind)] in the order of STUDY_TASKS"""
    with open(path, encoding='utf-8') as f:
        source = f.read()
    tasks = re.findall(r'(\w+Task)\("(task_\d+)"', source)
    unknown = {kind for kind, _ in tasks if kind not in STEPS}
    if unknown:
        raise ValueError(f'unknown task kind(s) {sorted(unknown)} in sessionManager.js; add their steps to STEPS')
    return [(task_id, kind) for kind, task_id in tasks]


def list_of(state):
    return state.split(' · ')[0] + ' · list'


def next_state(state, action):
    """The page state after taking `action` in `state`, or None if this simulator doesn't make that move"""
    folder, view = state.split(' · ', 1)
    if action in FOLDERS:
        return None if view == 'compose' else f'{FOLDERS[action]} · list'   # no folder change over an open draft
    if view == 'list':
        if action == 'open-email':
            return 'drafts · compose' if folder == 'drafts' else f'{folder} · email open'   # a draft opens in compose
        if action == 'select-email':
            return state
        if action == 'Compose' and folder == 'inbox':
            return 'inbox · compose'
    if view == 'email open':
        if action == 'star-email':
            return state
        if action == 'Back to list':
            return list_of(state)
    if view == 'compose' and action in ('Save & close', 'Discard draft'):
        return list_of(state)
    return None


class Pages:
    """Recorded pages by page state; a click is placed on a recorded page that offered its action"""

    def __init__(self, examples):
        self.by_state = defaultdict(list)
        for ex in examples:
            if ex.page and ex.meta.get('state'):
                self.by_state[ex.meta['state']].append(ex)
        if START not in self.by_state:
            raise SimulationError(f'no recorded {START!r} page to start from')

    def offering(self, state, action):
        return [ex for ex in self.by_state.get(state, []) if action in ex.candidates]

    def can(self, state, action):
        after = next_state(state, action)
        return after is not None and after in self.by_state and bool(self.offering(state, action))


class Participant:
    def __init__(self, name, pages, rng, rate, weights):
        self.name, self.pages, self.rng, self.rate = name, pages, rng, rate
        self.weights = weights                                  # deviation kind -> how much this person favours it
        self.state, self.clicks, self.deviations = START, [], Counter()

    def click(self, action, task, deviation=None):
        if not self.pages.can(self.state, action):
            raise SimulationError(f'{self.name}: no recorded way to take {action!r} on {self.state!r}')
        page = self.rng.choice(self.pages.offering(self.state, action))
        self.clicks.append({'state': self.state, 'action': action, 'page': page, 'task': task,
                            'deviation': deviation})
        self.state = next_state(self.state, action)

    def possible(self, step, upcoming):
        """The deviations that fit this step, on this page"""
        can, kinds = self.pages.can, []
        view = self.state.split(' · ', 1)[1]
        if step in FOLDERS and view != 'compose':
            target = f'{FOLDERS[step]} · list'
            if self.wrong_folders(target):
                kinds.append('wrong_folder')
            kinds.append('repeat_nav')
            if upcoming and upcoming[0] in FOLDERS:
                kinds.append('skip_hop')
            if view == 'email open' and can(self.state, 'Back to list'):
                kinds.append('back_button')
        if step == 'open-email' and view == 'list':
            if self.leave_options(next_state(self.state, 'open-email')):
                kinds.append('wrong_email')
            if can(self.state, 'select-email'):
                kinds.append('select_row')
        if step == 'star-email':
            kinds.append('double_toggle')
        return [kind for kind in kinds if kind in self.weights]

    def wrong_folders(self, target):
        return [link for link in FOLDERS if f'{FOLDERS[link]} · list' not in (target, self.state)
                and self.pages.can(self.state, link)]

    def leave_options(self, opened):
        """Clicks that bring someone back from an opened email to its list"""
        if opened is None or opened not in self.pages.by_state:
            return []
        links = ['Save & close'] if opened.endswith('compose') else ['Back to list'] + list(FOLDERS)
        return [a for a in links if next_state(opened, a) == list_of(opened) and self.pages.can(opened, a)]

    def pick(self, step, upcoming):
        if self.rng.random() >= self.rate:
            return None
        kinds = self.possible(step, upcoming)
        if not kinds:
            return None
        return self.rng.choices(kinds, weights=[self.weights[k] for k in kinds])[0]

    def do(self, step, upcoming, task):
        kind = self.pick(step, upcoming)
        if kind:
            self.deviations[kind] += 1
        if step in FOLDERS:
            target = f'{FOLDERS[step]} · list'
            if kind == 'skip_hop':
                return
            if kind == 'wrong_folder':
                self.click(self.rng.choice(self.wrong_folders(target)), task, kind)
            if kind == 'back_button':
                self.click('Back to list', task, kind)
            if self.state != target:          # a folder already shown isn't clicked (sessionManager's PAGE_TARGETS)
                self.click(step, task)
            if kind == 'repeat_nav':
                self.click(step, task, kind)
            return
        if kind == 'select_row':
            self.click('select-email', task, kind)
        if kind == 'wrong_email':
            listed = self.state
            self.click('open-email', task, kind)
            self.click(self.rng.choice(self.leave_options(self.state)), task, kind)
            assert self.state == listed
        if kind == 'double_toggle':
            self.click(step, task, kind)
            self.click(step, task, kind)
        self.click(step, task)

    def run(self, tasks):
        for task_id, kind in tasks:
            steps = STEPS[kind]
            for i, step in enumerate(steps):
                self.do(step, steps[i + 1:], task_id)
            if self.state != START:
                raise SimulationError(f'{self.name}: task {task_id} ended on {self.state!r}')


def simulate(pages, participants=20, sessions=1, rate=0.1, order='shuffled', kinds=KINDS, seed=0,
             tasks=None, titles=None):
    """(examples, summary)"""
    rng = random.Random(seed)
    tasks = tasks if tasks is not None else study_tasks()
    titles = titles if titles is not None else study_task_titles()
    examples, deviations, used = [], Counter(), set()
    for p in range(1, participants + 1):
        group = f'SIM{p:02d}'
        habits = {kind: rng.random() for kind in kinds}   # the same in all of this person's sessions
        for s in range(1, sessions + 1):
            session_id = f'{group}_S{s}'
            person = Participant(session_id, pages, rng, rate, habits)
            person.run(rng.sample(tasks, len(tasks)) if order == 'shuffled' else list(tasks))
            deviations += person.deviations
            for i, c in enumerate(person.clicks):
                history = person.clicks[max(0, i - MAX_HISTORY):i]
                page = c['page']
                used.add(page.id)
                examples.append(Example(
                    id=f'simulated:{session_id}:{i:03d}',
                    source='simulated',
                    group=group,
                    page=dict(page.page),
                    history=[{'action': h['action'], 'page': h['state']} for h in history],
                    candidates=list(page.candidates),
                    label=page.candidates.index(c['action']),
                    goal=titles.get(c['task']),
                    meta={'session': f'{session_id} (simulated)', 'state': c['state'],
                          'prev_state': person.clicks[i - 1]['state'] if i else None, 'task': c['task'],
                          'deviation': c['deviation'], 'page_from': page.id, 'rate': rate},
                ))
    summary = {
        'participants': participants, 'sessions_each': sessions, 'rate': rate, 'order': order,
        'kinds': list(kinds), 'seed': seed, 'examples': len(examples),
        'clicks_off_script': sum(ex.meta['deviation'] is not None for ex in examples),
        'deviations': dict(sorted(deviations.items())),
        'states': dict(sorted(Counter(ex.meta['state'] for ex in examples).items())),
        'recorded_pages_used': len(used),
    }
    return examples, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--out', required=True, help='JSONL file to write, e.g. data/simulated/rate-0.1.jsonl')
    parser.add_argument('--rate', type=float, default=0.1, help='chance of leaving the script before a step (default 0.1)')
    parser.add_argument('--participants', type=int, default=20, help='simulated participants (default 20)')
    parser.add_argument('--sessions', type=int, default=1, help='sessions per participant (default 1)')
    parser.add_argument('--order', choices=['shuffled', 'study'], default='shuffled', help='task order (default shuffled)')
    parser.add_argument('--kinds', nargs='+', choices=KINDS, default=list(KINDS), help='deviations allowed (default all)')
    parser.add_argument('--pages', default=os.path.join(HERE, '..', 'data', 'tabtabgo', 'all.jsonl'),
                        help='recorded examples to copy pages from (default data/tabtabgo/all.jsonl)')
    parser.add_argument('--page-groups', nargs='+', default=['P1'],
                        help='participants whose pages may be copied (default P1; keep test participants out)')
    parser.add_argument('--seed', type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.rate <= 1:
        sys.exit('--rate must be between 0 and 1')

    recorded = [ex for ex in read_jsonl(args.pages) if ex.group in args.page_groups]
    if not recorded:
        sys.exit(f'No examples of {", ".join(args.page_groups)} in {args.pages}')
    examples, summary = simulate(Pages(recorded), args.participants, args.sessions, args.rate, args.order,
                                 args.kinds, args.seed)
    summary['pages_from'] = {'file': os.path.abspath(args.pages), 'groups': args.page_groups}

    write_jsonl(args.out, examples)
    summary_path = os.path.splitext(args.out)[0] + '.summary.json'
    with open(summary_path, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"{summary['examples']} examples from {args.participants} simulated participant(s), "
          f"{summary['clicks_off_script']} clicks off the script ({summary['clicks_off_script'] / max(1, summary['examples']):.0%})")
    print(f"deviations: {summary['deviations'] or 'none'}")
    print(f"pages copied from {', '.join(args.page_groups)}: {summary['recorded_pages_used']} recorded pages used")
    print(f'written to {os.path.abspath(args.out)} (+ {os.path.basename(summary_path)})')


if __name__ == '__main__':
    main()
