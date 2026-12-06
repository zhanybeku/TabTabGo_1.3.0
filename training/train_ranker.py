#!/usr/bin/env python3
"""
train_ranker.py - Trains the ranking model and scores it next to the baselines.

Three commands:

  pretrain   Learn on Mind2Web (train.jsonl), check on its held-out websites (val.jsonl) after every
             epoch, and keep the best model. With --gmail it also reports how that model does on the
             Gmail examples it has never seen (zero-shot), for information only: the best model is
             picked on Mind2Web's val alone, so Gmail stays a clean test.

      python3 training/train_ranker.py pretrain --out runs/m2w

  crossval   Score on the Gmail examples one session at a time: each session is tested by a model that
             never saw it (leave-one-session-out, like analysis/click_tables.py). In every round the
             lookup table learns from the other sessions, and the model is fine-tuned on them too
             (--epochs 0: no fine-tuning, just the model as it is). Page order needs no learning.

      python3 training/train_ranker.py crossval --model runs/m2w/best --out runs/gmail-from-m2w
      python3 training/train_ranker.py crossval --out runs/gmail-from-scratch      # no Mind2Web: the ablation

             --extra-train adds examples to every round's training without testing on them, and --only
             runs only some rounds: trained on P1 + simulated participants, tested on P2:

      python3 training/train_ranker.py crossval --by group --only P2 --extra-train data/simulated/rate-0.1.jsonl \\
          --epochs 10 --lr 5e-5 --out runs/sim-rate-0.1

  final      Train one model on every Gmail example (plus --extra-train) and save it for the extension, in
             model/. Nothing is held out, so it has no test score of its own: the crossval runs with the same
             settings are the estimate of how it does. Use new participants to evaluate it.

      python3 training/train_ranker.py final --model runs/m2w/best --extra-train data/simulated/rate-0.05.jsonl \\
          --out runs/final

Each run writes results.json (pretrain also the model in best/, final in model/). Nothing reads goals unless --use-goal.
"""

import argparse
import json
import math
import os
import random
import sys
import time
from collections import defaultdict

import torch
import torch.nn.functional as F
from transformers import get_linear_schedule_with_warmup

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from baselines import LookupTable, page_order  # noqa: E402
from example_format import (TRAIN_CANDIDATES, encode_candidate, encode_query, read_jsonl,  # noqa: E402
                            sample_candidates)
from ranker import DEFAULT_MODEL, MAX_LENGTH, Ranker, evaluate, metrics, position_of_answer  # noqa: E402

DATA = os.path.join(HERE, '..', 'data')


# ---------------------------------------------------------------- training

def train(ranker, examples, epochs, lr, k=TRAIN_CANDIDATES, batch_examples=8, use_goal=False, seed=0,
          after_epoch=None, log_every=50):
    """Listwise training: for each example, the scores of its (sampled) actions go through a softmax and the
    loss is how little probability the right action gets. after_epoch(epoch) runs after every epoch."""
    rng = random.Random(seed)
    torch.manual_seed(seed)
    steps = epochs * math.ceil(len(examples) / batch_examples)
    optimizer = torch.optim.AdamW(ranker.model.parameters(), lr=lr, weight_decay=0.01)
    schedule = get_linear_schedule_with_warmup(optimizer, int(0.1 * steps), max(steps, 1))
    step = 0
    for epoch in range(1, epochs + 1):
        ranker.model.train()
        order = list(range(len(examples)))
        rng.shuffle(order)
        started, running = time.time(), 0.0
        for b in range(0, len(order), batch_examples):
            batch = [sample_candidates(examples[i], k, rng) for i in order[b:b + batch_examples]]
            queries, texts, sizes = [], [], []
            for ex in batch:
                query = encode_query(ex, use_goal)
                queries += [query] * len(ex.candidates)
                texts += [encode_candidate(a) for a in ex.candidates]
                sizes.append(len(ex.candidates))
            logits = ranker.logits(queries, texts).float()
            loss = sum(F.cross_entropy(scores.unsqueeze(0), torch.tensor([ex.label], device=scores.device))
                       for scores, ex in zip(torch.split(logits, sizes), batch)) / len(batch)
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(ranker.model.parameters(), 1.0)
            optimizer.step()
            schedule.step()
            step += 1
            running += loss.item()
            if log_every and step % log_every == 0:
                done = min(b + batch_examples, len(order))
                print(f'  epoch {epoch}: {done}/{len(order)} examples, loss {running / log_every:.3f}, '
                      f'{done / (time.time() - started):.1f} examples/s', file=sys.stderr)
                running = 0.0
        if after_epoch:
            after_epoch(epoch)


