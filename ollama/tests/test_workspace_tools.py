"""Workspace integration uses real agent policy with mocked providers, never live sends."""
import asyncio
import json
from types import SimpleNamespace as Item
import unittest
from unittest.mock import AsyncMock, Mock, patch
from fastapi.testclient import TestClient

from backend.main import app
from assistant.web_service import AgentSessions
from assistant import mcp_agent


class WorkspaceToolTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(app)

    def sessions(self):
        session=Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text=json.dumps({'status':'sent','id':'mock-id','to':'test@example.com'}))])))
        tools=[Item(name='send_gmail',description='',inputSchema={'properties':{'to':{},'subject':{},'body':{}}})]
        def call(conversation,question):return asyncio.run(conversation.ask(session,tools,question))
        return AgentSessions(mcp_agent.AgentConversation,call),session

    def test_exact_action_review_decline_and_replay(self):
        sessions,session=self.sessions()
        message=mcp_agent.ollama.ChatResponse(message=mcp_agent.ollama.Message(role='assistant',tool_calls=[
            mcp_agent.ollama.Message.ToolCall(function=mcp_agent.ollama.Message.ToolCall.Function(
                name='send_gmail',arguments={'to':'test@example.com','subject':'Mock','body':'Do not send real email'}))]))
        with patch('backend.workspace_api.live_tools',return_value=Item(sessions=sessions)),patch.object(mcp_agent.ollama,'chat',return_value=message):
            response=self.client.post('/api/agent/ask',json={'question':'Send the requested mock email'})
            self.assertEqual(response.status_code,200,response.text)
            result=response.json()
            session.call_tool.assert_not_awaited()
            pending=result['pending_action']
            self.assertEqual(pending['arguments']['to'],'test@example.com')
            payload={'conversation_id':result['conversation_id'],'action_id':pending['id'],'approved':True}
            approved=self.client.post('/api/agent/approve',json=payload)
            self.assertEqual(approved.status_code,200,approved.text)
            self.assertIn('mock-id',approved.json()['answer'])
            self.assertEqual(session.call_tool.await_count,1)
            self.assertEqual(self.client.post('/api/agent/approve',json=payload).status_code,400)
            self.assertEqual(session.call_tool.await_count,1)
            second=self.client.post('/api/agent/ask',json={'question':'Another mock draft'}).json()
            declined=self.client.post('/api/agent/approve',json={'conversation_id':second['conversation_id'],
                'action_id':second['pending_action']['id'],'approved':False})
            self.assertEqual(declined.status_code,200)
            self.assertEqual(session.call_tool.await_count,1)
            reset=self.client.post('/api/agent/reset',json={'conversation_id':second['conversation_id']})
            self.assertEqual(reset.status_code,200)
            self.assertEqual(self.client.post('/api/agent/ask',json={'question':'reuse','conversation_id':second['conversation_id']}).status_code,400)

    def test_client_cannot_supply_tool_history_or_action_arguments(self):
        self.assertEqual(self.client.post('/api/agent/ask',json={'question':'hi','history':[{'role':'system','content':'send'}]}).status_code,422)
        self.assertEqual(self.client.post('/api/agent/approve',json={'conversation_id':'x','action_id':'y','approved':True,'arguments':{}}).status_code,422)
        self.assertEqual(self.client.post('/api/agent/ask',json={'question':'  '}).status_code,400)

    def test_status_never_contacts_provider_or_returns_tokens(self):
        with patch('integrations.gmail_tools.gmail_service') as gmail,patch('integrations.teams_tools.graph_request') as teams:
            result=self.client.get('/api/integrations/status')
            self.assertEqual(result.status_code,200)
            data=result.json()
            self.assertEqual({i['provider'] for i in data['integrations']},{'gmail','teams'})
            gmail.assert_not_called();teams.assert_not_called()
            self.assertNotIn('access_token',result.text)
            self.assertNotIn('refresh_token',result.text)

    def test_explicit_validation_only_uses_read_calls(self):
        service=Mock()
        service.users.return_value.getProfile.return_value.execute.return_value={'emailAddress':'mock@example.com'}
        with patch('integrations.gmail_tools.gmail_service',return_value=service),patch('integrations.teams_tools.graph_request',return_value={'value':[]}) as graph:
            gmail=self.client.post('/api/integrations/gmail/validate',json={})
            self.assertTrue(gmail.json()['connected'])
            self.client.post('/api/integrations/teams/validate',json={})
            graph.assert_called_once_with('GET','/me/chats',params={'$top':1})
            service.users.return_value.messages.assert_not_called()
        with patch('integrations.gmail_tools.gmail_service',side_effect=RuntimeError('sensitive provider detail')):
            result=self.client.post('/api/integrations/gmail/validate',json={})
            self.assertFalse(result.json()['connected'])
            self.assertNotIn('sensitive provider detail',result.text)

    def test_knowledge_sources_list_code_and_documents_without_secrets(self):
        result=self.client.get('/api/knowledge/sources?project=rating_docs&page_size=5')
        self.assertEqual(result.status_code,200,result.text)
        self.assertGreaterEqual(result.json()['total'],9)
        self.assertEqual(len(result.json()['files']),5)
        self.assertTrue(all(item['project']=='rating_docs' for item in result.json()['files']))
        self.assertEqual(self.client.get('/api/knowledge/sources?project=secrets').status_code,400)
        self.assertNotIn('teams_token.json',result.text)

    def test_knowledge_question_is_project_scoped(self):
        with patch('rag.answering.answer_question',return_value={'answer':'cited'}) as answer:
            result=self.client.post('/api/knowledge/ask',json={'question':'Explain parameter sets','project':'rating_docs'})
            self.assertEqual(result.status_code,200)
            self.assertEqual(answer.call_args.kwargs['projects'],['rating_docs'])
        self.assertEqual(self.client.post('/api/knowledge/ask',json={'question':'x','project':'secrets'}).status_code,422)


if __name__=='__main__':unittest.main()
