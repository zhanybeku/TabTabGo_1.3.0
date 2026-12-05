#!/usr/bin/env python3
"""
labels.py - Names elements of other websites (Mind2Web, WebLINX, ...) exactly like the extension does,
so training data and the live extension produce the same candidate labels.

Three steps, each a port of the extension:
  1. role_of / name_of / is_interactive   <- src/tabtabgologic/pageReader.js (Dynamic detection)
  2. candidate_label                      <- candidateLabel() in src/content.js
  3. page_actions_of / action_of_element  <- analysis/click_tables.py (clean_label, candidate_action),
                                             itself the reference for src/tabtabgologic/pageActions.js

Elements are described with Element records, so converters can fill them from raw HTML
(element_from_html, needs lxml) or from a dataset's own attribute lists.

Not ported (the converters do these, since they need the whole page): visibility, the 6 px
minimum size, and dropping an element nested in another one with the same name.

training/check_label_parity.mjs runs the JavaScript on the same HTML; test_training_format.py runs it.
"""

import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
from click_tables import (COUNTS, INVISIBLE, SHORTCUT, STATE_PREFIX, SUFFIXES, TAG_NAMES,  # noqa: E402
                          candidate_action, clean_label)
from jev_replay import ACTION_TEXT  # noqa: E402

# ---------------------------------------------------------------- JavaScript string behaviour

# JavaScript's \s (and what .trim() removes) is not Python's \s: it includes U+FEFF, but not
# U+001C-U+001F or U+0085. Spelled out so labels match the extension's character for character.
JS_SPACE = '\t\n\v\f\r    -     　﻿'
JS_SPACES = re.compile(f'[{JS_SPACE}]+')
JS_TRIM = re.compile(f'^[{JS_SPACE}]+|[{JS_SPACE}]+$')


def js_slice(text, n):
    """JavaScript's text.slice(0, n): counts UTF-16 units, so an emoji counts twice"""
    data = text.encode('utf-16-le', 'surrogatepass')
    return data[:2 * n].decode('utf-16-le', 'surrogatepass')


def js_clean(text, max_chars):
    """(text || '').replace(/\\s+/g, ' ').trim().slice(0, max_chars)"""
    return js_slice(JS_TRIM.sub('', JS_SPACES.sub(' ', text or '')), max_chars)


# ---------------------------------------------------------------- 1. pageReader.js

WIDGET_ROLES = [
    'button', 'link', 'checkbox', 'radio', 'switch', 'tab',
    'menuitem', 'menuitemcheckbox', 'menuitemradio', 'option', 'treeitem',
    'textbox', 'searchbox', 'combobox', 'listbox', 'slider', 'spinbutton',
]
INTERACTIVE_ROLES = set(WIDGET_ROLES)
TEXT_ENTRY_ROLES = {'textbox', 'searchbox', 'combobox', 'spinbutton'}
INPUT_ROLES = {
    'button': 'button', 'submit': 'button', 'reset': 'button', 'image': 'button',
    'checkbox': 'checkbox', 'radio': 'radio', 'range': 'slider', 'number': 'spinbutton', 'search': 'searchbox',
}
NAME_MAX_CHARS = 80
MIN_SIZE_PX = 6  # pageReader.js: smaller elements are not meant to be clicked
DISABLEABLE_TAGS = {'button', 'input', 'select', 'textarea', 'optgroup', 'option', 'fieldset'}


@dataclass
class Element:
    """What the extension reads from a DOM element. Fill what the dataset has; leave the rest empty."""
    tag: str                                    # lowercase tag name, e.g. 'button'
    attrs: dict = field(default_factory=dict)   # HTML attributes by their HTML names ('aria-label', 'data-tooltip')
    text: str = ''                  # visible text (innerText)
    labelledby_text: str = ''       # text of the elements aria-labelledby points to (ids resolved)
    label_text: str = ''            # text of the element's <label>s
    image_alt: str = ''             # first img[alt]/svg[aria-label]/[role=img][aria-label] inside: alt or aria-label
    svg_title: str = ''             # text of the first <svg><title> inside
    content_editable: bool = False  # isContentEditable (inherited from ancestors)

    def attr(self, name):
        return self.attrs.get(name) or ''


def role_of(el):
    """Explicit ARIA role, else the role the tag implies (port of roleOf)"""
    explicit = (el.attrs.get('role') or '').split()
    if explicit and explicit[0]:
        return explicit[0]
    tag = el.tag
    if tag in ('a', 'area'):
        return 'link' if 'href' in el.attrs else ''
    if tag in ('button', 'summary'):
        return 'button'
    if tag == 'input':
        return INPUT_ROLES.get((el.attr('type') or 'text').lower(), 'textbox')
    if tag == 'select':
        try:
            size = int(el.attr('size') or 0)
        except ValueError:
            size = 0
        return 'listbox' if 'multiple' in el.attrs or size > 1 else 'combobox'
    if tag == 'textarea' or el.content_editable:
        return 'textbox'
    return ''


