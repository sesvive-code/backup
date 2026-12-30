"""Server-owned live-tool conversations shared by the FastAPI interface."""
import secrets
import threading
import time
from concurrent.futures import TimeoutError


class AgentSessions:
    def __init__(self, factory, call, revision=None):
        self.factory, self.call = factory, call
        if revision is None:
            from core.freshness import knowledge_revision
            revision=knowledge_revision
        self.revision=revision
        self.entries = {}
        self.lock = threading.Lock()

    def _entry(self, token, create=False):
        with self.lock:
            now = time.monotonic()
            for key, item in list(self.entries.items()):
                if now-item['used'] > 3600 and not item['lock'].locked():
                    del self.entries[key]
            if token is None and create:
                if len(self.entries) >= 64:
                    raise ValueError('Too many live-tool conversations. Reset an old conversation.')
                token = secrets.token_urlsafe(32)
                self.entries[token] = {'agent': self.factory(), 'used': now, 'lock': threading.Lock(),'source_revision':None}
            entry = self.entries.get(token)
            if entry is None:
                raise ValueError('Conversation expired. Start a new live-tool conversation.')
            if not entry['lock'].acquire(blocking=False):
                raise ValueError('A request is already running in this conversation.')
            entry['used'] = now
            return token, entry

    def ask(self, question, token=None):
        token, entry = self._entry(token, create=True)
        try:
            current=self.revision()
            if entry['source_revision'] is not None and entry['source_revision']!=current:
                entry['agent'].invalidate_sources()
            entry['source_revision']=current
            result = self.call(entry['agent'], question)
            if self.revision()!=current:
                entry['agent'].invalidate_sources()
                result={**result,'pending_action':None,'answer':'Sources changed while this request was running. Ask again to use the latest values.'}
            return {**result, 'conversation_id': token}
        finally:
            entry['used'] = time.monotonic()
            entry['lock'].release()

    def approve(self, token, action_id, approved):
        token, entry = self._entry(token)
        agent = entry['agent']
        class Approval:
            async def ask(self, session, listed, question):
                return await agent.resolve_action(session, listed, action_id, approved)
        try:
            if approved and entry['source_revision']!=self.revision():
                agent.invalidate_sources()
                raise ValueError('Sources changed after this message was prepared. Request a fresh draft before approving.')
            result = self.call(Approval(), '')
            return {**result, 'conversation_id': token}
        finally:
            entry['used'] = time.monotonic()
            entry['lock'].release()

    def reset(self, token):
        if token is None:
            return {'cleared': True}
        token, entry = self._entry(token)
        try:
            with self.lock:
                del self.entries[token]
            # Pending proposals disappear with the conversation. No tool is called.
            return {'cleared': True}
        finally:
            entry['lock'].release()


class LiveTools:
    def __init__(self):
        from assistant.mcp_agent import AgentConversation, AGENT_MODEL, ClientSession, server, stdio_client
        from assistant.mcp_worker import MCPWorker
        self.worker = MCPWorker(stdio_client, ClientSession, server, AGENT_MODEL)
        self.sessions = AgentSessions(AgentConversation, self.call)

    def call(self, conversation=None, question=None):
        future = self.worker.submit(conversation, question)
        try:
            return future.result(timeout=600)
        except TimeoutError:
            future.cancel()
            raise TimeoutError('Tool request timed out. No automatic retry was made. Check any action destination before retrying.') from None

    def status(self):
        return self.call()

    def close(self):
        self.worker.close()


_live = None
_lock = threading.Lock()


def get_live_tools():
    global _live
    with _lock:
        if _live is None:
            _live = LiveTools()
        return _live


def close_live_tools():
    global _live
    with _lock:
        if _live is not None:
            _live.close()
        _live = None
