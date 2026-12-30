import unittest
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock,patch
import ollama
from assistant import mcp_agent
from legacy import mcp_agent_web as web
from agent_framework.action_policy import validate


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_send_before_approval_and_no_replay(self):
        conversation=mcp_agent.AgentConversation()
        session=Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='{"status":"sent","id":"confirmed","to":"a@example.com"}')])))
        tools=[Item(name='send_gmail',description='',inputSchema={})]
        call=ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(name='send_gmail',arguments={'to':'a@example.com','subject':'Test','body':'Hello'}))
        response=ollama.ChatResponse(message=ollama.Message(role='assistant',tool_calls=[call]))
        with patch.object(ollama,'chat',return_value=response):
            result=await conversation.ask(session,tools,'Send Hello to a@example.com')
        session.call_tool.assert_not_awaited()
        action=result['pending_action']
        approved=await conversation.resolve_action(session,tools,action['id'],True)
        self.assertIn('confirmed',approved['answer'])
        actual=session.call_tool.call_args.args[1]
        token=actual.pop('approval_token')
        validate('send_gmail',actual,token)
        with self.assertRaises(ValueError):await conversation.resolve_action(session,tools,action['id'],True)
        self.assertEqual(session.call_tool.await_count,1)

    async def test_declining_never_calls_tool(self):
        conversation=mcp_agent.AgentConversation()
        conversation.pending_action={'id':'request','tool':'send_gmail','arguments':{},'expires':9999999999}
        session=Item(call_tool=AsyncMock())
        result=await conversation.resolve_action(session,[],'request',False)
        session.call_tool.assert_not_awaited()
        self.assertIn('declined',result['answer'])


class ApprovalWebTests(unittest.TestCase):
    def test_trusted_endpoint_uses_stored_action_arguments(self):
        conversations=web.Conversations()
        agent=mcp_agent.AgentConversation()
        agent.pending_action={'id':'request','tool':'send_gmail','arguments':{'to':'a@example.com','subject':'Test','body':'Real body'},'expires':9999999999}
        import threading,time
        conversations.entries['conversation']={'agent':agent,'lock':threading.Lock(),'used':time.monotonic()}
        session=Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='{"status":"sent","id":"actual"}')])))
        tools=[Item(name='send_gmail')]
        async def connected(conversation,question):return await conversation.ask(session,tools,question)
        with patch.object(web,'connected_call',side_effect=connected):
            result=conversations.approve({'conversation_id':'conversation','action_id':'request','approved':True,'arguments':{'body':'tampered'}})
        self.assertIn('actual',result['answer'])
        self.assertEqual(session.call_tool.call_args.args[1]['body'],'Real body')
        self.assertEqual(session.call_tool.await_count,1)

class ServerGrantTests(unittest.IsolatedAsyncioTestCase):
    async def test_signed_grant_survives_mcp_default_arguments(self):
        from mcp.server.fastmcp import FastMCP
        from agent_framework.action_policy import requires_approval,grant
        server=FastMCP('test-grants')
        called=[]
        @server.tool()
        @requires_approval
        def proposed_action(to:str,introduction:str='')->str:
            called.append(to);return 'accepted'
        token=grant('proposed_action',{'to':'a@example.com','introduction':''})
        result=await server.call_tool('proposed_action',{'to':'a@example.com','approval_token':token})
        self.assertEqual(called,['a@example.com'])
