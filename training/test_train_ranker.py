"""
test_train_ranker.py - Tests for ranker.py, baselines.py and train_ranker.py, with a tiny model built
on the spot (no download): it checks the code works and learns, not how good the real model is.

    python3 -m pytest training/ -q

Skipped if PyTorch or transformers isn't installed.
"""

import json
import os
import random
import subprocess
import sys

import pytest

torch = pytest.importorskip('torch')
transformers = pytest.importorskip('transformers')

from baselines import LookupTable, page_order  # noqa: E402
from example_format import Example, write_jsonl  # noqa: E402
from ranker import Ranker, evaluate, metrics  # noqa: E402
from train_ranker import train  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORDS = ['Search', 'Apply', 'Close', 'Help', 'Sign', 'in', 'Cart', 'Menu', 'Next', 'Back', 'Compose', 'Inbox',
         'Website', 'shop', 'Gmail', 'web', 'app', 'Folder', 'inbox', 'The', 'email', 'list', 'is', 'shown',
         'Previous', 'actions', 'oldest', 'first', 'Open', 'an', 'from', 'the', '[', ']', '.', ';', ':', ',', '·']


@pytest.fixture(scope='module')
def tiny_model(tmp_path_factory):
    """A 2-layer BERT with a 45-word vocabulary, untrained, saved like a Hugging Face model"""
    from tokenizers import Tokenizer, models, normalizers, pre_tokenizers, processors
    path = tmp_path_factory.mktemp('tiny')
    words = ['[PAD]', '[UNK]', '[CLS]', '[SEP]', '[MASK]'] + sorted({w.lower() for w in WORDS})
    vocab = {w: i for i, w in enumerate(words)}
    core = Tokenizer(models.WordPiece(vocab=vocab, unk_token='[UNK]'))
    core.normalizer = normalizers.BertNormalizer(lowercase=True)
    core.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    core.post_processor = processors.TemplateProcessing(
        single='[CLS] $A [SEP]', pair='[CLS] $A [SEP] $B:1 [SEP]:1',
        special_tokens=[('[CLS]', vocab['[CLS]']), ('[SEP]', vocab['[SEP]'])])
    tokenizer = transformers.PreTrainedTokenizerFast(
        tokenizer_object=core, unk_token='[UNK]', pad_token='[PAD]', cls_token='[CLS]', sep_token='[SEP]',
        mask_token='[MASK]', model_input_names=['input_ids', 'token_type_ids', 'attention_mask'])
    assert '[UNK]' not in tokenizer.tokenize('Search website')
    config = transformers.BertConfig(vocab_size=len(vocab), hidden_size=32, num_hidden_layers=2,
                                     num_attention_heads=2, intermediate_size=64, max_position_embeddings=256,
                                     num_labels=1)
    torch.manual_seed(0)
    transformers.BertForSequenceClassification(config).save_pretrained(path)
    tokenizer.save_pretrained(path)
    return str(path)


def shop_examples(n, seed=0, group='shop'):
    """The right action is always 'Search', among shuffled others"""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        candidates = ['Search', 'Apply', 'Close', 'Help', 'Cart', 'Menu', 'Next', 'Back']
        rng.shuffle(candidates)
        out.append(Example(id=f'mind2web:{group}:{i}', source='mind2web', group=group, page={'site': 'shop'},
                           history=[], candidates=candidates, label=candidates.index('Search'),
                           meta={'session': f'S{i % 3}'}))
    return out


def test_metrics():
    assert metrics([1, 2, 4]) == {'n': 3, 'top1': 1 / 3, 'top3': 2 / 3, 'mrr': (1 + 0.5 + 0.25) / 3}
    assert metrics([])['top1'] is None


def test_baselines():
    examples = shop_examples(10)
    assert evaluate(page_order, examples)['n'] == 10
    assert evaluate(LookupTable(examples), examples)['top1'] == 1.0     # always 'Search'
    unseen = Example(id='x', source='mind2web', group='g', page={'site': 'other'}, history=[],
                     candidates=['Help', 'Search', 'New thing'], label=1)
    assert LookupTable(examples)(unseen) == [1, 0, 2]                     # known actions first, then page order


def test_lookup_table_prefers_the_most_specific_match():
    def ex(state_site, last, target, cands=('Compose', 'Inbox', 'Search')):
        return Example(id=f'{state_site}{last}{target}', source='tabtabgo', group='P1', page={'site': state_site},
                       history=[{'action': last, 'page': state_site}] if last else [], candidates=list(cands),
                       label=list(cands).index(target))
    train_set = [ex('a', 'Inbox', 'Compose'), ex('a', None, 'Search'), ex('a', None, 'Search'), ex('b', None, 'Inbox')]
    table = LookupTable(train_set)
    assert table(ex('a', 'Inbox', 'Search'))[0] == 0      # same page + same last action: Compose
    assert table(ex('a', 'Help', 'Search'))[0] == 2       # same page only: Search (2x) before Compose (1x)


