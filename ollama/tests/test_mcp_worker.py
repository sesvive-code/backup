import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock
from assistant.mcp_worker import MCPWorker
from agent_framework.agent_graph import model_context


class WorkerTests(unittest.TestCase):
    def test_reuses_session_and_keeps_conversations_separate(self):
        opened=[]
        @asynccontextmanager
        async def connect(parameters):
            opened.append(parameters)
            yield (None,None)
        class Session:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def initialize(self):pass
            async def list_tools(self):return Item(tools=[Item(name='ask_rating')])
        worker=MCPWorker(connect,lambda r,w:Session(),'params','model')
        one=Item(ask=AsyncMock(return_value={'answer':'one'}))
        two=Item(ask=AsyncMock(return_value={'answer':'two'}))
        try:
            self.assertTrue(worker.submit().result(timeout=3)['connected'])
            self.assertEqual(worker.submit(one,'a').result(timeout=3)['answer'],'one')
            self.assertEqual(worker.submit(two,'b').result(timeout=3)['answer'],'two')
            self.assertEqual(opened,['params'])
        finally:worker.close()

    def test_context_compacts_only_previous_tool_results(self):
        messages=[{'role':'system','content':'original'}, {'role':'user','content':'old'},
                  {'role':'tool','content':'x'*4000}, {'role':'user','content':'current'},
                  {'role':'tool','content':'y'*5000}]
        selected=model_context(messages,True)
        self.assertLess(len(selected[0]['content']),1500)
        self.assertIn('shortened',selected[2]['content'])
        self.assertEqual(selected[-1]['content'],'y'*5000)
        self.assertEqual(len(messages[2]['content']),4000)


if __name__=='__main__':unittest.main()
