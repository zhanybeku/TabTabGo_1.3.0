"""
test_export_tabtabgo.py - Tests for export_tabtabgo.py on made-up recordings in the extension's export format.

    python3 -m pytest training/ -q
"""

import json
import os
import subprocess
import sys

import pytest

from example_format import encode_query, read_jsonl
from export_tabtabgo import export, study_task_titles

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

INBOX = {'site': 'gmail', 'folder': 'inbox', 'emailOpen': False, 'composeOpen': False, 'dialogOpen': False}
OPEN = {**INBOX, 'emailOpen': True}
# What Gmail rules log as a list page: nav, then rows (row label, star, subject link)
LIST = ['Compose', 'Inbox 3 unread', 'Starred', 'Sent',
        'Alice Example, Lunch tomorrow? — are you free at noon', 'Not starred', 'Lunch tomorrow?',
        'Bob Example, Report draft — please have a look', 'Starred', 'Report draft']
EMAIL = ['Compose', 'Inbox', 'Back to Inbox', 'Archive', 'Delete', 'Mark as unread', 'Reply']


def click(ts, candidates, index, page, prev=None, text='', role=None, match='on', **extra):
    context = {'candidates': candidates, 'clickedCandidateIndex': index, 'clickedRole': role,
               'clickMatch': match, 'pageState': {**page, **extra}, 'prevPageState': prev}
    return {'timestamp': ts, 'elementText': text, 'context': context}


def session(participant, num, mode, tasks):
    return {'participantId': participant, 'sessionId': f'{participant}_S{num}', 'mode': mode,
            'detection': 'gmail-rules', 'tasks': tasks}


@pytest.fixture
def recordings(tmp_path):
    p1 = session('P1', 1, 'record', [
        {'taskId': 'free_recording', 'title': 'Free recording', 'interactions': [
            click(1000, LIST, 4, INBOX, text='Alice Example'),                  # open-email (row)
            click(2000, EMAIL, 2, OPEN, INBOX),                                  # Back to list
            click(3000, LIST, None, INBOX, OPEN, text='Compose'),                # matched by text
            click(4000, LIST, 4, INBOX, text='x', role='checkbox'),              # select-email: not an option
            click(5000, LIST, -1, INBOX, text='??'),                             # hit nothing: not usable
            {'timestamp': 6000, 'elementText': 'old'},                           # no context
        ]},
    ])
    p2 = session('P2', 1, 'tabtabgo', [
        {'taskId': 'task_0204', 'interactions': [                              # no title, like real exports
            click(1000, LIST, 5, INBOX, text='', secretUrl='#inbox/FMfcgz'),    # star-email; extra key dropped
            click(2000, EMAIL, 3, OPEN, INBOX, text='Archive'),
        ]},
    ])
    paths = []
    for data in (p1, p2):
        path = tmp_path / f"{data['sessionId']}_{data['mode']}_2026-11-28.json"
        path.write_text(json.dumps(data), encoding='utf-8')
        paths.append(str(path))
    return paths


def test_export_counts_and_exclusions(recordings):
    examples, summary = export(recordings)
    assert summary['usable_clicks'] == 6
    assert summary['clicks_without_target'] == 1
    assert summary['excluded'] == {'clicked action not among the page options': 1}
    assert summary['examples'] == len(examples) == 5
    assert summary['examples_per_group'] == {'P1': 3, 'P2': 2}


def test_examples_have_the_right_targets(recordings):
    examples, _ = export(recordings)
    targets = [(ex.group, ex.meta['timestamp'], ex.target) for ex in examples]
    assert targets == [('P1', 1000, 'open-email'), ('P1', 2000, 'Back to list'), ('P1', 3000, 'Compose'),
                       ('P2', 1000, 'star-email'), ('P2', 2000, 'Archive')]


def test_history_matches_jev_replay(recordings):
    examples, _ = export(recordings)
    third = examples[2]
    assert third.history == [{'action': 'open-email', 'page': 'inbox · list'},
                             {'action': 'Back to list', 'page': 'inbox · email open'}]
    assert examples[3].history == []  # a new session starts without history


def test_goal_and_privacy(recordings):
    examples, _ = export(recordings)
    assert examples[0].goal is None                         # free recording
    assert examples[3].goal == 'Star and unstar "Hello there!"'
    assert 'secretUrl' not in examples[3].page               # only the fields the descriptions use
    assert encode_query(examples[3]).startswith('Gmail web app. Folder: inbox.')


def test_command_line_split(recordings, tmp_path):
    out = tmp_path / 'out'
    result = subprocess.run([sys.executable, os.path.join(HERE, 'export_tabtabgo.py'), *recordings,
                             '--out', str(out), '--test-groups', 'P2'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert len(read_jsonl(out / 'all.jsonl')) == 5
    assert {ex.group for ex in read_jsonl(out / 'test.jsonl')} == {'P2'}
    assert {ex.group for ex in read_jsonl(out / 'train.jsonl')} == {'P1'}
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['split'] == {'test_groups': ['P2'], 'train': 3, 'test': 2}

    bad = subprocess.run([sys.executable, os.path.join(HERE, 'export_tabtabgo.py'), *recordings,
                          '--out', str(out), '--test-groups', 'P9'], capture_output=True, text=True)
    assert bad.returncode != 0 and 'Unknown participant' in bad.stderr


def test_same_clicks_as_jev_replay(recordings):
    """Every exported click is one jev_replay would score, with the same options"""
    sys.path.insert(0, os.path.join(ROOT, 'analysis'))
    from click_tables import load_clicks, page_actions
    clicks, _ = load_clicks(recordings)
    usable = {(c['session'], c['timestamp']): page_actions(c) for c in clicks if c['action'] is not None}
    for ex in export(recordings)[0]:
        assert usable[(ex.meta['session'], ex.meta['timestamp'])] == ex.candidates


def test_every_study_task_has_a_title():
    titles = study_task_titles()
    assert len(titles) == 10
    assert titles['task_0101'] == 'Read the draft "FIRST MESSAGE"'
    assert titles['task_0204'] == 'Star and unstar "Hello there!"'
    assert titles['task_0205'] == 'Compose and discard a message'


def test_unknown_task_kind_is_an_error(tmp_path):
    js = tmp_path / 'sessionManager.js'
    js.write_text('STUDY_TASKS = [ archiveTask("task_0301") ]')
    with pytest.raises(ValueError, match='archiveTask'):
        study_task_titles(str(js))
