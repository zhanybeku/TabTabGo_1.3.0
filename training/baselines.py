#!/usr/bin/env python3
"""
baselines.py - What the model has to beat, ranked the same way and scored with the same metrics.

  page order    the actions in the order they appear on the page: what TabTabGo does with no prediction
  lookup table  what people clicked most often in the same page state after the same last action,
                falling back to the same page state, then to everything (learned from training examples only)
"""

import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
from click_tables import state_key  # noqa: E402


def page_order(ex):
    return list(range(len(ex.candidates)))


class LookupTable:
    def __init__(self, train_examples):
        self.by_state_and_last = defaultdict(Counter)
        self.by_state = defaultdict(Counter)
        self.overall = Counter()
        for ex in train_examples:
            self.by_state_and_last[self.key(ex)][ex.target] += 1
            self.by_state[state_key(ex.page)][ex.target] += 1
            self.overall[ex.target] += 1

    @staticmethod
    def key(ex):
        return state_key(ex.page), ex.history[-1]['action'] if ex.history else None

    def __call__(self, ex):
        """Candidate indices: most frequent first, from the most specific table that knows them; then page order"""
        score = {}
        for level, counts in enumerate((self.by_state_and_last.get(self.key(ex)), self.by_state.get(state_key(ex.page)),
                                        self.overall)):
            for action, n in (counts or {}).items():
                score.setdefault(action, (level, -n))
        return sorted(range(len(ex.candidates)),
                      key=lambda i: (score.get(ex.candidates[i], (9, 0)), i))
