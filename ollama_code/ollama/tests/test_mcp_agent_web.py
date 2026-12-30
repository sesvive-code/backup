import asyncio
import json
import threading
import unittest
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import ollama
from assistant import mcp_agent as agent
from legacy import mcp_agent_web as web
from core import ask_ratebook
def reply(text='', tool=None, args=None):
    calls = [ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(
        name=tool, arguments=args or {}))] if tool else None
    return ollama.ChatResponse(message=ollama.Message(role='assistant', content=text, tool_calls=calls))


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_sql_fallback_and_result_capture(self):
        session = Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text', text='{"columns":["count"],"rows":[[3]]}')])) )
        conversation = agent.AgentConversation()
        with patch.object(agent.ollama, 'chat', side_effect=[reply('```sql\nSELECT count(*) FROM students\n```'), reply('There are 3 students.')]):
            result = await conversation.ask(session, [Item(name='run_sql',description='',inputSchema={})], 'Count students')
        self.assertEqual(result['answer'], 'There are 3 students.')
        self.assertEqual(conversation.last_sql_result['rows'], [[3]])
        session.call_tool.assert_awaited_once_with('run_sql', {'query':'SELECT count(*) FROM students'})

    async def test_tool_loop_and_followup_history(self):
        conversation = agent.AgentConversation()
        tool = Item(name='ask_ratebook', description='', inputSchema={})
        session = Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text', text='Actual workbook code')])) )
        with patch.object(agent.ollama, 'chat', side_effect=[reply(tool='ask_ratebook', args={'question':'Collision_PC_RR'}), reply('From Excel: actual code'), reply('Follow-up answer')]) as chat:
            result = await conversation.ask(session, [tool], 'Collision_PC_RR')
            self.assertEqual(result['answer'], 'From Excel: actual code')
            self.assertEqual(result['events'][0]['result'], 'Actual workbook code')
            await conversation.ask(session, [tool], 'Explain that')
            messages = chat.call_args.kwargs['messages']
            self.assertTrue(any(isinstance(m, dict) and m.get('content') == 'Actual workbook code' for m in messages))
        session.call_tool.assert_awaited_once_with('ask_ratebook', {'question': 'Collision_PC_RR'})

    async def test_send_returns_actual_receipt_and_never_retries(self):
        session = Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text', text=json.dumps({'status':'sent','id':'real-id','to':'user@example.com'}))])))
        tools = [Item(name='send_gmail', description='', inputSchema={})]
        with patch.object(agent.ollama, 'chat', return_value=reply(tool='send_gmail', args={'to':'user@example.com', 'body':'hello'})):
            conversation=agent.AgentConversation()
            result = await conversation.ask(session, tools, 'Send hello to user@example.com')
        session.call_tool.assert_not_awaited()
        pending=result['pending_action']
        result=await conversation.resolve_action(session,tools,pending['id'],True)
        self.assertIn('real-id', result['answer'])
        self.assertEqual(session.call_tool.await_count, 1)
        session.call_tool = AsyncMock(side_effect=TimeoutError())
        with patch.object(agent.ollama, 'chat', return_value=reply(tool='send_gmail')):
            conversation=agent.AgentConversation()
            result = await conversation.ask(session, tools, 'Send an email')
            result = await conversation.resolve_action(session,tools,result['pending_action']['id'],True)
        self.assertIn('No automatic retry', result['answer'])
        self.assertEqual(session.call_tool.await_count, 1)


class WebTests(unittest.TestCase):
    def test_server_owned_sessions_and_reset(self):
        store = web.Conversations()
        async def ask(conversation, question):
            conversation.messages.append({'role':'user','content':question})
            return {'answer':str(len(conversation.messages)), 'events':[]}
        with patch.object(web, 'connected_call', side_effect=ask):
            first = store.ask({'question':'one', 'history':[{'role':'system','content':'untrusted'}]})
            second = store.ask({'question':'two','conversation_id':first['conversation_id']})
            other = store.ask({'question':'separate'})
        self.assertEqual(second['answer'], '3')
        self.assertEqual(other['answer'], '2')
        self.assertNotEqual(other['conversation_id'], first['conversation_id'])
        store.reset({'conversation_id':first['conversation_id']})
        with self.assertRaises(ValueError):
            store.ask({'question':'stale','conversation_id':first['conversation_id']})
        for payload in ({}, [], {'question':' '}, {'question':'x','conversation_id':[]}):
            with self.assertRaises(ValueError): store.ask(payload)

    def test_mcp_ratebook_tool_reads_excel_without_nested_llm(self):
        registered = {}
        class MCP:
            def tool(self, name=None):
                def register(function):
                    registered[name or function.__name__] = function
                    return function
                return register
        ask_ratebook.register_ratebook_tools(MCP())
        with patch.object(ask_ratebook, 'call_ollama') as model:
            result = registered['ask_ratebook']('Underinsured_Motorist_Property_Damage_Limit_PC_RR')
        self.assertIn('Routine instructions from Excel', result)
        self.assertIn('UIMPDCombinedRiskFactor', result)
        model.assert_not_called()

    def test_http_agent_routes_origin_and_asset_isolation(self):
        http = web.ThreadingHTTPServer(('127.0.0.1',0), web.AgentHandler)
        thread = threading.Thread(target=http.serve_forever, daemon=True); thread.start()
        base = f'http://127.0.0.1:{http.server_port}'
        try:
            with urlopen(base) as response:
                self.assertIn(b'/api/ask', response.read())
            with patch.object(web, 'connected_call', new=AsyncMock(return_value={'connected':True,'tools':['ask_ratebook'],'model':'test'})):
                with urlopen(base+'/api/status') as response:
                    self.assertTrue(json.load(response)['connected'])
            with patch.object(web.AgentHandler,'answer_payload', staticmethod(lambda payload: {'answer':'mock','conversation_id':'id','events':[]})):
                with urlopen(Request(base+'/api/ask', data=b'{"question":"hello"}', headers={'Content-Type':'application/json'})) as response:
                    self.assertEqual(json.load(response)['answer'],'mock')
            with urlopen(Request(base+'/api/reset',data=b'{}',headers={'Content-Type':'application/json'})) as response:
                self.assertTrue(json.load(response)['cleared'])
            for path in ('/gmail_token.json','/mcp_server.py','/api/books'):
                with self.assertRaises(HTTPError) as error: urlopen(base+path)
                self.assertEqual(error.exception.code,404); error.exception.close()
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(base+'/api/ask',data=b'{"question":"hi"}',headers={'Content-Type':'application/json','Origin':'https://outside.example'}))
            self.assertEqual(error.exception.code,403); error.exception.close()
        finally:
            http.shutdown(); http.server_close(); thread.join(timeout=2)


if __name__ == '__main__': unittest.main()