def name_of(el):
    """Accessible name, in the order browsers use (port of nameOf)"""
    clean = lambda text: js_clean(text, NAME_MAX_CHARS)  # noqa: E731

    if el.attr('aria-labelledby'):
        text = clean(el.labelledby_text)
        if text:
            return text

    aria_label = clean(el.attr('aria-label'))
    if aria_label:
        return aria_label

    text = clean(el.label_text)
    if text:
        return text

    input_type = el.attr('type').lower()
    if el.tag == 'input' and input_type in ('button', 'submit', 'reset'):
        value = clean(el.attr('value'))
        if value:
            return value
    if el.tag == 'input' and input_type == 'image':
        alt = clean(el.attr('alt'))
        if alt:
            return alt

    if role_of(el) not in TEXT_ENTRY_ROLES and el.tag != 'select':
        for text in (el.text, el.image_alt, el.svg_title):
            text = clean(text)
            if text:
                return text

    return clean(el.attr('placeholder') or el.attr('aria-placeholder') or el.attr('title') or el.attr('data-tooltip'))


def is_interactive(el):
    """A widget role and not disabled (port of isInteractive)"""
    if role_of(el) not in INTERACTIVE_ROLES:
        return False
    disabled = el.tag in DISABLEABLE_TAGS and 'disabled' in el.attrs
    return not (disabled or el.attr('aria-disabled') == 'true')


def is_candidate(el):
    """Would Dynamic detection offer this element? (interactive and named; visibility/size not checked)"""
    return is_interactive(el) and bool(name_of(el))


# ---------------------------------------------------------------- 2. candidateLabel (content.js)

LABEL_MAX_CHARS = 80  # JEV_LABEL_MAX_CHARS
EXTRACTED_TEXT_MAX_CHARS = 220  # extractFeatures() keeps this much text


def features_of(el):
    """The fields of extractFeatures() that candidateLabel reads, plus `name` as Dynamic detection sets it"""
    title, aria_label, tooltip = el.attr('title'), el.attr('aria-label'), el.attr('data-tooltip')
    text = (JS_TRIM.sub('', el.text) or el.attr('value') or el.attr('placeholder') or el.attr('alt')
            or title or aria_label or tooltip or '')
    return {
        'name': name_of(el),
        'ariaLabel': aria_label,
        'tooltip': tooltip,
        'text': js_slice(JS_TRIM.sub('', text), EXTRACTED_TEXT_MAX_CHARS),
        'title': title,
        'tagName': el.tag,
    }


def candidate_label(features):
    """Port of candidateLabel(): the first non-empty of name, ariaLabel, tooltip, text, title, tagName"""
    for key in ('name', 'ariaLabel', 'tooltip', 'text', 'title', 'tagName'):
        if features.get(key):
            return js_clean(features[key], LABEL_MAX_CHARS)
    return ''


def label_of(el):
    return candidate_label(features_of(el))


# ---------------------------------------------------------------- 3. actions (click_tables.py)

def clean_label_outside_gmail(raw):
    """clean_label() without its Gmail renaming (OVERRIDES): on other websites "Back to top" must stay
    "Back to top", not become Gmail's 'Back to list'. Same steps otherwise (test_training_format checks)."""
    s = unicodedata.normalize('NFKC', raw or '')
    s = INVISIBLE.sub('', s)
    s = SHORTCUT.sub('', s)
    while STATE_PREFIX.match(s):
        s = STATE_PREFIX.sub('', s, count=1)
    s = COUNTS.sub('', s)
    s = SUFFIXES.sub('', s)
    return re.sub(r'\s+', ' ', s).strip(' ,.')


def page_actions_of(labels, gmail=True):
    """Each candidate's action, and the page's distinct actions in page order, like page_actions()
    with Dynamic detection (a row's first element is its checkbox).
    gmail=False (other websites): no Gmail renaming and no email-row/star grouping, just cleaned labels."""
    if gmail:
        per_candidate = [candidate_action(labels, j, row_start_is_checkbox=True) for j in range(len(labels))]
    else:
        per_candidate = [clean_label_outside_gmail(label) for label in labels]
    actions = []
    for action in per_candidate:
        if action and action not in actions:
            actions.append(action)
    return per_candidate, actions


