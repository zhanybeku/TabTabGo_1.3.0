"""
test_training_format.py - Tests for the shared example format and the label port.

    python3 -m pytest training/ -q

The parity test runs the extension's JavaScript (needs Node.js and `npm install --save-dev jsdom`)
and is skipped without them.
"""

import json
import os
import random
import shutil
import subprocess

import pytest

from example_format import (MAX_HISTORY, Example, encode_query, pairs, problems, read_jsonl,
                            sample_candidates, write_jsonl)
from labels import clean_label_outside_gmail, element_from_html, is_candidate, is_interactive, js_clean, \
    label_of, name_of, page_actions_of, role_of

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# Every branch of roleOf/nameOf/candidateLabel at least once. data-k names each element under test.
DOCUMENTS = [
    """<!DOCTYPE html><html><body>
    <button data-k="button-text">Compose</button>
    <a data-k="link" href="/inbox">  Inbox
        (3) </a>
    <a data-k="link-no-href">no href</a>
    <div data-k="aria-label" role="button" aria-label="Archive"><span>ignored</span></div>
    <span id="l1">Search</span><span id="l2">mail</span>
    <input data-k="labelledby" aria-labelledby="l1 l2 missing">
    <input data-k="labelledby-empty" aria-labelledby="nothing" aria-label="Fallback">
    <label for="q">Query</label><input data-k="label-for" id="q" type="text" value="typed text">
    <label>Remember me <input data-k="label-wrap" type="checkbox"></label>
    <input data-k="submit" type="submit" value="Send">
    <input data-k="submit-no-value" type="submit">
    <input data-k="image-input" type="image" alt="Go">
    <input data-k="search" type="search" placeholder="Search mail">
    <input data-k="number" type="number" aria-placeholder="Amount">
    <input data-k="range" type="range" title="Volume">
    <input data-k="radio" type="radio" data-tooltip="Pick">
    <input data-k="unknown-type" type="color">
    <button data-k="img-alt"><img alt=""><img alt="Settings"></button>
    <button data-k="svg-title"><svg><title>Close</title></svg></button>
    <button data-k="svg-label"><svg aria-label="Menu"></svg></button>
    <a data-k="role-img" href="#"><div role="img" aria-label="Logo"></div></a>
    <button data-k="disabled" disabled>Delete</button>
    <div data-k="aria-disabled" role="button" aria-disabled="true">Spam</div>
    <select data-k="select"><option>A</option><option>B</option></select>
    <select data-k="select-multiple" multiple aria-label="Pick many"><option>A</option></select>
    <select data-k="select-size" size="3" title="Sized"><option>A</option></select>
    <textarea data-k="textarea" placeholder="Message">draft</textarea>
    <div data-k="editable" contenteditable>Body text</div>
    <div contenteditable="true"><p data-k="editable-child">Inherited</p></div>
    <div data-k="not-editable" contenteditable="false">Plain</div>
    <span data-k="title-only" role="link" title="Tooltip only"></span>
    <div data-k="tooltip-only" role="button" data-tooltip="Labels"></div>
    <div data-k="nothing" role="button"></div>
    <div data-k="role-list" role="  tab  extra">Tab A</div>
    <div data-k="plain-div">Just text</div>
    <a data-k="script" href="#"><script>var x = 1;</script><style>.a{}</style>Real</a>
    <details><summary data-k="summary">More details</summary>x</details>
    <map name="m"><area data-k="area" href="/a" alt="Area"></map>
    <button data-k="spaces">Text with﻿BOM and　wide</button>
    <button data-k="long">""" + "word " * 30 + """end</button>
    <button data-k="emoji-boundary">""" + "a" * 79 + "\U0001F600" + """tail</button>
    <span data-k="menuitem" role="menuitemcheckbox">Starred</span>
    </body></html>""",
]

STRINGS = ['', '  a  b  ', '﻿BOM﻿', 'x y', 'tab\tand\nnewline', 'x\x1cy\x85z',
           'a' * 79 + '\U0001F600', 'a' * 100, ' line ', ' ']


def run_js():
    if not shutil.which('node') or not os.path.isdir(os.path.join(ROOT, 'node_modules', 'jsdom')):
        pytest.skip('needs Node.js and jsdom (npm install --save-dev jsdom)')
    result = subprocess.run(['node', os.path.join(HERE, 'check_label_parity.mjs')],
                            input=json.dumps({'documents': DOCUMENTS, 'strings': STRINGS}),
                            capture_output=True, text=True, encoding='utf-8', errors='surrogatepass', check=True)
    return json.loads(result.stdout)


def python_elements():
    import lxml.html
    out = []
    for html in DOCUMENTS:
        root = lxml.html.document_fromstring(html)
        for node in root.iter():
            if isinstance(node.tag, str) and node.get('data-k'):
                el = element_from_html(node, root)
                out.append({'k': node.get('data-k'), 'role': role_of(el), 'name': name_of(el),
                            'interactive': is_interactive(el), 'label': label_of(el)})
    return out


def test_labels_match_the_extension():
    js = run_js()
    py = {e['k']: e for e in python_elements()}
    assert [e['k'] for e in js['elements']] == list(py), 'both sides should see the same elements'
    mismatches = [(e['k'], field, e[field], py[e['k']][field])
                  for e in js['elements'] for field in ('role', 'name', 'interactive', 'label')
                  if e[field] != py[e['k']][field]]
    assert not mismatches, '\n'.join(f'{k}.{f}: js={j!r} py={p!r}' for k, f, j, p in mismatches)


def test_string_cleaning_matches_javascript():
    js = run_js()
    assert [js_clean(s, js['maxChars']) for s in STRINGS] == js['strings']