def test_model_learns(tiny_model):
    ranker = Ranker(tiny_model, device='cpu')
    examples = shop_examples(60)
    before = evaluate(lambda ex: ranker.rank(ex), examples)
    train(ranker, examples, epochs=4, lr=2e-3, k=5, batch_examples=8, log_every=0)
    after = evaluate(lambda ex: ranker.rank(ex), examples)
    assert after['top1'] > 0.9 > before['top1']
    assert len(ranker.scores(examples[0])) == len(examples[0].candidates)   # ranks every action, not 5


def test_commands(tiny_model, tmp_path):
    train_path, val_path, gmail_path = tmp_path / 'train.jsonl', tmp_path / 'val.jsonl', tmp_path / 'gmail.jsonl'
    write_jsonl(str(train_path), shop_examples(40))
    write_jsonl(str(val_path), shop_examples(10, seed=1, group='other'))
    write_jsonl(str(gmail_path), [Example(**{**ex.__dict__, 'id': f'tabtabgo:{i}', 'source': 'tabtabgo',
                                             'group': f'P{i % 2}'}) for i, ex in enumerate(shop_examples(12, seed=2))])
    script = os.path.join(HERE, 'train_ranker.py')

    out = tmp_path / 'pre'
    result = subprocess.run([sys.executable, script, 'pretrain', '--model', tiny_model, '--out', str(out),
                             '--train', str(train_path), '--val', str(val_path), '--gmail', str(gmail_path),
                             '--epochs', '2', '--lr', '2e-3', '--k', '5', '--device', 'cpu'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    results = json.loads((out / 'results.json').read_text())
    assert [row['epoch'] for row in results['epochs']] == [0, 1, 2]
    assert {'val', 'gmail_zero_shot'} <= set(results['epochs'][1])
    assert (out / 'best' / 'config.json').exists()

    cv = tmp_path / 'cv'
    result = subprocess.run([sys.executable, script, 'crossval', '--model', str(out / 'best'), '--out', str(cv),
                             '--data', str(gmail_path), '--epochs', '1', '--lr', '2e-3', '--k', '5', '--device', 'cpu'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    cv_results = json.loads((cv / 'results.json').read_text())
    assert set(cv_results['overall']) == {'page order', 'lookup table', 'model'}
    assert sum(fold['model']['n'] for fold in cv_results['per_fold'].values()) == 12
    assert len(cv_results['per_fold']) == 3                     # sessions S0, S1, S2

    # one participant held out, with extra (e.g. simulated) examples trained on but never tested on
    extra_path = tmp_path / 'extra.jsonl'
    write_jsonl(str(extra_path), [Example(**{**ex.__dict__, 'id': f'simulated:{i}', 'source': 'simulated',
                                             'group': 'SIM01'}) for i, ex in enumerate(shop_examples(8, seed=3))])
    cv = tmp_path / 'cv-extra'
    result = subprocess.run([sys.executable, script, 'crossval', '--model', str(out / 'best'), '--out', str(cv),
                             '--data', str(gmail_path), '--by', 'group', '--only', 'P1',
                             '--extra-train', str(extra_path), '--epochs', '1', '--lr', '2e-3', '--k', '5',
                             '--device', 'cpu'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert '8 extra training examples' in result.stdout
    cv_results = json.loads((cv / 'results.json').read_text())
    assert list(cv_results['per_fold']) == ['P1']
    assert cv_results['overall']['model']['n'] == 6             # P1's examples only, none of the extra ones

    result = subprocess.run([sys.executable, script, 'crossval', '--model', str(out / 'best'), '--out', str(cv),
                             '--data', str(gmail_path), '--by', 'group', '--only', 'P9', '--device', 'cpu'],
                            capture_output=True, text=True)
    assert result.returncode != 0 and 'matches no group' in result.stderr

    # final: every Gmail example plus the extra ones, saved as a model the Ranker can load
    fin = tmp_path / 'final'
    result = subprocess.run([sys.executable, script, 'final', '--model', str(out / 'best'), '--out', str(fin),
                             '--data', str(gmail_path), '--extra-train', str(extra_path), '--epochs', '1',
                             '--lr', '2e-3', '--k', '5', '--device', 'cpu'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    fin_results = json.loads((fin / 'results.json').read_text())
    assert (fin_results['gmail_examples'], fin_results['extra_examples']) == (12, 8)
    assert len(Ranker(str(fin / 'model'), device='cpu').scores(shop_examples(1)[0])) == 8


def test_held_out_names():
    from train_ranker import held_out
    assert held_out('P2', None)
    assert held_out('P1_S3 (P1_S3_tabtabgo.json)', ['P1_S3']) and held_out('P2', ['P2'])
    assert not held_out('P1_S30 (x.json)', ['P1_S3']) and not held_out('P2', ['P1'])
