"""Regression tests for evidence boundaries, retrieval lifecycle and API wiring."""
import asyncio
import base64
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from backend.main import app
from backend.settings import Settings
from rag.answering import answer_question, citation_problems, pack_evidence
from rag.chunking import chunk_file, source_chunks
from rag.config import Config, load_config
from rag.evidence import check_citations
from rag.ingestion import sync
from rag.service import Service
from tests.test_rag import embed


class RetrievalHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.docs = self.root / 'docs'
        self.docs.mkdir()
        (self.docs / 'guide.md').write_text('# Parameter set\nA parameter set supplies contextual values to rating routines.\n')
        self.private = self.root / 'private'
        self.private.mkdir()
        (self.private / 'private.md').write_text('A parameter set has secret unrelated project information.\n')
        self.config = Config(directory=self.root / 'index', projects={'rating_docs': str(self.docs), 'unrelated': str(self.private)},
                             auto_refresh=False, embedding_batch_size=2)
        self.calls = []
        def counted(texts):
            self.calls.append(texts)
            return embed(texts)
        self.service = Service(self.config, counted)
        self.addCleanup(self.service.store.client._system.stop)
        self.assertFalse(sync(self.service.store)['errors'])

    def test_scoped_grounded_answer_and_followup(self):
        generate = Mock(return_value='A parameter set supplies contextual values. [S1]')
        result = answer_question('What does a parameter set provide?', service=self.service,
                                 generate=generate, projects=['rating_docs'])
        self.assertEqual(result['retrieval']['status'], 'generated')
        self.assertTrue(result['citations'])
        self.assertTrue(all(s['project'] == 'rating_docs' for s in result['citations']))
        evidence = json.loads(generate.call_args.args[0][-1]['content'])['evidence']
        self.assertEqual([s['id'] for s in evidence], [s['id'] for s in result['citations']])
        self.assertNotIn('private.md', result['context'])
        with patch.object(self.service, 'search', wraps=self.service.search) as search:
            answer_question('How does it work?', [{'role': 'user', 'content': 'parameter sets'}],
                            service=self.service, generate=generate, projects=['rating_docs'])
            self.assertIn('parameter sets', search.call_args.args[0])

    def test_bad_citations_and_model_failure_show_sources_without_dumping_them(self):
        for answer in ['Invented facts. [S99]', 'Uncited explanation.', 'First claim [S1]\n\nAnother uncited claim.']:
            result = answer_question('parameter set', service=self.service, generate=lambda *a, **k: answer)
            self.assertEqual(result['retrieval']['status'], 'evidence_only')
            self.assertIn('Relevant sources are listed below', result['answer'])
            self.assertTrue(result['citations'])
            self.assertEqual(result['retrieval']['reason'], 'citation_validation_failed')
            self.assertNotIn('Invented facts', result['answer'])
        result = answer_question('parameter set', service=self.service, generate=Mock(side_effect=TimeoutError()))
        self.assertEqual(result['retrieval']['status'], 'evidence_only')
        self.assertIn('Ollama took too long', result['answer'])
        self.assertEqual(result['retrieval']['reason'], 'ollama_timeout')
        self.assertTrue(result['degraded'])
        result = answer_question('parameter set', service=self.service, generate=Mock(return_value=''))
        self.assertEqual(result['retrieval']['reason'], 'empty_model_response')
        self.assertIn('Ollama returned an empty answer', result['answer'])

    def test_structured_answers_citations_and_abstention(self):
        data = {'answerable': True, 'paragraphs': [
            {'text': 'A parameter set supplies contextual values.', 'citations': ['S1']}]}
        generate = Mock(return_value=json.dumps(data))
        result = answer_question('parameter set', service=self.service, generate=generate)
        self.assertEqual(result['retrieval']['status'], 'generated')
        self.assertTrue(result['answer'].endswith('[S1]'))
        self.assertEqual(generate.call_args.kwargs['num_ctx'], 2048)
        self.assertEqual(generate.call_args.kwargs['num_predict'], 64)
        prompt_payload = json.loads(generate.call_args.args[0][-1]['content'])
        self.assertEqual(set(prompt_payload), {'question', 'evidence'})
        for invalid in [[], ['S99'], [123]]:
            data['paragraphs'][0]['citations'] = invalid
            result = answer_question('parameter set', service=self.service, generate=lambda *a, **k: json.dumps(data))
            self.assertEqual(result['retrieval']['status'], 'evidence_only')
        result = answer_question('parameter set', service=self.service,
                                generate=lambda *a, **k: json.dumps({'answerable': False, 'paragraphs': []}))
        self.assertEqual(result['retrieval']['status'], 'abstained')

    def test_code_explanation_does_not_include_unrelated_rate_rows(self):
        from backend import services
        mocked = {'answer':'Evidence', 'context':'[]', 'degraded':False, 'citations':[],
                  'retrieval': {'mode':'empty','status':'abstained','notices':[],'cached':False,'latency_ms':0}}
        with patch('rag.answering.answer_question', return_value=mocked) as grounded:
            services.answer_question({'question':'What inputs does the coverage wrapper expose?'})
            self.assertEqual(grounded.call_args.kwargs['structured_context'], '')

    def test_no_evidence_skips_model_and_lexical_outage_is_visible(self):
        empty = SimpleNamespace(config=self.config, search=Mock(return_value={'hits': [], 'notices': [], 'cached': False, 'latency_ms': 0, 'mode': 'empty'}))
        generate = Mock()
        result = answer_question('What does the indexed rating source say about Neptune launch fuel?', service=empty, generate=generate)
        self.assertEqual(result['retrieval']['status'], 'abstained')
        generate.assert_not_called()
        with patch.object(self.service.store, 'embed', side_effect=ConnectionError('offline')):
            result = answer_question('contextual values parameter set', service=self.service, generate=lambda *a, **k: 'Context values [S1]')
            self.assertEqual(result['retrieval']['mode'], 'lexical')
            self.assertTrue(any('Semantic search unavailable' in n for n in result['retrieval']['notices']))

    def test_embedding_batches_prefixes_and_model_contract(self):
        self.service.store.embed(['one', 'two', 'three', 'four', 'five'])
        self.assertTrue(all(len(batch) <= 2 for batch in self.calls))
        self.assertTrue(any(text.startswith('search_document: ') for batch in self.calls for text in batch))
        self.service.store.embed(['different query'], purpose='query')
        self.assertTrue(self.calls[-1][0].startswith('search_query: '))
        from rag.store import Store
        from dataclasses import replace
        with self.assertRaises(ValueError):
            Store(replace(self.config, query_prefix='changed: '), embed)
        self.service.store.embedder = lambda texts: [[float('nan')]] * len(texts)
        with self.assertRaises(ValueError):
            self.service.store.embed(['nonfinite input'])

    def test_source_root_change_and_chunk_budget_reindex(self):
        old = self.service.store.chunks()
        old_ids = {c.id for c in old}
        replacement = self.root / 'new_docs'
        replacement.mkdir()
        (replacement / 'guide.md').write_text((self.docs / 'guide.md').read_text())
        self.config.projects['rating_docs'] = str(replacement)
        from rag.access import safe_source
        self.assertFalse(any(safe_source(c.meta, self.config.projects) for c in old if c.meta['project'] == 'rating_docs'))
        self.assertEqual(sync(self.service.store, ['rating_docs'])['updated'], 1)
        self.assertTrue(all(safe_source(c.meta, self.config.projects) for c in self.service.store.chunks()))
        self.config.max_chunk_tokens = 64
        self.assertEqual(sync(self.service.store, ['rating_docs'])['updated'], 1)
        self.assertNotEqual(old_ids, {c.id for c in self.service.store.chunks()})

    def test_api_retrieval_status_and_assistant_integration(self):
        client = TestClient(app)
        with patch('rag.service.get_service', return_value=self.service):
            status = client.get('/api/rag/status')
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()['ready'])
            search = client.post('/api/rag/search', json={'question': 'parameter set', 'project': 'rating_docs'})
            self.assertEqual(search.status_code, 200)
            self.assertTrue(search.json()['sources'])
            self.assertEqual(client.post('/api/rag/search', json={'question': 'parameter set', 'project': 'unknown'}).status_code, 400)
            with patch('core.ask_ratebook.call_ollama', return_value='Parameter sets carry context. [S1]'):
                answer = client.post('/api/ask', json={'question': 'Explain parameter sets'})
                self.assertEqual(answer.status_code, 200)
                self.assertTrue(answer.json()['citations'])
                self.assertEqual(answer.json()['retrieval']['status'], 'generated')
                self.assertEqual(answer.json()['sources'], [])
        with patch('rag.service.get_service', side_effect=RuntimeError('failed DSN')):
            result = client.get('/api/rag/status')
            self.assertEqual(result.status_code, 503)
            self.assertNotIn('DSN', result.text)


