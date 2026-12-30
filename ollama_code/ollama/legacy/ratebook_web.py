#!/usr/bin/env python3
"""Local browser UI for ask_ratebook.py. Run: python3 -m legacy.ratebook_web"""
import argparse
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from core.migration_assessment import assess
from backend.services import book_inventory, explorer_data, comparison_data
from core.ratebook_excel import workbook_routine_search, workbook_routine_answer

from core.ask_ratebook import (RatebookError, ask_ratebook, build_context, get_store, DEFAULT_MODEL,
                          routine_search, routine_search_answer, rating_source_search, rating_source_answer, compare_books, fmt)

WEB_DIR = Path(__file__).resolve().parent / 'ratebook_web'
MAX_BODY = 64000
STATIC_FILES = {'/': 'index.html', '/index.html': 'index.html',
                '/app.css': 'app.css', '/app.js': 'app.js',
                '/assets/company-logo.png': 'assets/company-logo.png'}


def answer_question(payload):
    if not isinstance(payload, dict):
        raise ValueError('Request must be a JSON object.')
    question = payload.get('question')
    if not isinstance(question, str) or not question.strip():
        raise ValueError('Enter a question about your ratebooks.')
    question = question.strip()
    if len(question) > 4000:
        raise ValueError('Please keep your question under 4,000 characters.')
    history = payload.get('history', [])
    if not isinstance(history, list):
        raise ValueError('Conversation history must be a list.')
    clean_history = []
    for message in history[-6:]:
        if (not isinstance(message, dict) or message.get('role') not in {'user', 'assistant'}
                or not isinstance(message.get('content'), str)):
            raise ValueError('History must contain user/assistant text messages only.')
        clean_history.append({'role': message['role'], 'content': message['content'][:6000]})
    store = get_store()
    workbook_routines = workbook_routine_search(store.directory, question)
    source = rating_source_search(store, question)
    routines = routine_search(store, question)
    context = build_context(store, question)
    answer = (workbook_routine_answer(workbook_routines) if workbook_routines else rating_source_answer(source) if source else
              routine_search_answer(routines) if routines else ask_ratebook(question, history=clean_history))
    if not answer.strip():
        raise RatebookError('The model returned an empty answer. Try a more specific question.')
    return {'answer': answer, 'context': answer if workbook_routines else context, 'routines': [] if source or workbook_routines else routines,
            'rating_sources': [] if workbook_routines else source, 'workbook_routines': workbook_routines,
            'sources': ([{'edition': r['edition'], 'status': 'Excel export', 'file': r['file']}
                         for r in workbook_routines] if workbook_routines else
                        [{'edition': book.edition, 'status': book.status, 'file': book.source_file}
                         for book in store.books]),
            'degraded': answer.startswith('[LLM unavailable:')}


class RatebookHandler(BaseHTTPRequestHandler):
    ask_path = '/api/ask'
    answer_payload = staticmethod(answer_question)
    def trusted_request(self):
        # Bound to loopback, with host/origin checks to keep this a local tool.
        port = self.server.server_port
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        if self.headers.get('Host', '') not in hosts:
            self.send_json(403, {'error': 'Use the local URL printed by ratebook_web.py.'})
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in {f'http://{host}' for host in hosts}:
            self.send_json(403, {'error': 'Cross-origin requests are not allowed.'})
            return False
        return True

    def send_bytes(self, status, data, content_type):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, status, payload):
        self.send_bytes(status, json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                        'application/json; charset=utf-8')

    def do_GET(self):
        if not self.trusted_request():
            return
        path = urlsplit(self.path).path
        if path in {'/api/books', '/api/explorer', '/api/compare'}:
            try:
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                allowed = {'/api/books': set(), '/api/explorer': {'edition'}, '/api/compare': {'a', 'b'}}[path]
                if set(params) - allowed or any(len(values) != 1 for values in params.values()):
                    raise ValueError('Invalid query parameters.')
                payload = book_inventory() if path == '/api/books' else explorer_data(params) if path == '/api/explorer' else comparison_data(params)
                self.send_json(200, payload)
            except ValueError as exc:
                self.send_json(400, {'error': str(exc)})
            except (RatebookError, OSError) as exc:
                self.send_json(503, {'error': str(exc)})
            return
        name = STATIC_FILES.get(path)
        if not name or not (WEB_DIR / name).is_file():
            self.send_json(404, {'error': 'Not found.'})
            return
        mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        content_type = mime + '; charset=utf-8' if mime.startswith('text/') else mime
        self.send_bytes(200, (WEB_DIR / name).read_bytes(), content_type)

    def do_POST(self):
        if not self.trusted_request():
            return
        if urlsplit(self.path).path not in {self.ask_path, '/api/assessment'}:
            self.send_json(404, {'error': 'Not found.'})
            return
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            self.send_json(415, {'error': 'Send JSON with Content-Type application/json.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_BODY:
                self.send_json(413, {'error': 'Request must be between 1 and 64,000 bytes.'})
                return
            payload = json.loads(self.rfile.read(length))
            self.send_json(200, assess(get_store(), payload) if urlsplit(self.path).path == '/api/assessment' else self.answer_payload(payload))
        except (ValueError, UnicodeDecodeError) as exc:
            self.send_json(400, {'error': str(exc)})
        except (RatebookError, OSError) as exc:
            self.send_json(503, {'error': str(exc)})
        except Exception:
            self.send_json(500, {'error': 'Unable to answer. Check the server terminal for details.'})
            import traceback
            traceback.print_exc()

    def log_message(self, format, *args):
        # Do not log questions, file contents, or conversation history.
        super().log_message(format, *args)


def main():
    parser = argparse.ArgumentParser(description='Open a local ratebook Q&A web interface')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be between 1 and 65535')
    if not (WEB_DIR / 'index.html').is_file():
        parser.error(f'Frontend missing: {WEB_DIR / "index.html"}')
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), RatebookHandler)
    except OSError as exc:
        parser.exit(1, f'Could not start local server: {exc}. Try --port 8766.\n')
    print(f'Ratebook webview: http://127.0.0.1:{args.port}', flush=True)
    print('Uses your local ratebooks and Ollama. Press Ctrl+C to stop.', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nStopped.')
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