def action_text(action):
    """How an action is shown to the model (and to Jev)"""
    return ACTION_TEXT.get(action, action)


def is_usable_action(action):
    """Empty labels and bare tag names ('div', 'button') say nothing about what a click does"""
    return bool(action) and action.strip().lower() not in TAG_NAMES


# ---------------------------------------------------------------- HTML -> Element (needs lxml)

LABELABLE_TAGS = {'button', 'input', 'meter', 'output', 'progress', 'select', 'textarea'}
NO_TEXT_TAGS = {'script', 'style', 'noscript', 'template'}


def _text(node):
    """Text of a node without <script>/<style> (an approximation of innerText: hidden text is included)"""
    if not isinstance(node.tag, str) or node.tag.lower() in NO_TEXT_TAGS:
        return ''
    parts = [node.text or '']
    for child in node:
        parts.append(_text(child))
        parts.append(child.tail or '')
    return ''.join(parts)


def _attrs(node):
    return {k.lower(): v for k, v in node.attrib.items()}


def _content_editable(node):
    for n in [node, *node.iterancestors()]:
        value = n.get('contenteditable')
        if value is not None:
            return value.lower() in ('', 'true', 'plaintext-only')
    return False


class HtmlIndex:
    """Lookups over one document, built once per page: element ids and <label for> targets"""

    def __init__(self, root):
        self.root = root
        self.by_id, self.labels_for, self.position = {}, {}, {}
        for i, n in enumerate(root.iter()):
            if not isinstance(n.tag, str):
                continue
            self.position[n] = i
            if n.get('id'):
                self.by_id.setdefault(n.get('id'), n)  # getElementById: the first one
            if n.tag.lower() == 'label' and n.get('for') is not None:
                self.labels_for.setdefault(n.get('for'), []).append(n)


def _labels(node, index):
    """node.labels: <label for=id> elements, and a wrapping <label> without `for`, in document order"""
    tag = node.tag.lower()
    if tag not in LABELABLE_TAGS or (tag == 'input' and (node.get('type') or '').lower() == 'hidden'):
        return []
    found = list(index.labels_for.get(node.get('id'), [])) if node.get('id') else []
    for label in node.iterancestors():
        if isinstance(label.tag, str) and label.tag.lower() == 'label' and label.get('for') is None:
            # A <label> without `for` labels its first labelable descendant only
            first = next((d for d in label.iterdescendants()
                          if isinstance(d.tag, str) and d.tag.lower() in LABELABLE_TAGS), None)
            if first is node:
                found.append(label)
    return sorted(set(found), key=lambda n: index.position.get(n, 0))


def _first_image(node):
    """querySelector('img[alt]:not([alt=""]), svg[aria-label], [role="img"][aria-label]')"""
    for d in node.iterdescendants():
        if not isinstance(d.tag, str):
            continue
        tag = d.tag.lower()
        if (tag == 'img' and d.get('alt')) or (tag == 'svg' and d.get('aria-label') is not None) or \
                ((d.get('role') or '').strip() == 'img' and d.get('aria-label') is not None):
            return d
    return None


def element_from_html(node, root=None, index=None):
    """An Element from an lxml element. root: the document; index: HtmlIndex(root), to reuse across a page."""
    if index is None:
        index = HtmlIndex(root if root is not None else node.getroottree().getroot())
    by_id = index.by_id

    labelledby = ' '.join(_text(by_id[i]) if i in by_id else ''
                          for i in (node.get('aria-labelledby') or '').split())
    image = _first_image(node)
    svg_title = next((t for svg in node.iterdescendants('svg') for t in svg.iterdescendants('title')), None)

    return Element(
        tag=node.tag.lower(),
        attrs=_attrs(node),
        text=_text(node),
        labelledby_text=labelledby,
        label_text=' '.join(_text(label) for label in _labels(node, index)),
        image_alt=(image.get('alt') or image.get('aria-label') or '') if image is not None else '',
        svg_title=_text(svg_title) if svg_title is not None else '',
        content_editable=_content_editable(node),
    )


def matches_interactive_selector(node):
    """INTERACTIVE_SELECTOR (pageReader.js): the elements Dynamic detection looks at in the first place"""
    tag = node.tag.lower()
    if tag in ('a', 'area') and node.get('href') is not None:
        return True
    if tag in ('button', 'select', 'textarea', 'summary'):
        return True
    if tag == 'input' and (node.get('type') or '').lower() != 'hidden':
        return True
    editable = node.get('contenteditable')
    if editable is not None and editable.lower() != 'false':
        return True
    return any(token in INTERACTIVE_ROLES for token in (node.get('role') or '').split())
