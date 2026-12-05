#!/usr/bin/env python3
"""
ranker.py - The model: a cross-encoder that reads (situation, one action) and gives it a score.
Ranking a page = scoring each of its actions and sorting, best first.

The situation and action texts come from example_format.encode_query/encode_candidate, the same
text for Mind2Web and Gmail. Goals stay out unless use_goal=True (the ablation).

Also here: the metrics (top-1, top-3, MRR), computed the same way for the model and the baselines.
"""

import os
import sys

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from example_format import encode_candidate, encode_query  # noqa: E402

DEFAULT_MODEL = 'cross-encoder/ms-marco-MiniLM-L6-v2'   # 22.7M parameters, trained to rank passages for a query
MAX_LENGTH = 128                                        # tokens per (situation, action) pair


def pick_device(name=None):
    """'mps' on Apple silicon, 'cuda' on an NVIDIA GPU, else 'cpu' (or the one asked for)"""
    if name:
        return torch.device(name)
    if torch.backends.mps.is_available():
        return torch.device('mps')
    if torch.cuda.is_available():
        return torch.device('cuda')
    return torch.device('cpu')


class Ranker:
    def __init__(self, model=DEFAULT_MODEL, device=None, max_length=MAX_LENGTH):
        self.device = pick_device(device)
        self.tokenizer = AutoTokenizer.from_pretrained(model)
        self.model = AutoModelForSequenceClassification.from_pretrained(model, num_labels=1).to(self.device)
        self.max_length = max_length

    def logits(self, queries, candidates):
        """One score per (query, candidate) pair, with gradients (for training)"""
        batch = self.tokenizer(queries, candidates, padding=True, truncation='longest_first',
                               max_length=self.max_length, return_tensors='pt').to(self.device)
        return self.model(**batch).logits.squeeze(-1)

    @torch.no_grad()
    def scores(self, ex, use_goal=False, batch_size=256):
        """A score for each of the example's candidates (all of them, nothing sampled)"""
        self.model.eval()
        query = encode_query(ex, use_goal)
        texts = [encode_candidate(a) for a in ex.candidates]
        out = []
        for i in range(0, len(texts), batch_size):
            chunk = texts[i:i + batch_size]
            out.append(self.logits([query] * len(chunk), chunk).float().cpu())
        return torch.cat(out)

    def rank(self, ex, use_goal=False):
        """Candidate indices, best first (equal scores: page order)"""
        scores = self.scores(ex, use_goal).tolist()
        return sorted(range(len(scores)), key=lambda i: (-scores[i], i))

    def save(self, path):
        os.makedirs(path, exist_ok=True)
        self.model.save_pretrained(path)
        self.tokenizer.save_pretrained(path)


# ---------------------------------------------------------------- metrics

def position_of_answer(order, ex):
    """1-based position of the right action in a ranking (list of candidate indices)"""
    return order.index(ex.label) + 1


def metrics(positions):
    """top-1, top-3 (share of examples with the answer that high) and MRR (mean of 1/position)"""
    n = len(positions)
    if not n:
        return {'n': 0, 'top1': None, 'top3': None, 'mrr': None}
    return {'n': n,
            'top1': sum(p == 1 for p in positions) / n,
            'top3': sum(p <= 3 for p in positions) / n,
            'mrr': sum(1 / p for p in positions) / n}


def evaluate(rank_fn, examples):
    """metrics of a ranking function (example -> candidate indices) over examples"""
    return metrics([position_of_answer(rank_fn(ex), ex) for ex in examples])
