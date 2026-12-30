import unittest
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock, Mock, patch
import ollama
from assistant import mcp_agent
from agent_framework.agent_graph import build_agent_graph
from agent_framework.model_graph import chat, retrieval_answer
from agent_framework.sql_graph import build_sql_graph


class ModelGraphTests(unittest.TestCase):
    def test_sync_and_streaming_keep_ollama_shapes(self):
        response = {'message':{'content':'answer'}}
        with patch.object(ollama,'chat',return_value=response):
            self.assertEqual(chat(model='test',messages=[]),response)
        chunks = [{'message':{'content':'a'}},{'message':{'content':'b'}}]
        with patch.object(ollama,'chat',return_value=iter(chunks)):
            self.assertEqual(list(chat(model='test',messages=[],stream=True)),chunks)

    def test_retrieval_is_used_before_answer(self):
        result = retrieval_answer('question',lambda q:'real snippet',lambda q,c:f'{q}: {c}')
        self.assertEqual(result['answer'],'question: real snippet')

    def test_sql_corrects_once_and_summarizes_actual_rows(self):
        generate = Mock(side_effect=['bad select','good select'])
        execute = Mock(side_effect=[ValueError('unknown column'),{'columns':['count'],'rows':[[4]]}])
        summarize = Mock(return_value='4 records')
        graph = build_sql_graph(generate,lambda x:x,lambda x:True,execute,summarize)
        result = graph.invoke({'question':'count','messages':[],'attempts':0})
        self.assertEqual(result['attempts'],2)
        self.assertIn('unknown column',generate.call_args.args[0][-1]['content'])
        summarize.assert_called_once_with('count','good select',{'columns':['count'],'rows':[[4]]})
        self.assertEqual(result['answer'],'4 records')

    def test_sql_blocked_queries_and_failed_retry_stop(self):
        execute = Mock()
        graph = build_sql_graph(lambda m:'DELETE',lambda s:s,lambda s:False,execute,Mock())
        result = graph.invoke({'question':'x','messages':[],'attempts':0})
        self.assertTrue(result['blocked']); execute.assert_not_called()
        execute = Mock(side_effect=ValueError('db error'))
        summarize = Mock()
        graph = build_sql_graph(lambda m:'SELECT',lambda s:s,lambda s:True,execute,summarize)
        result = graph.invoke({'question':'x','messages':[],'attempts':0})
        self.assertEqual(execute.call_count,2)
        self.assertEqual(result['error'],'db error'); summarize.assert_not_called()


class AgentGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_rating_routes_to_local_sources_even_if_model_requests_angular(self):
        session=Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='local rating source')])) )
        wrong=ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(name='search_code',arguments={'query':'rating'}))
        replies=[ollama.ChatResponse(message=ollama.Message(role='assistant',tool_calls=[wrong])),
                 ollama.ChatResponse(message=ollama.Message(role='assistant',content='Actual local code.'))]
        listed=[Item(name=name,description='',inputSchema={}) for name in
                ('ask_rating','search_rating_code','search_code','read_file','run_sql','get_schema')]
        with patch.object(ollama,'chat',side_effect=replies) as model:
            result=await mcp_agent.AgentConversation().ask(session,listed,'Explain PACoverageWrapper rating code')
        self.assertEqual([c.args[0] for c in session.call_tool.await_args_list],['ask_rating','search_rating_code'])
        offered={t['function']['name'] for t in model.call_args.kwargs['tools']}
        self.assertNotIn('search_code',offered)
        self.assertNotIn('run_sql',offered)
        self.assertIn('Actual local code',result['answer'])

    async def test_inventory_uses_actual_tool_without_model(self):
        session = Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='PA CW Ratebook | Edition 1 | Active')])) )
        with patch.object(ollama,'chat') as model:
            result = await mcp_agent.AgentConversation().ask(session,
                [Item(name='list_ratebooks',description='',inputSchema={})],
                'show ratebooks which are there in the code')
        model.assert_not_called()
        session.call_tool.assert_awaited_once_with('list_ratebooks',{})
        self.assertIn('PA CW Ratebook',result['answer'])

    async def test_graph_has_separate_model_and_tool_nodes(self):
        graph = build_agent_graph(None,[],mcp_agent)
        self.assertTrue({'prepare','model','tools','finish'}.issubset(graph.get_graph().nodes))

    async def test_step_limit_bounds_tool_calls(self):
        call = ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(name='ask_ratebook',arguments={'question':'x'}))
        response = ollama.ChatResponse(message=ollama.Message(role='assistant',tool_calls=[call]))
        session = Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='data')])))
        tools = [Item(name='ask_ratebook',description='',inputSchema={})]
        with patch.object(mcp_agent,'MAX_STEPS',2), patch.object(ollama,'chat',return_value=response):
            result = await mcp_agent.AgentConversation().ask(session,tools,'x')
        self.assertEqual(session.call_tool.await_count,2)
        self.assertIn('too many steps',result['answer'])

    async def test_model_failure_keeps_actual_tool_history(self):
        call = ollama.Message.ToolCall(function=ollama.Message.ToolCall.Function(name='run_sql',arguments={'query':'SELECT 1'}))
        response = ollama.ChatResponse(message=ollama.Message(role='assistant',tool_calls=[call]))
        session = Item(call_tool=AsyncMock(return_value=Item(content=[Item(type='text',text='{"columns":["n"],"rows":[[1]]}')])))
        conversation = mcp_agent.AgentConversation()
        with patch.object(ollama,'chat',side_effect=[response,ConnectionError('offline')]):
            result = await conversation.ask(session,[Item(name='run_sql',description='',inputSchema={})],'query')
        self.assertIn('offline',result['answer'])
        self.assertEqual(result['events'][0]['tool'],'run_sql')
        self.assertEqual(conversation.last_sql_result['rows'],[[1]])
        self.assertTrue(any(isinstance(m,dict) and m.get('role')=='tool' for m in conversation.messages))


if __name__ == '__main__': unittest.main()
