#!/usr/bin/env python3
"""
export_tabtabgo.py - Turns TabTabGo session recordings into training/evaluation examples (FORMAT.md).

Uses the same clicks, actions, options and history as analysis/jev_replay.py, so a model scored on
this export is scored on exactly the clicks Jev and the click tables were scored on:
  - clicks: load_clicks(), keeping those with an action (jev_replay's "usable" clicks)
  - candidates: page_actions(), Jev's options
  - history: the session's previous usable clicks, at most 5

Some usable clicks can't become examples, e.g. when the clicked action isn't among the page's
options. They are counted in summary.json, so accuracy can still be reported over all usable clicks
(a click that can't be predicted counts as a miss, as it does for Jev).

Usage:
  python3 training/export_tabtabgo.py ~/Downloads/P*_S*.json
  python3 training/export_tabtabgo.py ~/Downloads/P*_S*.json --test-groups P3 P4

Writes to data/tabtabgo/ (change with --out): all.jsonl, summary.json, and with --test-groups
also train.jsonl and test.jsonl.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from click_tables import load_clicks, page_actions  # noqa: E402

from example_format import MAX_HISTORY, Example, problems, write_jsonl  # noqa: E402
from labels import is_usable_action  # noqa: E402

# The page-state fields describe_page() and state_key() read. Anything else a recording holds stays out.
PAGE_KEYS = ('site', 'path', 'folder', 'emailOpen', 'composeOpen', 'dialogOpen')
FREE_RECORDING = 'free_recording'


def session_info(paths):
    """Per session label (as load_clicks names it): participant, and the task of each click by timestamp"""
    info = {}
    for path in paths:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        session = f"{data.get('sessionId', '?')} ({path.rsplit('/', 1)[-1]})"
        tasks = {}
        for task in data.get('tasks', []):
            for item in task.get('interactions', []):
                if item.get('timestamp') is not None:
                    tasks[item['timestamp']] = task
        info[session] = {
            'session_id': data.get('sessionId', '?'),
            'participant': data.get('participantId') or data.get('sessionId', '?').split('_')[0],
            'tasks': tasks,
        }
    return info


SESSION_MANAGER = os.path.join(HERE, '..', 'src', 'sessionManager.js')
# The title each task-making function in sessionManager.js gives (keep in step with that file)
TITLE_OF_KIND = {
    'readDraftTask': lambda subject: f'Read the draft "{subject}"',
    'starTask': lambda _: 'Star and unstar "Hello there!"',
    'composeTask': lambda _: 'Compose and discard a message',
}


def study_task_titles(path=SESSION_MANAGER):
    """taskId -> title, read from the STUDY_TASKS list (recordings store only the taskId)"""
    with open(path, encoding='utf-8') as f:
        source = f.read()
    titles = {}
    for kind, task_id, subject in re.findall(r'(\w+Task)\("(task_\d+)"(?:,\s*"([^"]*)")?', source):
        if kind not in TITLE_OF_KIND:
            raise ValueError(f'{task_id}: unknown task kind {kind}() in sessionManager.js; add it to TITLE_OF_KIND')
        titles[task_id] = TITLE_OF_KIND[kind](subject)
    return titles


def goal_of(task, titles):
    """The study task's title, which states the goal ('Star and unstar "Hello there!"'); none in free recording"""
    if not task or task.get('taskId') == FREE_RECORDING:
        return None
    return task.get('title') or titles.get(task.get('taskId'))