class EvidenceAndConfigTests(unittest.TestCase):
    def test_source_lines_hard_budget_and_long_document(self):
        text = '\n'.join('This is an ordinary line with no punctuation' for _ in range(100))
        chunks = list(source_chunks(Path('notes.txt'), text, 'docs', 'notes.txt', budget=64))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c.text) <= 64 * 4 for c in chunks))
        for chunk in chunks:
            self.assertEqual(chunk.text, '\n'.join(text.splitlines()[chunk.meta['line_start']-1:chunk.meta['line_end']]))
        with self.assertRaises(ValueError):
            list(source_chunks(Path('minified.js'), 'x' * 10000, 'docs', 'minified.js', budget=64))
        with patch('core.rating_knowledge.extract', return_value=[('page 1', 'unbroken ' * 1000)]):
            docs = list(chunk_file(Path('/tmp/long.pdf'), 'docs', Path('/tmp'), budget=64))
            self.assertTrue(all(len(c.text) <= 64 * 4 for c in docs))
            self.assertEqual(docs[0].meta['location'], 'page 1')

    def test_exact_prompt_budget_and_provenance_check(self):
        source = {'project': 'docs', 'path': 'guide.py', 'location': 'lines 10-200', 'line_start': 10,
                  'text': '\n'.join('a' * 50 for _ in range(191))}
        packed = pack_evidence([source], 1000)
        self.assertLessEqual(len(json.dumps(packed, ensure_ascii=False, indent=2)), 1000)
        self.assertEqual(packed[0]['location'], f"lines 10-{9 + len(packed[0]['text'].splitlines())}")
        self.assertTrue(citation_problems('Claim [S2]', packed))
        events = [{'tool': 'retrieve_knowledge', 'result': 'SOURCE: docs/real.py | lines 1-2\n# references fabricated.py'}]
        self.assertIn('fabricated.py', check_citations('See fabricated.py', events))
        self.assertEqual(check_citations('See docs/real.py', events), [])
        self.assertTrue(check_citations('See other/real.py', events))

    def test_config_paths_are_relative_to_config_not_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rag.json'
            path.write_text(json.dumps({'directory': './index', 'projects': {'docs': './documents'}}))
            with patch.dict(os.environ, {'RAG_CONFIG': str(path)}):
                config = load_config()
            self.assertEqual(config.directory, (Path(directory) / 'index').resolve())
            self.assertEqual(config.projects['docs'], str((Path(directory) / 'documents').resolve()))

    def test_live_model_revision_verified_before_new_embeddings(self):
        from rag.embeddings import embed_cached
        config = Config(projects={'docs': '/tmp'})
        client = Mock()
        client.list.return_value.models = [SimpleNamespace(model='nomic-embed-text:latest', digest='changed')]
        with self.assertRaises(ValueError):
            embed_cached(config, 'pinned', None, client, ['new text'], lambda keys: {}, Mock())
        client.embed.assert_not_called()

    def test_production_settings_auth_and_capacity_gate(self):
        with self.assertRaises(ValueError):
            Settings(environment='production')
        secure = Settings(username='team', password='a-long-test-password')
        client = TestClient(app)
        with patch('backend.main.settings', secure):
            self.assertEqual(client.get('/').status_code, 401)
            self.assertEqual(client.get('/api/books').status_code, 401)
            token = base64.b64encode(b'team:a-long-test-password').decode()
            self.assertEqual(client.get('/api/books', headers={'authorization': 'Basic '+token}).status_code, 200)
            self.assertEqual(client.get('/api/health').status_code, 200)
        with patch('backend.main.rag_slots', asyncio.Semaphore(0)):
            self.assertEqual(client.post('/api/ask', json={'question': 'hello'}).status_code, 429)


if __name__ == '__main__':
    unittest.main()
