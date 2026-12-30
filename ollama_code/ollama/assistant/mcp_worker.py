"""One owned MCP session/task reused by HTTP requests; no action retries."""
import asyncio
from concurrent.futures import Future
import queue
import threading


class MCPWorker:
    def __init__(self, connect, session_type, parameters, model):
        self.connect,self.session_type,self.parameters,self.model=connect,session_type,parameters,model
        self.jobs=queue.Queue()
        self.lock=threading.Lock()
        self.thread=None

    def submit(self,conversation=None,question=None):
        future=Future()
        with self.lock:
            if self.thread is None:
                self.thread=threading.Thread(target=lambda:asyncio.run(self.serve()),daemon=True,name='mcp-session')
                self.thread.start()
            self.jobs.put((future,conversation,question))
        return future

    async def next_job(self):
        while True:
            try:
                return self.jobs.get_nowait()
            except queue.Empty:
                await asyncio.sleep(.02)

    async def serve(self):
        while True:
            job=await self.next_job()
            if job is None:
                return
            future,conversation,question=job
            try:
                async with self.connect(self.parameters) as (read,write):
                    async with self.session_type(read,write) as session:
                        await asyncio.wait_for(session.initialize(),30)
                        listed=(await asyncio.wait_for(session.list_tools(),30)).tools
                        while True:
                            if not future.cancelled():
                                try:
                                    result=({'connected':True,'model':self.model,'tools':[t.name for t in listed]}
                                            if conversation is None else await conversation.ask(session,listed,question))
                                except Exception as exc:
                                    if not future.done():future.set_exception(exc)
                                    # Drop connection, but never replay the failed request.
                                    raise
                                else:
                                    if not future.done():future.set_result(result)
                            job=await self.next_job()
                            if job is None:
                                return
                            future,conversation,question=job
            except Exception as exc:
                if not future.done():future.set_exception(exc)

    def close(self):
        if self.thread is not None:
            self.jobs.put(None)
            self.thread.join(timeout=5)
