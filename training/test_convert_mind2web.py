"""
test_convert_mind2web.py - Tests for convert_mind2web.py on a made-up task shaped like Mind2Web's data:
attribute names with '_' for '-', text in <text> nodes, bounding_box_rect on every element, and
data_pw_testid_buckeye marking a step's element (see Mind2Web's src/data_utils/dom_utils.py).

    python3 -m pytest training/ -q
"""

import json
import os
import subprocess
import sys

from convert_mind2web import convert_files, convert_task, diagnose_step, page_elements, parse_page
from example_format import encode_query, read_jsonl

HERE = os.path.dirname(os.path.abspath(__file__))


def box(x, y, w=80, h=30):
    return f'bounding_box_rect="{x},{y},{w},{h}"'


def text(n, value):
    return f'<text backend_node_id="{n}" bounding_box_rect="-1,-1,-1,-1">{value}</text>'


PAGE = f'''<html backend_node_id="1" {box(0, 0, 1280, 3000)}><body backend_node_id="2" {box(0, 0, 1280, 3000)}>
<a backend_node_id="3" href="#main" {box(-1000, -1000, 1, 1)}>{text(4, "Skip to main content")}</a>
<nav backend_node_id="5" {box(0, 0, 1280, 60)}>
  <a backend_node_id="6" href="/flights" {box(10, 10)}>{text(60, "Flights")}</a>
  <a backend_node_id="7" href="/hotels" {box(100, 10)}><span backend_node_id="8" {box(105, 12, 50, 20)}>{text(80, "Hotels")}</span></a>
  <button backend_node_id="9" aria_label="Open menu" data_pw_testid_buckeye="uid-menu" {box(200, 10, 30, 30)}><svg backend_node_id="10" {box(205, 15, 20, 20)}></svg></button>
  <div backend_node_id="11" role="button" aria_hidden="true" {box(300, 10)}>{text(110, "Hidden")}</div>
  <button backend_node_id="12" bounding_box_rect="-1,-1,-1,-1">{text(120, "Not rendered")}</button>
  <button backend_node_id="13" disabled="" {box(400, 10)}>{text(130, "Disabled")}</button>
  <a backend_node_id="14" href="/tiny" {box(500, 10, 4, 4)}>{text(140, "Tiny")}</a>
</nav>
<select backend_node_id="20" aria_label="Reservation type" {box(10, 100)}><option backend_node_id="21">Pickup</option></select>
<label backend_node_id="22" for="where" {box(10, 140)}>{text(220, "Where")}</label>
<input backend_node_id="23" id="where" type="search" placeholder="Find a location" {box(100, 140)}/>
<div backend_node_id="30" role="button" {box(10, 200)}><button backend_node_id="31" {box(12, 202, 70, 26)}>{text(310, "Search")}</button></div>
<ul backend_node_id="40" {box(10, 300, 600, 300)}>
  <li backend_node_id="41" {box(10, 300, 600, 30)}><a backend_node_id="42" href="/r/1" {box(10, 300, 300, 30)}>{text(420, "Golden Dragon")}</a></li>
  <li backend_node_id="43" {box(10, 340, 600, 30)}><a backend_node_id="44" href="/r/2" {box(10, 340, 300, 30)}>{text(440, "Pizza Place")}</a></li>
</ul>
<div backend_node_id="50" {box(10, 700, 300, 30)}>{text(500, "Just some text")}</div>
</body></html>'''


def step(uid, op, target=None, original=True):
    positives = [] if target is None else [
        {'tag': 'x', 'backend_node_id': str(target), 'is_original_target': original,
         'is_top_level_target': True, 'attributes': json.dumps({'backend_node_id': str(target)})}]
    return {'action_uid': uid, 'raw_html': PAGE, 'cleaned_html': '<html/>',
            'operation': {'op': op, 'original_op': op, 'value': ''},
            'pos_candidates': positives, 'neg_candidates': []}


TASK = {
    'annotation_id': 'task-1', 'website': 'exploretock', 'domain': 'Travel', 'subdomain': 'Restaurant',
    'confirmed_task': 'Find pickup restaurants in Boston',
    'action_reprs': ['[combobox] Reservation type -> SELECT: Pickup', '[searchbox] -> TYPE: Boston',
                     '[span] Hotels -> CLICK', '[button] -> CLICK', '[div] text -> CLICK',
                     '[div] Search -> CLICK', '[a] -> CLICK'],
    'actions': [
        step('s1', 'SELECT', 20),            # history only: 'Reservation type'
        step('s2', 'TYPE', 23),              # history only: 'Where' (its <label>)
        step('s3', 'CLICK', 8),              # a <span> inside the Hotels link
        step('uid-menu', 'CLICK'),           # no positive candidate: found by data_pw_testid_buckeye
        step('s5', 'CLICK', 50),             # plain text: nothing the extension would offer
        step('s6', 'CLICK', 30),             # the outer role=button div (inner button has the same name)
        step('s7', 'CLICK', 999),            # not on the page
    ],
}


