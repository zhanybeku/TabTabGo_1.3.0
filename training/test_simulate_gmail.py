"""
test_simulate_gmail.py - Tests for simulate_gmail.py on made-up recorded pages, one or two per page state.

    python3 -m pytest training/ -q
"""

import json
import os
import subprocess
import sys

import pytest

from example_format import Example, problems, read_jsonl, write_jsonl
from simulate_gmail import KINDS, Pages, SimulationError, simulate, study_tasks

HERE = os.path.dirname(os.path.abspath(__file__))
NAV = ['Compose', 'Inbox', 'Starred', 'Drafts']
STATES = {   # page state -> what a recorded page in it offers (besides NAV)
    'inbox · list': ['select-email', 'star-email', 'open-email'],
    'drafts · list': ['select-email', 'open-email'],
    'starred · list': ['select-email', 'star-email', 'open-email'],
    'inbox · email open': ['Back to list', 'star-email', 'Reply'],
    'starred · email open': ['Back to list', 'star-email', 'Reply'],
    'drafts · compose': ['Save & close', 'Discard draft'],
    'inbox · compose': ['Save & close', 'Discard draft'],
}
TASKS = [('task_0101', 'readDraftTask'), ('task_0104', 'starTask'), ('task_0105', 'composeTask')]
TITLES = {'task_0101': 'Read the draft "FIRST MESSAGE"', 'task_0104': 'Star and unstar "Hello there!"',
          'task_0105': 'Compose and discard a message'}


def page_of(state):
    folder, view = state.split(' · ', 1)
    return {'site': 'gmail', 'folder': folder, 'emailOpen': view == 'email open',
            'composeOpen': view == 'compose', 'dialogOpen': view == 'compose'}


def recorded(group='P1', extra=()):
    """Two recorded pages per state, the second with one more action, labelled like export_tabtabgo.py"""
    out = []
    for state, actions in STATES.items():
        for variant in range(2):
            candidates = NAV + actions + list(extra) + (['Settings'] if variant else [])
            out.append(Example(id=f'tabtabgo:{group}_S1:{state}:{variant}', source='tabtabgo', group=group,
                               page=page_of(state), history=[], candidates=candidates, label=0,
                               meta={'state': state}))
    return out


def run(**options):
    return simulate(Pages(recorded()), **{'participants': 3, 'tasks': TASKS, 'titles': TITLES, **options})


def clicks(examples, group='SIM01'):
    return [(ex.meta['state'], ex.target) for ex in examples if ex.group == group]


def test_study_tasks_are_read_from_session_manager():
    tasks = study_tasks()
    assert len(tasks) == 10
    assert tasks[0] == ('task_0101', 'readDraftTask') and ('task_0105', 'composeTask') in tasks


def test_rate_zero_follows_the_protocol():
    examples, summary = run(rate=0, order='study')
    assert clicks(examples) == [
        ('inbox · list', 'Drafts'), ('drafts · list', 'open-email'), ('drafts · compose', 'Save & close'),
        ('drafts · list', 'Inbox'),
        # star task: Inbox is already shown, so its first step needs no click
        ('inbox · list', 'open-email'), ('inbox · email open', 'star-email'), ('inbox · email open', 'Inbox'),
        ('inbox · list', 'Starred'), ('starred · list', 'open-email'), ('starred · email open', 'star-email'),
        ('starred · email open', 'Inbox'),
        # compose task: discarding leaves the Inbox shown, so no last click
        ('inbox · list', 'Compose'), ('inbox · compose', 'Discard draft')]
    assert summary['clicks_off_script'] == 0 and summary['deviations'] == {}
    assert clicks(examples, 'SIM02') == clicks(examples)


def test_examples_are_valid_and_consistent():
    examples, _ = run(rate=0.5, participants=10)
    by_session = {}
    for ex in examples:
        assert problems(ex)[0] == []
        assert ex.source == 'simulated' and ex.group.startswith('SIM')
        assert ex.page == page_of(ex.meta['state'])
        assert ex.goal == TITLES[ex.meta['task']]
        by_session.setdefault(ex.meta['session'], []).append(ex)
    for session in by_session.values():
        for i, ex in enumerate(session):
            earlier = [{'action': e.target, 'page': e.meta['state']} for e in session[max(0, i - 5):i]]
            assert ex.history == earlier
        assert session[0].meta['state'] == 'inbox · list'


def test_every_deviation_happens_and_tasks_still_finish():
    examples, summary = run(rate=1.0, participants=30)    # SimulationError if a task ended on the wrong page
    assert set(summary['deviations']) == set(KINDS)
    assert summary['clicks_off_script'] == sum(ex.meta['deviation'] is not None for ex in examples) > 0
    # star, unstar, star: the email still ends up starred once per star step
    toggles = [ex for ex in examples if ex.meta['deviation'] == 'double_toggle']
    assert toggles and all(ex.target == 'star-email' for ex in toggles)


def test_only_the_chosen_kinds():
    _, summary = run(rate=1.0, kinds=['wrong_folder'])
    assert set(summary['deviations']) == {'wrong_folder'}


def test_shuffled_order_and_seed():
    a, _ = run(rate=0.3, seed=1)
    b, _ = run(rate=0.3, seed=1)
    c, _ = run(rate=0.3, seed=2)
    assert [ex.to_json() for ex in a] == [ex.to_json() for ex in b]
    assert [ex.to_json() for ex in a] != [ex.to_json() for ex in c]
    orders = {tuple(dict.fromkeys(ex.meta['task'] for ex in a if ex.group == g)) for g in ('SIM01', 'SIM02', 'SIM03')}
    assert all(set(order) == set(TITLES) for order in orders)


def test_pages_are_copied_from_recordings_only():
    pages = recorded()
    examples, _ = simulate(Pages(pages), participants=3, rate=0.5, tasks=TASKS, titles=TITLES)
    by_id = {p.id: p for p in pages}
    for ex in examples:
        assert ex.candidates == by_id[ex.meta['page_from']].candidates


def test_a_missing_page_state_is_an_error():
    pages = [p for p in recorded() if p.meta['state'] != 'starred · list']
    with pytest.raises(SimulationError):
        simulate(Pages(pages), participants=1, rate=0, tasks=TASKS, titles=TITLES)


def test_command_uses_only_the_page_groups(tmp_path):
    pages = tmp_path / 'all.jsonl'
    write_jsonl(str(pages), recorded('P1') + recorded('P2', extra=['Only on P2 pages']))
    out = tmp_path / 'sim.jsonl'
    result = subprocess.run([sys.executable, os.path.join(HERE, 'simulate_gmail.py'), '--out', str(out),
                             '--pages', str(pages), '--rate', '0.2', '--participants', '4'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    examples = read_jsonl(str(out))
    assert examples and len({ex.group for ex in examples}) == 4
    assert all(ex.meta['page_from'].startswith('tabtabgo:P1_') for ex in examples)
    assert not any('Only on P2 pages' in ex.candidates for ex in examples)
    summary = json.loads((tmp_path / 'sim.summary.json').read_text())
    assert summary['examples'] == len(examples) and summary['pages_from']['groups'] == ['P1']
