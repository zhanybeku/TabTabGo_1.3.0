#!/usr/bin/env python3
"""
convert_mind2web.py - Turns Mind2Web (osunlp/Mind2Web on Hugging Face) into examples in our format (FORMAT.md).

For each CLICK step, it finds the elements on the page the way the extension's Dynamic detection would,
names them like the extension, groups them into actions, and records which action the annotator took:

  1. Page elements: every element of raw_html matching INTERACTIVE_SELECTOR that is interactive,
     visible, at least 6x6 px and named; inside another one with the same name -> dropped
     (findInteractiveElements in pageReader.js). Mind2Web's own candidate lists are not used for this:
     they come from a different heuristic than the extension's.
  2. Target: the annotated element (is_original_target, else the first positive candidate, else the
     element whose data_pw_testid_buckeye is the step's action_uid). When it isn't one of the page
     elements itself (e.g. a <span> inside a button), the closest page element around it is used,
     else the first one inside it.
  3. Labels and actions: labels.py (candidateLabel, then the label clean-up without Gmail's renaming and
     email-row grouping: "Back to top" stays "Back to top" instead of becoming Gmail's 'Back to list').

TYPE and SELECT steps don't become examples (the extension doesn't predict typing), but the field
they used still goes into the history of later steps, as the extension's history would show it.
The task text is kept in `goal` for the ablation; the model doesn't read it by default.

What Mind2Web's snapshots lost, and how it's restored (for every element on the page, not only targets):
  - Links have no href: an <a>/<area> that Chrome marked is_clickable is a link again.
  - Some <label>s are no longer linked to their field: a field without a name takes the text of a
    <label> without `for` from the nearest wrapper (up to 3 levels up) that holds only that field.

What Mind2Web can't tell us, and how it's handled:
  - The URL: pages have no path, and are described as 'Website: <site>.'
  - Computed styles: visibility comes from the bounding box (no box, zero size or off the page's top/left
    edge = hidden) and aria-hidden/inert ancestors.

Usage (download first, see the README section in FORMAT.md):
  python3 training/convert_mind2web.py data/raw/mind2web/data/train/*.json --limit-tasks 20   # quick look
  python3 training/convert_mind2web.py data/raw/mind2web/data/train/*.json --explain   # why steps are excluded

Writes to data/mind2web/ (change with --out): train.jsonl, val.jsonl (whole websites held out), summary.json.
"""

import argparse
import json
import os
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from lxml import etree

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from click_tables import state_key  # noqa: E402

from example_format import MAX_HISTORY, Example, problems, write_jsonl  # noqa: E402
from labels import (INTERACTIVE_ROLES, MIN_SIZE_PX, Element, HtmlIndex, _text, candidate_label,  # noqa: E402
                    element_from_html, features_of, is_interactive, is_usable_action,
                    matches_interactive_selector, page_actions_of, role_of)

# ---------------------------------------------------------------- reading Mind2Web's HTML

def html_attribute_name(name):
    """Mind2Web replaced every non-word character in attribute names with '_' (aria-label -> aria_label).
    Turn back the ones the extension reads."""
    for prefix in ('aria_', 'data_'):
        if name.startswith(prefix):
            return prefix[:-1] + '-' + name[len(prefix):]
    return name


def parse_page(raw_html):
    """The page as an lxml tree with HTML attribute names, and its index.
    Mind2Web's snapshots have no href on any link. Chrome marks links (and elements with click handlers)
    is_clickable, so an <a>/<area> marked is_clickable gets its href back (empty: the URL is unknown)."""
    root = etree.fromstring(raw_html.encode('utf-8'), etree.XMLParser(huge_tree=True, recover=True))
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        renamed = {k: html_attribute_name(k) for k in node.attrib if html_attribute_name(k) != k}
        for old, new in renamed.items():
            node.set(new, node.attrib.pop(old))
        if node.tag.lower() in ('a', 'area') and node.get('href') is None and node.get('is_clickable') is not None:
            node.set('href', '')
    return root, HtmlIndex(root)


LABELABLE_FIELDS = ('input', 'select', 'textarea')
UNLINKED_LABEL_LEVELS = 3


def _labelable(node):
    tag = node.tag.lower() if isinstance(node.tag, str) else ''
    return tag in LABELABLE_FIELDS and not (tag == 'input' and (node.get('type') or '').lower() == 'hidden')


def unlinked_label_text(node):
    """Text of a <label> the snapshot no longer links to this field (Mind2Web lost `for` links: a form library's
    <label> sits next to the field's wrapper). Taken from the nearest ancestor, up to 3 levels up, that holds
    this field as its only field and a <label> without `for`; '' if there is none or it's ambiguous."""
    if not _labelable(node):
        return ''
    for ancestor in list(node.iterancestors())[:UNLINKED_LABEL_LEVELS]:
        fields = [d for d in ancestor.iterdescendants() if _labelable(d)]
        if fields != [node]:
            return ''
        labels = [d for d in ancestor.iterdescendants()
                  if isinstance(d.tag, str) and d.tag.lower() == 'label' and d.get('for') is None]
        if labels:
            return ' '.join(_text(label) for label in labels)
    return ''