def test_page_elements_follow_the_extension_rules():
    root, index = parse_page(PAGE)
    labels = [label for _, label in page_elements(root, index)]
    assert labels == ['Flights', 'Hotels', 'Open menu', 'Reservation type', 'Where', 'Search',
                      'Golden Dragon', 'Pizza Place']
    # not offered: off-page skip link, aria-hidden, not rendered, disabled, 4x4 px, and the inner
    # "Search" button inside the outer one with the same name


def test_task_steps():
    examples, outcome = convert_task(TASK)
    assert [(ex.meta['step'], ex.target, ex.meta['matched']) for ex in examples] == [
        (2, 'Hotels', 'candidate/inside'), (3, 'Open menu', 'testid/on'), (5, 'Search', 'candidate/on')]
    assert outcome['SELECT step (history only)'] == 1
    assert outcome['TYPE step (history only)'] == 1
    assert outcome["excluded: annotated element is not (in) an element the extension would offer"] == 1
    assert outcome['excluded: annotated element not found in raw_html'] == 1


def test_history_and_query():
    examples, _ = convert_task(TASK)
    first = examples[0]
    assert first.history == [{'action': 'Reservation type', 'page': 'exploretock'},
                             {'action': 'Where', 'page': 'exploretock'}]
    assert [h['action'] for h in examples[2].history] == ['Reservation type', 'Where', 'Hotels', 'Open menu']
    assert first.group == 'exploretock' and first.goal == 'Find pickup restaurants in Boston'
    assert encode_query(first) == ('Website: exploretock. Previous actions, oldest first: '
                                   'Reservation type [exploretock]; Where [exploretock].')
    assert 'Boston' not in encode_query(first)            # no goal unless asked for
    assert 'Goal: Find pickup' in encode_query(first, use_goal=True)


