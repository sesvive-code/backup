"""Refresh source/catalog versions and reject stale message approvals."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as Item
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.main import app
from assistant.web_service import AgentSessions
from assistant.mcp_agent import AgentConversation
from core.catalog import Catalog
from cli.generate_demo_ratebooks import generate


class FreshnessTests(unittest.TestCase):
    def test_live_catalog_changes_update_revision_and_totals_without_waiting(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();books=root/'books';generate(books,2)
            docs=root/'docs';docs.mkdir();(docs/'guide.md').write_text('Version one')
            config=root/'rag.json';config.write_text(json.dumps({'directory':str(root/'index'),'projects':{'ratebooks':str(books),'general':str(docs)}}))
            local=Catalog(books,'local',root/'local.sqlite3')
            demo=Catalog(books,'demo',root/'demo.sqlite3')
            with patch.dict('os.environ',{'RAG_CONFIG':str(config)}),patch('backend.workspace_state.DATA_DIR',root),patch('backend.workspace_state.get_catalog',side_effect=lambda dataset:local if dataset=='local' else demo):
                client=TestClient(app)
                first=client.get('/api/workspace/state').json()['versions']
                self.assertEqual(local.query()['total'],2)
                generate(books,3)
                second=client.get('/api/workspace/state').json()['versions']
                self.assertNotEqual(first['catalog:local'],second['catalog:local'])
                self.assertEqual(local.query()['total'],3)
                (docs/'guide.md').write_text('Version two with changed values')
                third=client.get('/api/workspace/state').json()['versions']
                self.assertNotEqual(second['sources'],third['sources'])
                self.assertEqual(second['catalog:local'],third['catalog:local'])

    def test_catalog_uses_same_configured_root_as_knowledge_uploads(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();books=root/'custom-books';generate(books,2)
            config=root/'rag.json';config.write_text(json.dumps({'directory':str(root/'index'),'projects':{'ratebooks':str(books)}}))
            with patch.dict('os.environ',{'RAG_CONFIG':str(config)}),patch('core.catalog.DATA_DIR',root),patch('backend.catalog_api._catalogs',{}):
                from backend.catalog_api import get_catalog
                self.assertEqual(get_catalog('local').directory,books)
                self.assertEqual(get_catalog('local').query()['total'],2)
                default=TestClient(app).get('/api/catalog').json()
                self.assertEqual(default['dataset'],'local')
                self.assertEqual(default['total'],2)

    def test_changed_sources_clear_agent_facts_and_block_old_approval(self):
        revision=['first'];called=[]
        def call(agent,question):
            called.append(question)
            agent.messages += [{'role':'user','content':question},{'role':'tool','tool_name':'retrieve_knowledge','content':'old invoice total'},{'role':'assistant','content':'old invoice answer'}]
            agent.pending_action={'id':'draft','tool':'send_teams_chat','arguments':{},'expires':9999999999}
            return {'answer':'draft','pending_action':agent.pending_action}
        sessions=AgentSessions(AgentConversation,call,revision=lambda:revision[0])
        result=sessions.ask('Find invoice INV-1042')
        revision[0]='second'
        with self.assertRaisesRegex(ValueError,'Sources changed'):
            sessions.approve(result['conversation_id'],'draft',True)
        self.assertEqual(len(called),1)
        agent=sessions.entries[result['conversation_id']]['agent']
        self.assertIsNone(agent.pending_action)
        self.assertFalse(any(isinstance(m,dict) and m.get('role') in {'tool','assistant'} for m in agent.messages))
        self.assertTrue(any(isinstance(m,dict) and m.get('content')=='Find invoice INV-1042' for m in agent.messages))

    def test_changes_during_request_discard_pending_send(self):
        revision=['first']
        def call(agent,question):
            revision[0]='second';agent.pending_action={'id':'old'}
            return {'answer':'Draft from old facts','pending_action':agent.pending_action}
        sessions=AgentSessions(AgentConversation,call,revision=lambda:revision[0])
        result=sessions.ask('Find invoice')
        self.assertIsNone(result['pending_action'])
        self.assertIn('Sources changed',result['answer'])