def element_and_features(node, root, index):
    """The extension's view of an element (labels.py), plus the label link the snapshot lost"""
    el = element_from_html(node, root, index)
    features = features_of(el)
    if not features['name']:
        label = unlinked_label_text(node)
        if label:
            el.label_text = label
            features = features_of(el)
    return el, features


def bounding_box(node):
    """(x, y, width, height) from Mind2Web's bounding_box_rect, or None"""
    try:
        x, y, w, h = (float(v) for v in (node.get('bounding_box_rect') or '').split(','))
    except ValueError:
        return None
    return x, y, w, h


def is_visible(node):
    """isVisible + the size check, with what a snapshot has: the box and aria-hidden/inert ancestors"""
    box = bounding_box(node)
    if box is None:
        return False
    x, y, w, h = box
    if w < MIN_SIZE_PX or h < MIN_SIZE_PX or x + w <= 0 or y + h <= 0:
        return False
    for n in [node, *node.iterancestors()]:
        if n.get('aria-hidden') == 'true' or n.get('inert') is not None:
            return False
    return True


def page_elements(root, index):
    """findInteractiveElements on a Mind2Web page: [(node, label)] in document order"""
    found = {}
    for node in root.iter():
        if not isinstance(node.tag, str) or node.tag == 'text' or not matches_interactive_selector(node):
            continue
        light = Element(tag=node.tag.lower(), attrs={k.lower(): v for k, v in node.attrib.items()})
        if role_of(light) not in INTERACTIVE_ROLES and not node.get('contenteditable'):
            continue
        if not is_visible(node):
            continue
        el, features = element_and_features(node, root, index)
        if not is_interactive(el) or not features['name']:
            continue
        found[node] = (features['name'], candidate_label(features))

    kept = []
    for node, (name, label) in found.items():
        outer = next((found[a] for a in node.iterancestors() if a in found), None)
        if outer is None or outer[0] != name:
            kept.append((node, label))
    return kept


def find_target(root, action):
    """The annotated element: is_original_target, else the first positive candidate, else data_pw_testid_buckeye"""
    positives = action.get('pos_candidates') or []
    ordered = sorted(positives, key=lambda c: not c.get('is_original_target'))
    for candidate in ordered:
        node_id = str(candidate.get('backend_node_id'))
        match = root.xpath(f'//*[@backend_node_id="{node_id}"]')
        if match:
            return match[0], 'candidate'
    uid = action.get('action_uid')
    if uid:
        match = root.xpath(f'//*[@data-pw_testid_buckeye="{uid}"]')
        if match:
            return match[0], 'testid'
    return None, None


def target_element(target, elements):
    """Index into elements of the element the click lands on: the target, the closest one around it,
    or the first one inside it"""
    position = {node: i for i, (node, _) in enumerate(elements)}
    if target in position:
        return position[target], 'on'
    for ancestor in target.iterancestors():
        if ancestor in position:
            return position[ancestor], 'inside'
    for descendant in target.iterdescendants():
        if descendant in position:
            return position[descendant], 'contains'
    return None, None


# ---------------------------------------------------------------- one step, one task

def convert_step(action):
    """{'actions', 'target', 'how'} or {'excluded': reason}"""
    raw_html = action.get('raw_html')
    if not raw_html:
        return {'excluded': 'no raw_html'}
    try:
        root, index = parse_page(raw_html)
    except etree.XMLSyntaxError:
        return {'excluded': 'raw_html does not parse'}
    target, found_by = find_target(root, action)
    if target is None:
        return {'excluded': 'annotated element not found in raw_html'}
    elements = page_elements(root, index)
    if not elements:
        return {'excluded': 'no page elements'}
    i, how = target_element(target, elements)
    if i is None:
        return {'excluded': 'annotated element is not (in) an element the extension would offer'}
    per_element, actions = page_actions_of([label for _, label in elements], gmail=False)
    return {'actions': actions, 'target': per_element[i], 'how': f'{found_by}/{how}'}


