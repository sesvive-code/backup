#!/usr/bin/env python3
"""Local web chat for the same tool-using agent as mcp_agent.py."""
import argparse
import asyncio
import json
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from assistant.mcp_agent import (AGENT_MODEL, AgentConversation, ClientSession, server,
                       stdio_client)
from legacy.ratebook_web import RatebookHandler, ThreadingHTTPServer, MAX_BODY

PAGE = Path(__file__).resolve().parent / 'mcp_agent_web' / 'index.html'


from assistant.mcp_worker import MCPWorker
import atexit

worker = MCPWorker(stdio_client, ClientSession, server, AGENT_MODEL)
atexit.register(worker.close)


async def connected_call(conversation=None, question=None):
    # All requests share one MCP process/session; each conversation keeps its own history.
    return await asyncio.wrap_future(worker.submit(conversation, question))


class Conversations:
    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def ask(self, payload):
        if not isinstance(payload, dict):
            raise ValueError('Request must be a JSON object.')
        question = payload.get('question')
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise ValueError('Enter a question between 1 and 4,000 characters.')
        token = payload.get('conversation_id')
        if token is not None and (not isinstance(token, str) or len(token) > 100):
            raise ValueError('Invalid conversation ID.')
        with self.lock:
            now = time.monotonic()
            for key, entry in list(self.entries.items()):
                if now - entry['used'] > 3600 and not entry['lock'].locked():
                    del self.entries[key]
            if token is None:
                if len(self.entries) >= 64:
                    raise ValueError('Too many conversations. Clear an old conversation or try later.')
                token = secrets.token_urlsafe(32)
                self.entries[token] = {'agent': AgentConversation(), 'lock': threading.Lock(), 'used': now}
            entry = self.entries.get(token)
            if entry is None:
                raise ValueError('Conversation expired. Start a new conversation.')
            if not entry['lock'].acquire(blocking=False):
                raise ValueError('This conversation already has a request running. Wait for it to finish.')
            entry['used'] = now
        try:
            result = asyncio.run(connected_call(entry['agent'], question.strip()))
            result['conversation_id'] = token
            return result
        finally:
            entry['used'] = time.monotonic()
            entry['lock'].release()

    def approve(self,payload):
        if not isinstance(payload,dict) or not isinstance(payload.get('approved'),bool):
            raise ValueError('approved must be a boolean')
        token=payload.get('conversation_id');action_id=payload.get('action_id')
        if not isinstance(token,str) or not isinstance(action_id,str):raise ValueError('Missing conversation/action ID')
        with self.lock:
            entry=self.entries.get(token)
            if not entry:raise ValueError('Conversation expired')
            if not entry['lock'].acquire(blocking=False):raise ValueError('Request already running')
        class ApprovalRequest:
            async def ask(self,session,listed,question):
                return await entry['agent'].resolve_action(session,listed,action_id,payload['approved'])
        try:
            result=asyncio.run(connected_call(ApprovalRequest(),''))
            result['conversation_id']=token
            return result
        finally:
            entry['used']=time.monotonic();entry['lock'].release()

    def reset(self, payload):
        if not isinstance(payload, dict):
            raise ValueError('Request must be a JSON object.')
        token = payload.get('conversation_id')
        if token is not None and not isinstance(token, str):
            raise ValueError('Invalid conversation ID.')
        with self.lock:
            entry = self.entries.get(token)
            if entry and entry['lock'].locked():
                raise ValueError('Wait for the current request before clearing the conversation.')
            self.entries.pop(token, None)
        return {'cleared': True}


conversations = Conversations()


class AgentHandler(RatebookHandler):
    answer_payload = staticmethod(conversations.ask)

    def do_GET(self):
        if not self.trusted_request():
            return
        path = urlsplit(self.path).path
        if path in {'/', '/index.html'}:
            self.send_bytes(200, PAGE.read_bytes(), 'text/html; charset=utf-8')
        elif path == '/api/status':
            try:
                self.send_json(200, asyncio.run(connected_call()))
            except Exception:
                self.send_json(503, {'connected': False, 'model': AGENT_MODEL, 'tools': [],
                                    'error': 'MCP connection failed. Check the server terminal and configured services.'})
                import traceback
                traceback.print_exc()
        elif path == '/assets/company-logo.png':
            super().do_GET()
        else:
            self.send_json(404, {'error': 'Not found.'})

    def do_POST(self):
        if urlsplit(self.path).path not in {'/api/reset','/api/approve'}:
            return super().do_POST()
        if not self.trusted_request():
            return
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            self.send_json(415, {'error': 'Send JSON with Content-Type application/json.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_BODY:
                self.send_json(413, {'error': 'Request must be between 1 and 64,000 bytes.'})
                return
            payload=json.loads(self.rfile.read(length))
            result=conversations.approve(payload) if urlsplit(self.path).path=='/api/approve' else conversations.reset(payload)
            self.send_json(200,result)
        except (ValueError, UnicodeDecodeError) as exc:
            self.send_json(400, {'error': str(exc)})


def main():
    parser = argparse.ArgumentParser(description='Web chat for your local MCP agent')
    parser.add_argument('--port', type=int, default=8767)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be between 1 and 65535')
    if not PAGE.is_file():
        parser.error(f'Frontend missing: {PAGE}')
    try:
        http = ThreadingHTTPServer(('127.0.0.1', args.port), AgentHandler)
    except OSError as exc:
        parser.exit(1, f'Could not start local server: {exc}. Try --port 8768.\n')
    print(f'MCP agent: http://127.0.0.1:{args.port}', flush=True)
    print(f'Model: {AGENT_MODEL}. Uses your configured MCP tools. Ctrl+C to stop.', flush=True)
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        http.server_close()
        worker.close()


if __name__ == '__main__':
    main()