def test_some_expected_values():
    # Readable spot checks, independent of Node
    import lxml.html
    root = lxml.html.document_fromstring(DOCUMENTS[0])
    el = {n.get('data-k'): element_from_html(n, root) for n in root.iter()
          if isinstance(n.tag, str) and n.get('data-k')}
    assert label_of(el['link']) == 'Inbox (3)'
    assert name_of(el['labelledby']) == 'Search mail'
    assert name_of(el['label-for']) == 'Query'                  # never the typed text
    assert name_of(el['textarea']) == 'Message'                 # text fields: placeholder, not content
    assert not is_candidate(el['link-no-href'])
    assert not is_candidate(el['disabled'])
    assert not is_candidate(el['nothing'])
    assert label_of(el['script']) == 'Real'


def test_actions_group_gmail_rows_and_clean_labels():
    labels = ['Inbox (3)', 'Back to Inbox', 'Mark as unread', 'Some sender — a long subject line here',
              'Not starred', 'Another sender — another long subject', 'Inbox (3)']
    per_candidate, actions = page_actions_of(labels)
    assert per_candidate[1] == 'Back to list'
    assert per_candidate[2] == 'Mark as read/unread'
    assert per_candidate[4] == 'star-email'
    assert len(actions) == len(set(actions))


def test_other_websites_get_no_gmail_renaming():
    labels = ['Back to top', 'Back to Inbox', 'Mark as unread', 'A product with a long title here', 'Starred',
              'Another product with a long title', '\u200eSearch (⌘K)', '  Results,  12 new messages ']
    gmail, _ = page_actions_of(labels)
    other, actions = page_actions_of(labels, gmail=False)
    assert gmail[0] == 'Back to list' and gmail[4] == 'star-email'
    assert other == ['Back to top', 'Back to Inbox', 'Mark as unread', 'A product with a long title here',
                     'Starred', 'Another product with a long title', 'Search', 'Results']
    assert actions == other


def test_outside_gmail_cleaning_matches_clean_label_apart_from_renaming():
    import click_tables
    samples = ['  Inbox  ', '\u200fCompose (⌘N)', 'selected, unread, Alice, Lunch', 'Inbox 3 unread',
               'More options has menu', 'Next,', 'Ünïcödé ﬁ ligature', 'Back to top', 'Mark as read']
    for raw in samples:
        cleaned = clean_label_outside_gmail(raw)
        if any(pattern.match(cleaned) for pattern, _ in click_tables.OVERRIDES):
            assert click_tables.clean_label(raw) != cleaned, raw   # Gmail renames it; other sites don't
        else:
            assert click_tables.clean_label(raw) == cleaned, raw   # otherwise exactly the same clean-up


# ---------------------------------------------------------------- schema

def example(**kw):
    base = dict(id='tabtabgo:P1:1', source='tabtabgo', group='P1',
                page={'site': 'gmail', 'folder': 'inbox', 'emailOpen': False},
                history=[{'action': 'open-email', 'page': 'inbox · list'},
                         {'action': 'Back to list', 'page': 'inbox · email open'}],
                candidates=['Compose', 'open-email', 'Back to list', 'Settings'], label=1,
                goal='Read the newest email')
    return Example(**{**base, **kw})


def test_valid_example_has_no_problems():
    assert problems(example()) == ([], [])


@pytest.mark.parametrize('change, message', [
    (dict(source='kaggle'), 'unknown source'),
    (dict(group=''), 'empty group'),
    (dict(label=4), 'out of range'),
    (dict(candidates=['Compose']), 'at least 2'),
    (dict(candidates=['Compose', 'Compose']), 'duplicate'),
    (dict(candidates=['Compose', 'div'], label=1), 'not a usable label'),
    (dict(history=[{'action': 'Compose', 'page': 'x'}] * (MAX_HISTORY + 1)), 'at most'),
])
def test_invalid_examples_are_caught(change, message):
    errors, _ = problems(example(**change))
    assert any(message in e for e in errors), errors


def test_unusable_negatives_are_only_a_warning():
    errors, warnings = problems(example(candidates=['Compose', 'open-email', 'span'], label=1))
    assert not errors and warnings


def test_query_wording():
    ex = example()
    assert encode_query(ex) == ('Gmail web app. Folder: inbox. The email list is shown. Previous actions, oldest '
                                'first: Open an email from the list [inbox · list]; Back to the email list '
                                '[inbox · email open].')
    assert 'Goal: Read the newest email' in encode_query(ex, use_goal=True)
    assert 'Goal' not in encode_query(example(goal=None), use_goal=True)
    assert pairs(ex)[1][1] == 'Open an email from the list'


def test_sampling_keeps_target_and_page_order():
    ex = example(candidates=[f'Action {i}' for i in range(100)], label=57)
    hard = {'Action 56', 'Action 58'}
    for seed in range(20):
        s = sample_candidates(ex, k=40, rng=random.Random(seed), hard=hard)
        assert len(s.candidates) == 40 and s.target == 'Action 57'
        assert hard <= set(s.candidates)
        assert s.candidates == sorted(s.candidates, key=lambda a: int(a.split()[1]))
        assert problems(s)[0] == []
    assert sample_candidates(example(), k=40) is not None


def test_jsonl_round_trip(tmp_path):
    path = tmp_path / 'x.jsonl'
    assert write_jsonl(str(path), [example(), example(id='tabtabgo:P1:2')]) == 2
    assert read_jsonl(str(path))[0] == example()
    with pytest.raises(ValueError, match='duplicate id'):
        write_jsonl(str(path), [example(), example()])
    with pytest.raises(ValueError):
        write_jsonl(str(path), [example(label=9)])