def convert_task(task, history_size=MAX_HISTORY):
    """(examples, Counter of what happened to each step) for one Mind2Web task"""
    website = task.get('website') or '?'
    page = {'site': website}  # no URLs in Mind2Web
    examples, outcome, history = [], Counter(), []
    for step, action in enumerate(task.get('actions') or []):
        op = (action.get('operation') or {}).get('op', '?')
        result = convert_step(action)
        if 'excluded' in result:
            outcome[f"excluded: {result['excluded']}"] += 1
            continue
        target = result['target']
        if op == 'CLICK':
            if not is_usable_action(target):
                outcome['excluded: target has no usable label'] += 1
            elif len(result['actions']) < 2:
                outcome['excluded: page offered only one option'] += 1
            else:
                example = Example(
                    id=f"mind2web:{task.get('annotation_id', '?')}:{action.get('action_uid', step)}",
                    source='mind2web',
                    group=website,
                    page=dict(page),
                    history=history[-history_size:] if history_size else [],
                    candidates=result['actions'],
                    label=result['actions'].index(target),
                    goal=task.get('confirmed_task'),
                    meta={'step': step, 'domain': task.get('domain'), 'subdomain': task.get('subdomain'),
                          'action_repr': (task.get('action_reprs') or [None] * (step + 1))[step],
                          'matched': result['how']},
                )
                errors, _ = problems(example)
                if errors:
                    outcome[f'excluded: invalid ({errors[0]})'] += 1
                else:
                    examples.append(example)
                    outcome[f"example ({result['how']})"] += 1
        else:
            outcome[f'{op} step (history only)'] += 1
        if is_usable_action(target):
            history.append({'action': target, 'page': state_key(page)})
    return examples, outcome


def _convert_task_json(args):
    task, history_size = args
    examples, outcome = convert_task(task, history_size)
    return [ex.to_json() for ex in examples], outcome


def slim(task):
    """Only the fields convert_task reads: workers get much less to copy (no cleaned_html, no neg_candidates)"""
    keep_task = ('annotation_id', 'website', 'domain', 'subdomain', 'confirmed_task', 'action_reprs')
    keep_action = ('action_uid', 'raw_html', 'operation', 'pos_candidates')
    return {**{k: task.get(k) for k in keep_task},
            'actions': [{k: a.get(k) for k in keep_action} for a in task.get('actions') or []]}


def convert_files(paths, history_size=MAX_HISTORY, limit_tasks=None, workers=None):
    """(examples, outcome Counter, number of tasks) over Mind2Web JSON files, one file in memory at a time"""
    examples, outcome, n_tasks = [], Counter(), 0
    pool = ProcessPoolExecutor(max_workers=workers) if workers != 1 else None
    try:
        for path in paths:
            if limit_tasks and n_tasks >= limit_tasks:
                break
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
            tasks = data if isinstance(data, list) else [data]
            if limit_tasks:
                tasks = tasks[:limit_tasks - n_tasks]
            jobs = [(slim(task), history_size) for task in tasks]
            del data, tasks
            results = pool.map(_convert_task_json, jobs, chunksize=2) if pool else map(_convert_task_json, jobs)
            for lines, task_outcome in results:
                examples.extend(Example.from_json(line) for line in lines)
                outcome.update(task_outcome)
                n_tasks += 1
                if n_tasks % 50 == 0:
                    print(f'  {n_tasks} tasks, {len(examples)} examples', file=sys.stderr)
            del jobs
            print(f'  done {os.path.basename(path)}: {n_tasks} tasks, {len(examples)} examples', file=sys.stderr)
    finally:
        if pool:
            pool.shutdown()
    return examples, outcome, n_tasks