def export(paths, history_size=MAX_HISTORY):
    """(examples, summary)"""
    clicks, skipped = load_clicks(paths)
    usable = [c for c in clicks if c['action'] is not None]
    info = session_info(paths)
    titles = study_task_titles()

    examples, excluded = [], Counter()
    ids = Counter()
    by_session = {}
    for c in usable:
        by_session.setdefault(c['session'], []).append(c)

    for session, session_clicks in by_session.items():
        meta_session = info[session]
        for i, click in enumerate(session_clicks):
            candidates = page_actions(click)
            action = click['action']
            if action not in candidates:
                excluded['clicked action not among the page options'] += 1
                continue
            if not is_usable_action(action):
                excluded['clicked action has no usable label'] += 1
                continue
            if len(candidates) < 2:
                excluded['page offered only one option'] += 1
                continue

            history = session_clicks[max(0, i - history_size):i] if history_size else []
            page = click['page']
            task = meta_session['tasks'].get(click['timestamp'])
            base_id = f"tabtabgo:{meta_session['session_id']}:{click['timestamp']}"
            ids[base_id] += 1
            example = Example(
                id=base_id if ids[base_id] == 1 else f'{base_id}:{ids[base_id]}',
                source='tabtabgo',
                group=meta_session['participant'],
                page={k: page[k] for k in PAGE_KEYS if k in page} if page else None,
                history=[{'action': h['action'], 'page': h['state']} for h in history],
                candidates=candidates,
                label=candidates.index(action),
                goal=goal_of(task, titles),
                meta={'session': session, 'timestamp': click['timestamp'], 'mode': click['mode'],
                      'detection': click['detection'], 'state': click['state'],
                      'prev_state': click['prev_state'], 'matched_by': click['how'],
                      'task': task.get('taskId') if task else None},
            )
            errors, _ = problems(example)
            if errors:
                excluded[f'invalid: {errors[0]}'] += 1
                continue
            examples.append(example)

    summary = {
        'files': len(paths),
        'clicks_recorded': len(clicks) + sum(skipped.values()),
        'clicks_without_context': dict(skipped),
        'clicks_without_target': len(clicks) - len(usable),
        'usable_clicks': len(usable),
        'examples': len(examples),
        'excluded': dict(excluded),
        'examples_per_group': dict(sorted(Counter(ex.group for ex in examples).items())),
        'examples_per_mode': dict(sorted(Counter(ex.meta['mode'] for ex in examples).items())),
        'examples_with_goal': sum(ex.goal is not None for ex in examples),
        'history_size': history_size,
    }
    return examples, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('files', nargs='+', help='session JSON files exported by TabTabGo')
    parser.add_argument('--out', default=os.path.join(HERE, '..', 'data', 'tabtabgo'),
                        help='output folder (default data/tabtabgo)')
    parser.add_argument('--history', type=int, default=MAX_HISTORY, help=f'previous actions kept (default {MAX_HISTORY})')
    parser.add_argument('--test-groups', nargs='+', metavar='PARTICIPANT',
                        help='participants for test.jsonl (the rest go to train.jsonl), e.g. P3 P4')
    args = parser.parse_args()

    examples, summary = export(args.files, args.history)
    if not examples:
        sys.exit('No examples. Are these TabTabGo session files with click context?')

    out = os.path.abspath(args.out)
    write_jsonl(os.path.join(out, 'all.jsonl'), examples)
    if args.test_groups:
        unknown = set(args.test_groups) - {ex.group for ex in examples}
        if unknown:
            sys.exit(f"Unknown participant(s): {', '.join(sorted(unknown))}. "
                     f"Known: {', '.join(summary['examples_per_group'])}")
        test = [ex for ex in examples if ex.group in args.test_groups]
        train = [ex for ex in examples if ex.group not in args.test_groups]
        write_jsonl(os.path.join(out, 'train.jsonl'), train)
        write_jsonl(os.path.join(out, 'test.jsonl'), test)
        summary['split'] = {'test_groups': sorted(args.test_groups), 'train': len(train), 'test': len(test)}
    with open(os.path.join(out, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"{summary['usable_clicks']} usable clicks -> {summary['examples']} examples "
          f"({summary['examples'] / summary['usable_clicks']:.0%})")
    for reason, n in summary['excluded'].items():
        print(f'  excluded: {n} {reason}')
    print(f"per participant: {summary['examples_per_group']}")
    print(f"per mode: {summary['examples_per_mode']}")
    print(f"with a task goal: {summary['examples_with_goal']}")
    if 'split' in summary:
        print(f"train {summary['split']['train']} / test {summary['split']['test']} "
              f"(test: {', '.join(summary['split']['test_groups'])})")
    print(f'written to {out}')


if __name__ == '__main__':
    main()
