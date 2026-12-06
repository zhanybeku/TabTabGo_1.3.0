"""
test_serve_ranker.py - Tests for serve_ranker.py with the tiny model from test_train_ranker.py:
the server must score a request exactly as the training code scores the same example.

    python3 -m pytest training/ -q
"""

import json
import threading
import urllib.error
import urllib.request

import pytest

pytest.importorskip('torch')
pytest.importorskip('transformers')

from example_format import Example  # noqa: E402
from ranker import Ranker  # noqa: E402
from serve_ranker import example_for, make_server  # noqa: E402
from test_train_ranker import tiny_model  # noqa: E402,F401  (the fixture)

PAGE = {'site': 'gmail', 'folder': 'inbox', 'emailOpen': False, 'composeOpen': False, 'dialogOpen': False}
HISTORY = [{'action': 'Compose', 'page': 'inbox · list'}, {'action': 'open-email', 'page': 'inbox · list'}]
OPTIONS = ['Search', 'Compose', 'Inbox', 'open-email']


@pytest.fixture(scope='module')
def server(tiny_model):  # noqa: F811
    ranker = Ranker(tiny_model, device='cpu')
    srv = make_server(ranker, 'tiny', port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield ranker, f'http://127.0.0.1:{srv.server_address[1]}'
    srv.shutdown()


def post(url, body):
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_scores_match_training_code(server):
    ranker, url = server
    status, body = post(url + '/rank', {'page': {**PAGE, 'url': 'dropped'}, 'history': HISTORY, 'options': OPTIONS})
    assert status == 200 and body['model'] == 'tiny'
    expected = ranker.scores(Example(id='x', source='tabtabgo', group='P1', page=PAGE, history=HISTORY,
                                     candidates=OPTIONS, label=0)).tolist()
    assert body['scores'] == pytest.approx(expected)


def test_health(server):
    _, url = server
    with urllib.request.urlopen(url + '/health') as response:
        assert json.loads(response.read()) == {'model': 'tiny'}


def test_bad_requests(server):
    _, url = server
    assert post(url + '/rank', {'page': PAGE, 'options': []})[0] == 400
    assert post(url + '/rank', {'page': PAGE, 'history': [{'action': 'x'}], 'options': OPTIONS})[0] == 400


def test_example_for_keeps_training_fields_only():
    ex = example_for({'page': {**PAGE, 'url': 'x'}, 'history': HISTORY * 4, 'options': OPTIONS})
    assert ex.page == PAGE                       # only the fields training examples have
    assert len(ex.history) == 5 and ex.history[-1] == HISTORY[-1]   # the last 5
    assert example_for({'page': None, 'options': OPTIONS}).history == []