def summarize(examples, outcome, n_tasks):
    sizes = sorted(len(ex.candidates) for ex in examples) or [0]
    targets = Counter(ex.target for ex in examples)
    return {
        'tasks': n_tasks,
        'steps': sum(outcome.values()),
        'examples': len(examples),
        'outcome': dict(outcome.most_common()),
        'websites': len({ex.group for ex in examples}),
        'candidates_per_example': {'median': sizes[len(sizes) // 2], 'p90': sizes[int(len(sizes) * 0.9)],
                                   'max': sizes[-1]},
        'history_lengths': dict(sorted(Counter(len(ex.history) for ex in examples).items())),
        'most_common_targets': dict(targets.most_common(30)),
        'distinct_targets': len(targets),
    }


# ---------------------------------------------------------------- why a step was excluded (--explain)

def _describe_node(node):
    attrs = []
    for key in ('role', 'href', 'aria-label', 'is_clickable', 'disabled', 'aria-hidden', 'type'):
        value = node.get(key)
        if value is not None:
            attrs.append(key if key in ('href', 'is_clickable', 'disabled') else f'{key}="{value[:30]}"')
    box = node.get('bounding_box_rect') or 'no box'
    text = ' '.join(_text(node).split())[:40]
    return f"<{node.tag}{' ' + ' '.join(attrs) if attrs else ''}> box={box}" + (f' "{text}"' if text else '')


def diagnose_step(action):
    """(cause, details) for a step whose annotated element the extension wouldn't offer, else None"""
    raw_html = action.get('raw_html')
    if not raw_html:
        return None
    root, index = parse_page(raw_html)
    target, _ = find_target(root, action)
    if target is None:
        return None
    elements = page_elements(root, index)
    if target_element(target, elements)[0] is not None:
        return None

    chain = [n for n in [target, *target.iterancestors()] if isinstance(n.tag, str) and n.tag not in ('html', 'body')]
    cause = None
    for node in chain:
        if not matches_interactive_selector(node):
            continue
        el, features = element_and_features(node, root, index)
        if role_of(el) not in INTERACTIVE_ROLES:
            continue
        if not is_interactive(el):
            cause = 'disabled'
        elif not is_visible(node):
            box = bounding_box(node)
            cause = 'no bounding box' if box is None else 'hidden, too small or off the page'
        elif not features['name']:
            cause = 'no accessible name'
        else:
            cause = 'other (passes every check)'
        break
    if cause is None:
        if any(n.get('is_clickable') is not None for n in chain):
            cause = 'clickable only by script (no clickable tag or role)'
        else:
            cause = 'nothing clickable around it'
    return cause, [_describe_node(n) for n in chain[:4]]


def explain(paths, limit_tasks, show):
    """Prints why annotated elements were excluded, over the first limit_tasks tasks"""
    causes, shown, n_tasks = Counter(), 0, 0
    for path in paths:
        with open(path, encoding='utf-8') as f:
            tasks = json.load(f)
        for task in tasks:
            if n_tasks >= limit_tasks:
                break
            n_tasks += 1
            for step, action in enumerate(task.get('actions') or []):
                result = diagnose_step(action)
                if result is None:
                    continue
                cause, chain = result
                causes[cause] += 1
                if shown < show:
                    shown += 1
                    reprs = task.get('action_reprs') or []
                    print(f"\n[{task.get('website')}] {reprs[step] if step < len(reprs) else '?'}  ->  {cause}")
                    for depth, line in enumerate(chain):
                        print(f"    {'  ' * depth}{line}")
        if n_tasks >= limit_tasks:
            break
    print(f'\nWhy annotated elements were excluded ({n_tasks} tasks):')
    for cause, n in causes.most_common():
        print(f'  {n:5d}  {cause}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('files', nargs='+', help='Mind2Web train JSON files (data/train/train_*.json)')
    parser.add_argument('--out', default=os.path.join(HERE, '..', 'data', 'mind2web'),
                        help='output folder (default data/mind2web)')
    parser.add_argument('--history', type=int, default=MAX_HISTORY, help=f'previous actions kept (default {MAX_HISTORY})')
    parser.add_argument('--val-websites', type=int, default=None,
                        help='websites held out for val.jsonl (default: 10%% of them; 0 = everything in train.jsonl)')
    parser.add_argument('--limit-tasks', type=int, help='convert only the first N tasks (for a quick look)')
    parser.add_argument('--workers', type=int, default=None, help='processes (default: all cores; 1 = no pool)')
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--explain', type=int, metavar='N', nargs='?', const=15,
                        help='instead of converting: count why annotated elements were excluded, '
                             'and show N of them (default 15). Uses --limit-tasks, else 20 tasks.')
    args = parser.parse_args()

    if args.explain is not None:
        explain(args.files, args.limit_tasks or 20, args.explain)
        return

    examples, outcome, n_tasks = convert_files(args.files, args.history, args.limit_tasks, args.workers)
    if not examples:
        print(json.dumps(dict(outcome), indent=2))
        sys.exit('No examples. Are these Mind2Web train files?')

    summary = summarize(examples, outcome, n_tasks)
    out = os.path.abspath(args.out)
    websites = sorted({ex.group for ex in examples})
    n_val = round(len(websites) * 0.1) if args.val_websites is None else args.val_websites
    n_val = max(0, min(n_val, len(websites) - 1))
    val_sites = set(random.Random(args.seed).sample(websites, n_val)) if n_val else set()
    train = [ex for ex in examples if ex.group not in val_sites]
    val = [ex for ex in examples if ex.group in val_sites]
    write_jsonl(os.path.join(out, 'train.jsonl'), train)
    if val:
        write_jsonl(os.path.join(out, 'val.jsonl'), val)
    summary['split'] = {'train': len(train), 'val': len(val), 'val_websites': sorted(val_sites)}
    with open(os.path.join(out, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"{n_tasks} tasks, {summary['steps']} steps -> {len(examples)} examples "
          f"from {summary['websites']} websites")
    for what, n in summary['outcome'].items():
        print(f'  {n:6d}  {what}')
    c = summary['candidates_per_example']
    print(f"actions per page: median {c['median']}, p90 {c['p90']}, max {c['max']}")
    print(f"most common targets: {list(summary['most_common_targets'])[:12]}")
    print(f"train {len(train)} / val {len(val)} (val websites: {', '.join(sorted(val_sites)) or '-'})")
    print(f'written to {out}')


if __name__ == '__main__':
    main()
