from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from backend.main import app
from rag.answering import answer_question
from rag.chunking import chunk_file
from rag.config import Config
from rag.rate_table_inventory import inventory_citations, inventory_rate_tables
from rag.retrieval import Retriever
from tests.test_rag import embed


class RateTableInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.docs = self.root / 'docs'
        self.docs.mkdir()
        (self.docs / 'relationships.md').write_text(
            'RateTable is a rate table definition. A rate table is the actual content in a table consisting of one or more rows. '
            'Rate tables and rate books have three relationships: '
            'Rule, Owned-Shared, and Owned-Not Shared. These are relationship types, not table totals.\n')
        (self.docs / 'unrelated.md').write_text(
            'Training review questions: How many contacts exist? How many times does line 17 execute?\n')
        self.books = self.root / 'ratebooks'
        self.books.mkdir()
        self.config = Config(directory=self.root / 'index',
                             projects={'rating_docs': str(self.docs), 'ratebooks': str(self.books)},
                             auto_refresh=False)
        chunks = []
        for path in sorted(self.docs.iterdir()):
            for chunk in chunk_file(path, 'rating_docs', self.docs):
                stat = path.stat()
                chunk.meta.update(source_root=str(self.docs.resolve()), mtime_ns=stat.st_mtime_ns,
                                  file_size=stat.st_size)
                chunks.append(chunk.finish())
        class MemoryStore:
            revision = 'test-embedder'
            config = self.config
            def chunks(inner_self, projects=None):
                self.snapshot_loads = getattr(self, 'snapshot_loads', 0) + 1
                return [chunk for chunk in chunks if projects is None or chunk.meta['project'] in projects]
            def generation(inner_self): return '1'
            def embed(inner_self, texts, purpose='query'): return embed(texts)
            def semantic_search(inner_self, vector, ids, limit, max_distance): return []
        self.service = type('MemoryService', (), {'config': self.config,
            'search': lambda service, query, projects=None, filters=None: self.retriever.search(query, projects=projects, filters=filters)})()
        self.service.store = MemoryStore()
        self.retriever = Retriever(self.service.store)

    def test_misspelling_and_correct_query_retrieve_identical_evidence(self):
        misspelled = self.service.search('how many ratetabels are there')
        corrected = self.service.search('how many rate tables are there')
        self.assertEqual([h['chunk'].id for h in misspelled['hits']],
                         [h['chunk'].id for h in corrected['hits']])
        self.assertTrue(misspelled['hits'])

    def test_ratable_identifier_stays_grounded_and_general_questions_skip_retrieval(self):
        explain = Mock()
        with patch.object(self.service, 'search', wraps=self.service.search) as search:
            result = answer_question('what is ratetable', service=self.service, generate=explain)
        self.assertEqual(result['retrieval']['status'], 'extractive')
        self.assertIn('A rate table is the actual content', result['answer'])
        self.assertRegex(result['answer'], r'\[S[1-9]\]')
        search.assert_called_once()
        explain.assert_not_called()
        general_service = Mock()
        general_service.search = Mock()
        general_answer = answer_question('what is 1+1', service=general_service,
                                         generate=Mock(return_value='2'))
        self.assertEqual(general_answer['answer'], '2')
        general_service.search.assert_not_called()

    def test_indexed_chunks_are_loaded_once_for_different_questions(self):
        self.service.search('rate table definition')
        self.service.search('rate book edition relationship')
        self.assertEqual(self.snapshot_loads, 1)

    def test_three_relationship_types_are_never_reported_as_three_tables(self):
        (self.books / 'sample.xml').write_text('''<Root><RateTables>
          <RateTable public-id="table:1"><Definition public-id="definition:ONE"/></RateTable>
        </RateTables></Root>''')
        answer = answer_question('how many ratetabels are there', service=self.service,
                                 generate=Mock(return_value='There are 3 rate tables. [S1]'))
        self.assertNotIn('There are 3 rate tables', answer['answer'])
        self.assertEqual(answer['retrieval']['status'], 'deterministic')
        self.assertIn('contains 1 distinct RateTable definitions', answer['answer'])
        self.assertEqual(answer['retrieval']['reason'], 'verified_ratebook_xml_inventory')

    def test_domain_match_ranks_above_unrelated_how_many_slide(self):
        result = self.service.search('how many rate tables are there')
        paths = [hit['chunk'].meta['path'] for hit in result['hits']]
        self.assertIn('relationships.md', paths)
        if 'unrelated.md' in paths:
            self.assertLess(paths.index('relationships.md'), paths.index('unrelated.md'))

    def test_xml_inventory_deduplicates_references_and_cites_definitions(self):
        (self.books / 'edition1.xml').write_text('''<Root><RateTables>
          <RateTable public-id="table:1"><Definition public-id="definition:A"/></RateTable>
          <RateTable public-id="table:2"><Definition public-id="definition:B"/></RateTable>
        </RateTables><RateBookRateTables><RateTable public-id="table:1"/></RateBookRateTables></Root>''')
        (self.books / 'edition2.xml').write_text('''<Root><RateTables>
          <RateTable public-id="table:3"><Definition public-id="definition:A"/></RateTable>
          <RateTable public-id="table:4"><Definition public-id="definition:C"/></RateTable>
        </RateTables></Root>''')
        definitions, warnings = inventory_rate_tables(self.books)
        self.assertEqual(warnings, [])
        self.assertEqual(set(definitions), {'definition:A', 'definition:B', 'definition:C'})
        citations = inventory_citations(definitions)
        self.assertEqual({source['path'] for source in citations}, {'edition1.xml', 'edition2.xml'})
        self.assertTrue(all('Definition public-id=' in source['text'] for source in citations))
        generate = Mock()
        answer = answer_question('How many rate tables are in this repository?', service=self.service, generate=generate)
        self.assertEqual(answer['retrieval']['status'], 'deterministic')
        self.assertIn('3 distinct RateTable definitions', answer['answer'])
        self.assertIn('deduplicated by Definition public-id', answer['answer'])
        self.assertTrue(answer['citations'])
        generate.assert_not_called()

    def test_knowledge_chat_api_uses_deterministic_repository_inventory(self):
        (self.books / 'edition.xml').write_text('''<Root><RateTables>
          <RateTable public-id="table:1"><Definition public-id="definition:A"/></RateTable>
        </RateTables></Root>''')
        client = TestClient(app)
        with patch('rag.service.get_service', return_value=self.service):
            response = client.post('/api/knowledge/ask', json={'question':'How many rate tables are in this repository?'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['retrieval']['status'], 'deterministic')
        self.assertIn('1 distinct RateTable definitions', response.json()['answer'])
        self.assertTrue(response.json()['citations'])

    def test_missing_evidence_and_ollama_failure_are_distinct(self):
        empty_service = Mock()
        empty_service.config = self.config
        empty_service.search.return_value = {'hits': [], 'notices': [], 'cached': False,
                                             'latency_ms': 0, 'mode': 'empty'}
        missing = answer_question('What does the indexed rating source say about the undocumented widget lifecycle?', service=empty_service)
        ollama = answer_question('How do rate tables relate to rate books?', service=self.service,
                                 generate=Mock(side_effect=ConnectionError('local model unavailable')))
        self.assertEqual(missing['answer'], 'I could not find sufficient evidence in the configured source folders. Index the relevant files or ask about a specific document, code area, or ratebook detail.')
        self.assertNotIn('Ollama', missing['answer'])
        self.assertIn('couldn’t reach Ollama', ollama['answer'])
        self.assertNotEqual(missing['retrieval']['reason'], ollama['retrieval']['reason'])


if __name__ == '__main__':
    unittest.main()