def model_metrics(ranker, examples, use_goal):
    return evaluate(lambda ex: ranker.rank(ex, use_goal), examples)


def fmt(m):
    if not m['n']:
        return 'no examples'
    return f"top-1 {m['top1']:6.1%}   top-3 {m['top3']:6.1%}   MRR {m['mrr']:.3f}   (n={m['n']})"


# ---------------------------------------------------------------- pretrain

def pretrain(args):
    train_examples = read_jsonl(args.train)
    val_examples = read_jsonl(args.val) if args.val and os.path.exists(args.val) else []
    gmail = read_jsonl(args.gmail) if args.gmail and os.path.exists(args.gmail) else []
    if args.limit:
        train_examples, val_examples = train_examples[:args.limit], val_examples[:max(1, args.limit // 5)]
    ranker = Ranker(args.model, args.device, args.max_length)
    print(f'{len(train_examples)} training examples, {len(val_examples)} val, {len(gmail)} Gmail; '
          f'model {args.model} on {ranker.device}')

    results = {'model': args.model, 'args': vars(args), 'epochs': []}
    best = {'mrr': -1.0}

    def check(epoch):
        row = {'epoch': epoch}
        if val_examples:
            row['val'] = model_metrics(ranker, val_examples, args.use_goal)
            print(f'epoch {epoch}  Mind2Web val:     {fmt(row["val"])}')
        if gmail:
            row['gmail_zero_shot'] = model_metrics(ranker, gmail, args.use_goal)
            print(f'epoch {epoch}  Gmail zero-shot:  {fmt(row["gmail_zero_shot"])}')
        results['epochs'].append(row)
        score = row['val']['mrr'] if val_examples else epoch
        if score > best['mrr']:
            best.update(mrr=score, epoch=epoch)
            ranker.save(os.path.join(args.out, 'best'))
        with open(os.path.join(args.out, 'results.json'), 'w') as f:
            json.dump({**results, 'best_epoch': best.get('epoch')}, f, indent=2)

    os.makedirs(args.out, exist_ok=True)
    check(0)  # before any training: what the starting model already does
    train(ranker, train_examples, args.epochs, args.lr, args.k, args.batch, args.use_goal, args.seed, check)
    print(f"best: epoch {best.get('epoch')} (Mind2Web val MRR {best['mrr']:.3f}) -> {os.path.join(args.out, 'best')}")


# ---------------------------------------------------------------- crossval

def folds(examples, by):
    groups = defaultdict(list)
    for ex in examples:
        groups[ex.meta.get('session') if by == 'session' else ex.group].append(ex)
    return dict(sorted(groups.items()))


def held_out(name, only):
    """Whether fold `name` ('P2', 'P1_S3 (P1_S3_….json)') is one of `only` (None: every fold)"""
    return only is None or any(name == o or name.startswith(o + ' ') for o in only)


def crossval(args):
    examples = read_jsonl(args.data)
    parts = folds(examples, args.by)
    extra = [ex for path in args.extra_train or [] for ex in read_jsonl(path)]
    rounds = [name for name in parts if held_out(name, args.only)]
    if not rounds:
        sys.exit(f"--only {' '.join(args.only)} matches no {args.by}. Known: {', '.join(parts)}")
    print(f'{len(examples)} examples, {len(parts)} {args.by}s, holding out {len(rounds)}; '
          f'{len(extra)} extra training examples; model {args.model}, {args.epochs} fine-tuning epoch(s) per round')
    positions = defaultdict(list)
    per_fold = {}
    for name in rounds:
        test = parts[name]
        # extra examples (e.g. simulated) are only ever trained on, in every round, never tested on
        rest = [ex for other, part in parts.items() if other != name for ex in part] + extra
        table = LookupTable(rest)
        ranker = Ranker(args.model, args.device, args.max_length)
        if args.epochs:
            train(ranker, rest, args.epochs, args.lr, args.k, args.batch, args.use_goal, args.seed, log_every=0)
        fold = {}
        for method, rank_fn in (('page order', page_order), ('lookup table', table),
                                ('model', lambda ex: ranker.rank(ex, args.use_goal))):
            found = [position_of_answer(rank_fn(ex), ex) for ex in test]
            positions[method] += found
            fold[method] = metrics(found)
        per_fold[name] = fold
        print(f'  {name}: ' + '   '.join(f"{m} {fold[m]['top1']:.0%}" for m in fold) + f'  (n={len(test)})')
        del ranker
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()

    overall = {method: metrics(found) for method, found in positions.items()}
    print(f'\nAll {len(rounds)} round(s) together (top-1 / top-3 / MRR):')
    for method, m in overall.items():
        print(f'  {method:13s} {fmt(m)}')
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, 'results.json'), 'w') as f:
        json.dump({'args': vars(args), 'overall': overall, 'per_fold': per_fold}, f, indent=2)
    print(f"written to {os.path.join(args.out, 'results.json')}")


