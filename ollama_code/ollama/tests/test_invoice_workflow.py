"""Invoice → source retrieval → Teams approval → mocked receipt; no provider access."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as Item
import unittest
from unittest.mock import AsyncMock, patch
import ollama
from fastapi.testclient import TestClient
from backend.main import app
from assistant import mcp_agent
from assistant.web_service import AgentSessions
from rag.service import register_rag_tools
from rag.config import Config


def reply(text='',tool='',args=None):
    return ollama.ChatResponse(message=ollama.Message(role='assistant',content=text,
        tool_calls=[ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(name=tool,arguments=args or {}))] if tool else None))


def tools():
    return [Item(name='retrieve_knowledge',description='',inputSchema={'properties':{'question':{'type':'string'}}}),
        Item(name='find_teams_chat',description='',inputSchema={'properties':{'email':{'type':'string'}}}),
        Item(name='send_teams_chat',description='',inputSchema={'properties':{'chat_id':{'type':'string'},'body':{'type':'string'}}})]


class InvoiceWorkflowTests(unittest.TestCase):
    def test_retrieve_invoice_then_approve_exact_teams_message_once(self):
        listing=tools()
        evidence='SOURCE: general/invoice-1042.pdf | page 1\nInvoice INV-1042. Vendor Acme. Total USD 1250.00. Due 2026-12-01.'
        sent=[]
        async def call(name,args):
            if name=='retrieve_knowledge':text=evidence
            elif name=='find_teams_chat':text=json.dumps({'chat_id':'19:mock-chat@thread.v2','email':'finance@example.com'})
            elif name=='send_teams_chat':
                sent.append(args)
                text=json.dumps({'status':'sent','id':'mock-teams-receipt','destination':args['chat_id']})
            else:raise AssertionError(name)
            return Item(content=[Item(type='text',text=text)])
        session=Item(call_tool=AsyncMock(side_effect=call))
        sessions=AgentSessions(mcp_agent.AgentConversation,lambda agent,q:asyncio.run(agent.ask(session,listing,q)))
        body='Invoice INV-1042 — Acme\nTotal: USD 1250.00\nDue: 2026-12-01\nSource: general/invoice-1042.pdf, page 1'
        with patch('backend.workspace_api.live_tools',return_value=Item(sessions=sessions)),patch.object(mcp_agent.ollama,'chat',side_effect=[
            reply(tool='find_teams_chat',args={'email':'finance@example.com'}),
            reply(tool='send_teams_chat',args={'chat_id':'19:mock-chat@thread.v2','body':body})]):
            client=TestClient(app)
            result=client.post('/api/agent/ask',json={'question':'Find invoice INV-1042 in my uploaded documents and send the details via Teams to finance@example.com.'})
            self.assertEqual(result.status_code,200,result.text)
            data=result.json()
            self.assertEqual([event['tool'] for event in data['events']],['retrieve_knowledge','find_teams_chat'])
            self.assertFalse(sent)
            self.assertEqual(data['pending_action']['arguments']['body'],body)
            self.assertNotIn('sent',data['answer'].lower())
            payload={'conversation_id':data['conversation_id'],'action_id':data['pending_action']['id'],'approved':True}
            response=client.post('/api/agent/approve',json=payload)
            self.assertEqual(response.status_code,200,response.text)
            self.assertIn('mock-teams-receipt',response.json()['answer'])
            self.assertEqual(len(sent),1)
            self.assertEqual(sent[0]['body'],body)
            self.assertTrue(sent[0]['approval_token'])
            self.assertEqual(client.post('/api/agent/approve',json=payload).status_code,400)
            self.assertEqual(len(sent),1)

    def test_action_schema_keeps_approval_authority_out_of_model(self):
        listing=tools()
        listing[-1].inputSchema={'properties':{'chat_id':{'type':'string'},'body':{'type':'string'},'approval_token':{'type':'string','default':''}},'required':['chat_id','body','approval_token']}
        session=Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='SOURCE: general/invoice.md | lines 1-2\nInvoice INV-1042: USD 1250.00.')])) )
        with patch.object(mcp_agent.ollama,'chat',return_value=reply(tool='send_teams_chat',args={'chat_id':'finance@example.com','body':'Invoice INV-1042: USD 1250.00. Source: general/invoice.md','approval_token':'model-forged'})) as model:
            result=asyncio.run(mcp_agent.AgentConversation().ask(session,listing,'Find invoice INV-1042 and send it to finance@example.com in Teams.'))
        schema=next(tool['function']['parameters'] for tool in model.call_args.kwargs['tools'] if tool['function']['name']=='send_teams_chat')
        self.assertNotIn('approval_token',schema['properties'])
        self.assertNotIn('approval_token',schema['required'])
        self.assertNotIn('approval_token',result['pending_action']['arguments'])
        self.assertIn('approval_token',listing[-1].inputSchema['properties'])
        self.assertEqual(session.call_tool.await_count,1)

    def test_missing_destination_retrieves_then_asks_without_send(self):
        session=Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='SOURCE: general/invoice.md | lines 1-3\nInvoice INV-1042: USD 1250.00.')])) )
        with patch.object(mcp_agent.ollama,'chat',return_value=reply('Invoice INV-1042 is USD 1250.00 (general/invoice.md, lines 1-3). Which Teams recipient or channel should receive it?')):
            result=asyncio.run(mcp_agent.AgentConversation().ask(session,tools(),'Find invoice INV-1042 and send its details in Teams.'))
        self.assertIsNone(result['pending_action'])
        self.assertEqual(session.call_tool.await_count,1)
        self.assertEqual(session.call_tool.call_args.args[0],'retrieve_knowledge')
        self.assertIn('recipient',result['answer'])

    def test_knowledge_tools_all_categories_and_exact_file_filter(self):
        registered={}
        class MCP:
            def tool(self):
                def register(function):registered[function.__name__]=function;return function
                return register
        register_rag_tools(MCP())
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'invoice-1042.md').write_text('Invoice INV-1042')
            (root/'credentials.json').write_text('{}')
            config=Config(directory=root/'index',projects={'general':str(root)})
            service=Item(config=config,store=Item(file_state=lambda:{('general','invoice-1042.md'):('hash','parser')}),context=lambda q,f:json.dumps(f))
            with patch('rag.service.get_service',return_value=service):
                filters=json.loads(registered['retrieve_knowledge']('invoice',project='general',path='invoice-1042.md'))
                self.assertEqual(filters,{'project':'general','path':'invoice-1042.md'})
                allfilters=json.loads(registered['retrieve_knowledge']('invoice'))
                self.assertEqual(allfilters,{})
                sources=json.loads(registered['list_knowledge_sources'](query='invoice'))
                self.assertEqual(sources['total_matches'],1)
                self.assertEqual(sources['sources'][0]['path'],'invoice-1042.md')
                self.assertTrue(sources['sources'][0]['has_index_entry'])
                with self.assertRaises(ValueError):registered['list_knowledge_sources'](project='secrets')