def test_files_and_command_line(tmp_path):
    other = {**TASK, 'annotation_id': 'task-2', 'website': 'united'}
    paths = []
    for i, tasks in enumerate([[TASK], [other]]):
        path = tmp_path / f'train_{i}.json'
        path.write_text(json.dumps(tasks), encoding='utf-8')
        paths.append(str(path))

    examples, outcome, n_tasks = convert_files(paths, workers=1)
    assert n_tasks == 2 and len(examples) == 6
    assert convert_files(paths, limit_tasks=1, workers=1)[2] == 1

    out = tmp_path / 'out'
    result = subprocess.run([sys.executable, os.path.join(HERE, 'convert_mind2web.py'), *paths,
                             '--out', str(out), '--val-websites', '1', '--workers', '2'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    train, val = read_jsonl(out / 'train.jsonl'), read_jsonl(out / 'val.jsonl')
    assert len(train) == 3 and len(val) == 3
    assert {ex.group for ex in train}.isdisjoint({ex.group for ex in val})
    summary = json.loads((out / 'summary.json').read_text())
    assert summary['examples'] == 6 and summary['websites'] == 2


def test_explain_names_the_cause():
    def page(body):
        return {'action_uid': 'u', 'operation': {'op': 'CLICK'},
                'pos_candidates': [{'backend_node_id': '9', 'is_original_target': True}],
                'raw_html': f'<html backend_node_id="1" {box(0, 0, 1280, 900)}><body backend_node_id="2" '
                            f'{box(0, 0, 1280, 900)}>{body}</body></html>'}
    cases = {
        f'<div backend_node_id="9" {box(10, 10)}>{text(90, "Plain")}</div>': 'nothing clickable around it',
        f'<span backend_node_id="9" is_clickable="true" {box(10, 10)}>{text(90, "Boston")}</span>':
            'clickable only by script (no clickable tag or role)',
        f'<a backend_node_id="8" {box(10, 10)}><span backend_node_id="9" {box(10, 10)}>{text(90, "Go")}</span></a>':
            'nothing clickable around it',   # an <a> with neither href nor is_clickable is not a link
        f'<button backend_node_id="9" bounding_box_rect="-1,-1,-1,-1">{text(90, "Hidden")}</button>':
            'hidden, too small or off the page',
        f'<button backend_node_id="9" {box(10, 10)}><svg backend_node_id="91" {box(10, 10, 20, 20)}></svg></button>':
            'no accessible name',
        f'<button backend_node_id="9" disabled="" {box(10, 10)}>{text(90, "Off")}</button>': 'disabled',
    }
    for body, cause in cases.items():
        assert diagnose_step(page(body))[0] == cause, body
    offered = f'<button backend_node_id="9" {box(10, 10)}>{text(90, "Fine")}</button><a backend_node_id="7" href="/" {box(10, 50)}>{text(70, "Other")}</a>'
    assert diagnose_step(page(offered)) is None


def test_explain_command(tmp_path):
    path = tmp_path / 'train_0.json'
    path.write_text(json.dumps([TASK]), encoding='utf-8')
    result = subprocess.run([sys.executable, os.path.join(HERE, 'convert_mind2web.py'), str(path), '--explain'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert '[div] text -> CLICK  ->  nothing clickable around it' in result.stdout
    assert '1  nothing clickable around it' in result.stdout


def page_of(body):
    return (f'<html backend_node_id="1" {box(0, 0, 1280, 900)}><body backend_node_id="2" {box(0, 0, 1280, 900)}>'
            f'{body}</body></html>')


def labels_on(body):
    root, index = parse_page(page_of(body))
    return [label for _, label in page_elements(root, index)]


def test_links_without_href_marked_clickable_are_links():
    # As in Mind2Web: no href anywhere; Chrome's is_clickable marks the real links
    body = (f'<a backend_node_id="3" is_clickable="true" aria_label="Search" {box(10, 10, 56, 56)}>'
            f'<span backend_node_id="4" {box(24, 24, 28, 28)}><svg backend_node_id="5" {box(24, 24, 28, 28)}></svg></span></a>'
            f'<a backend_node_id="6" is_clickable="true" {box(10, 100, 152, 44)}>{text(60, "Shop by Category")}</a>'
            f'<a backend_node_id="7" {box(10, 200)}>{text(70, "Not a link")}</a>')
    assert labels_on(body) == ['Search', 'Shop by Category']


def test_unlinked_label_next_to_the_field():
    # The exploretock pattern: <label> (no for) beside the <div> wrapping the <select>
    mui = (f'<div backend_node_id="10" {box(110, 607, 265, 78)}>'
           f'<label backend_node_id="11" {box(206, 627, 112, 14)}>{text(110, "Reservation type")}</label>'
           f'<div backend_node_id="12" {box(110, 607, 264, 78)}>'
           f'<select backend_node_id="13" id="reservations-city-search-type" name="type" {box(110, 607, 264, 78)}>'
           f'<option backend_node_id="14">Pickup</option></select></div></div>')
    assert labels_on(mui) == ['Reservation type']

    # Two fields under one wrapper: which label goes with which is unclear, so neither gets one
    two = (f'<div backend_node_id="20" {box(0, 0, 600, 80)}>'
           f'<label backend_node_id="21" {box(0, 0, 100, 14)}>{text(210, "First")}</label>'
           f'<input backend_node_id="22" type="text" {box(0, 20, 200, 40)}/>'
           f'<label backend_node_id="23" {box(300, 0, 100, 14)}>{text(230, "Last")}</label>'
           f'<input backend_node_id="24" type="text" {box(300, 20, 200, 40)}/></div>')
    assert labels_on(two) == []

    # A field's own name still wins over a nearby label
    named = (f'<div backend_node_id="30" {box(0, 0, 600, 80)}><label backend_node_id="31" {box(0, 0, 100, 14)}>'
             f'{text(310, "Nearby")}</label><input backend_node_id="32" aria_label="Own name" {box(0, 20, 200, 40)}/></div>')
    assert labels_on(named) == ['Own name']


def test_no_gmail_renaming_on_other_websites():
    from convert_mind2web import convert_step
    body = (f'<a backend_node_id="3" is_clickable="true" {box(10, 10)}>{text(30, "Back to search results")}</a>'
            f'<button backend_node_id="4" {box(10, 60)}>{text(40, "Back to top")}</button>')
    action = {'action_uid': 'u', 'raw_html': page_of(body), 'operation': {'op': 'CLICK'},
              'pos_candidates': [{'backend_node_id': '3', 'is_original_target': True}]}
    result = convert_step(action)
    assert result['actions'] == ['Back to search results', 'Back to top']
    assert result['target'] == 'Back to search results'
