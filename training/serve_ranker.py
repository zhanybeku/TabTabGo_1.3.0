#!/usr/bin/env python3
"""
serve_ranker.py - Serves a trained ranking model to the extension's "TabTabGo + local model" mode.

The extension sends what it knows about the moment (the page, the session's last actions and the page's
actions); this server turns that into exactly the text the model was trained and evaluated on
(example_format.encode_query / encode_candidate, the same functions train_ranker.py uses), scores every
action and sends the scores back. The extension orders the regions and elements by them, as it does
with Jev's answer. Nothing leaves the computer: the server only listens on 127.0.0.1.

    python3 training/serve_ranker.py --model runs/final/model

  GET  /health   {"model": ...}: the extension's popup checks this before starting a session
  POST /rank     {"page": {...}, "history": [{"action", "page"}], "options": [action ids]}
                 -> {"model", "scores": [one per option, higher = more likely], "latencyMs"}

Keep it running for the whole session. If it is not running, the mode falls back to page order (like Jev
when its API fails).
"""

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from example_format import MAX_HISTORY, Example  # noqa: E402
from export_tabtabgo import PAGE_KEYS  # noqa: E402
from ranker import MAX_LENGTH, Ranker  # noqa: E402

DEFAULT_PORT = 8765         # LOCAL_RANKER_URL in src/localRankerClient.js
MAX_BODY_BYTES = 1_000_000


def example_for(request):
    """The request as a training-format Example, so the model reads the same text it was trained on.
    The page keeps only the fields training examples have (export_tabtabgo.py), the history its last
    MAX_HISTORY entries. label is a placeholder: nothing reads it when scoring."""
    page, history, options = request.get('page'), request.get('history') or [], request.get('options')
    if not isinstance(options, list) or not options or not all(isinstance(o, str) and o for o in options):
        raise ValueError('options must be a non-empty list of action ids')
    if page is not None and not isinstance(page, dict):
        raise ValueError('page must be an object or null')
    if not isinstance(history, list) or not all(
            isinstance(h, dict) and isinstance(h.get('action'), str) and isinstance(h.get('page'), str)
            for h in history):
        raise ValueError('history must be a list of {action, page}')
    return Example(
        id='request', source='tabtabgo', group='live',
        page={k: page[k] for k in PAGE_KEYS if k in page} if page else None,
        history=[{'action': h['action'], 'page': h['page']} for h in history[-MAX_HISTORY:]],
        candidates=options, label=0)


def make_handler(ranker, model_name):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == '/health':
                self.reply(200, {'model': model_name})
            else:
                self.reply(404, {'error': 'not found'})

        def do_POST(self):
            if self.path != '/rank':
                return self.reply(404, {'error': 'not found'})
            length = int(self.headers.get('Content-Length') or 0)
            if not 0 < length <= MAX_BODY_BYTES:
                return self.reply(400, {'error': 'missing or too large body'})
            try:
                ex = example_for(json.loads(self.rfile.read(length)))
            except (ValueError, TypeError) as error:   # JSONDecodeError is a ValueError
                return self.reply(400, {'error': str(error)})
            started = time.perf_counter()
            scores = ranker.scores(ex).tolist()
            latency = round((time.perf_counter() - started) * 1000)
            self.reply(200, {'model': model_name, 'scores': scores, 'latencyMs': latency})

        def log_message(self, fmt, *args):   # one short line per request instead of the default log
            if self.command == 'POST':
                print(f'{self.command} {self.path} {args[1] if len(args) > 1 else ""}', file=sys.stderr)

    return Handler


def make_server(ranker, model_name, port=DEFAULT_PORT):
    """Requests are handled one at a time (the model isn't shared between threads)"""
    return HTTPServer(('127.0.0.1', port), make_handler(ranker, model_name))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', default=os.path.join(HERE, '..', 'runs', 'final', 'model'),
                        help='folder of a model saved by train_ranker.py final (default runs/final/model)')
    parser.add_argument('--name', help='name logged with every prediction (default: the model folder)')
    parser.add_argument('--port', type=int, default=DEFAULT_PORT)
    parser.add_argument('--device', help='mps, cuda or cpu (default: the fastest available)')
    parser.add_argument('--max-length', type=int, default=MAX_LENGTH)
    args = parser.parse_args()

    if not os.path.isdir(args.model):
        sys.exit(f'No model at {args.model}: train one first (train_ranker.py final)')
    name = args.name or os.path.relpath(os.path.abspath(args.model), os.path.join(HERE, '..'))
    ranker = Ranker(args.model, args.device, args.max_length)
    # One request before serving, so the first real one isn't slowed down by loading on the device
    ranker.scores(Example(id='warmup', source='tabtabgo', group='live', page={'site': 'gmail'}, history=[],
                          candidates=['Compose', 'Inbox'], label=0))
    server = make_server(ranker, name, args.port)
    print(f'Serving {name} on {ranker.device} at http://127.0.0.1:{args.port} (Ctrl+C to stop)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