# ---------------------------------------------------------------- final

def final(args):
    examples = read_jsonl(args.data)
    extra = [ex for path in args.extra_train or [] for ex in read_jsonl(path)]
    ranker = Ranker(args.model, args.device, args.max_length)
    print(f'{len(examples)} Gmail examples + {len(extra)} extra; model {args.model} on {ranker.device}, '
          f'{args.epochs} epoch(s) at lr {args.lr:g}')
    started = time.time()
    train(ranker, examples + extra, args.epochs, args.lr, args.k, args.batch, args.use_goal, args.seed)
    model_dir = os.path.join(args.out, 'model')
    ranker.save(model_dir)
    # Scored on its own training examples: a check that training worked, not a result to report
    seen = model_metrics(ranker, examples, args.use_goal)
    print(f'on its training examples (sanity check only): {fmt(seen)}')
    with open(os.path.join(args.out, 'results.json'), 'w') as f:
        json.dump({'args': vars(args), 'gmail_examples': len(examples), 'extra_examples': len(extra),
                   'train_minutes': round((time.time() - started) / 60, 1),
                   'training_set_check': seen}, f, indent=2)
    print(f'model saved to {model_dir}')


# ---------------------------------------------------------------- command line

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)

    def common(p, epochs, lr):
        p.add_argument('--model', default=DEFAULT_MODEL, help=f'starting model: a Hugging Face id or a folder (default {DEFAULT_MODEL})')
        p.add_argument('--out', required=True, help='folder for results.json (and the model)')
        p.add_argument('--epochs', type=int, default=epochs, help=f'passes over the training examples (default {epochs})')
        p.add_argument('--lr', type=float, default=lr, help=f'learning rate (default {lr})')
        p.add_argument('--k', type=int, default=TRAIN_CANDIDATES, help=f'actions per training example (default {TRAIN_CANDIDATES})')
        p.add_argument('--batch', type=int, default=8, help='examples per training step (default 8)')
        p.add_argument('--max-length', type=int, default=MAX_LENGTH, help=f'tokens per pair (default {MAX_LENGTH})')
        p.add_argument('--device', help='mps, cuda or cpu (default: the fastest available)')
        p.add_argument('--use-goal', action='store_true', help='let the model read the task goal (ablation only)')
        p.add_argument('--seed', type=int, default=0)

    p = commands.add_parser('pretrain', help='learn on Mind2Web')
    common(p, epochs=2, lr=3e-5)
    p.add_argument('--train', default=os.path.join(DATA, 'mind2web', 'train.jsonl'))
    p.add_argument('--val', default=os.path.join(DATA, 'mind2web', 'val.jsonl'))
    p.add_argument('--gmail', default=os.path.join(DATA, 'tabtabgo', 'all.jsonl'),
                   help='Gmail examples to report zero-shot results on (never used for training or choosing)')
    p.add_argument('--limit', type=int, help='use only the first N training examples (quick test)')

    p = commands.add_parser('crossval', help='score on Gmail, one session at a time')
    common(p, epochs=3, lr=2e-5)
    p.add_argument('--data', default=os.path.join(DATA, 'tabtabgo', 'all.jsonl'))
    p.add_argument('--by', choices=['session', 'group'], default='session',
                   help='hold out one session (default) or one participant at a time')
    p.add_argument('--only', nargs='+', metavar='NAME',
                   help='hold out only these sessions or participants, e.g. --by group --only P2 (default: each in turn)')
    p.add_argument('--extra-train', nargs='+', metavar='JSONL',
                   help='more examples to train on in every round, never tested on (e.g. simulate_gmail.py output)')

    p = commands.add_parser('final', help='train on all Gmail examples and save the model for the extension')
    common(p, epochs=10, lr=5e-5)
    p.add_argument('--data', default=os.path.join(DATA, 'tabtabgo', 'all.jsonl'))
    p.add_argument('--extra-train', nargs='+', metavar='JSONL',
                   help='more examples to train on (e.g. simulate_gmail.py output)')

    args = parser.parse_args()
    {'pretrain': pretrain, 'crossval': crossval, 'final': final}[args.command](args)


if __name__ == '__main__':
    main()
