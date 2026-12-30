"""Catalog correctness: bounded pages, stable IDs, varied samples, family isolation."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.main import app
from core.catalog import Catalog
from core.ask_ratebook import RatebookStore, RatebookError, parse_ratebook_file
from cli.generate_demo_ratebooks import generate


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sources = self.root/'books'
        generate(self.sources, 20)
        self.catalog = Catalog(self.sources, 'demo', self.root/'catalog.sqlite3')

    def test_samples_are_distinct_and_match_full_parser(self):
        result = self.catalog.query()
        self.assertEqual(result['total'], 20)
        self.assertEqual(len(result['books']), 10)
        all_books = self.catalog.query(page_size=100)['books']
        self.assertEqual(len({b['book_id'] for b in all_books}), 20)
        self.assertEqual(len({b['code'] for b in all_books}), 20)
        self.assertLess(len({b['edition'] for b in all_books}), 20)
        self.assertGreater(len({b['row_count'] for b in all_books}), 5)
        self.assertGreater(len({b['effective'] for b in all_books}), 5)
        self.assertEqual(self.catalog.loaded, {})
        fingerprints = set()
        for item in all_books:
            book = parse_ratebook_file(self.sources/item['source_file'])
            self.assertEqual(item['table_count'], len(book.tables))
            self.assertEqual(item['row_count'], sum(len(t.rows) for t in book.tables.values()))
            self.assertEqual(item['routine_count'], len(book.routines))
            fingerprints.add(str(book.tables['BaseRate'].rows))
        self.assertEqual(len(fingerprints), 20)

    def test_pagination_filters_sort_empty_and_bounds(self):
        first = self.catalog.query(page=1)
        second = self.catalog.query(page=2)
        self.assertFalse({b['book_id'] for b in first['books']} & {b['book_id'] for b in second['books']})
        self.assertEqual(self.catalog.query(page=999)['page'], 2)
        self.assertEqual(self.catalog.query(q='California')['total'], 1)
        self.assertEqual(self.catalog.query(q='%')['total'], 0)
        self.assertEqual(self.catalog.query(q='not-a-book')['books'], [])
        active = self.catalog.query(status='Active', sort='tables_desc')
        self.assertTrue(all(b['status']=='Active' for b in active['books']))
        self.assertEqual(active['summary']['total_books'], 20)
        with self.assertRaises(ValueError):self.catalog.query(page_size=1000)
        with self.assertRaises(ValueError):self.catalog.query(sort='SQL INJECTION')

    def test_selection_is_lazy_and_edition_is_not_identity(self):
        books = self.catalog.query(page_size=100)['books']
        same_edition = [b for b in books if b['edition']==1]
        selected, book = self.catalog.selected_store(same_edition[-1]['book_id'])
        self.assertEqual(book.code, same_edition[-1]['code'])
        self.assertEqual(len(self.catalog.loaded), 1)
        self.assertEqual(len(selected.books), 1)
        with self.assertRaises(RatebookError):RatebookStore(self.sources).get_book(1)

    def test_updates_deletes_duplicates_and_bad_xml(self):
        self.catalog.query()
        (self.sources/'DEMO_PA_0001.xml').unlink()
        (self.sources/'duplicate.xml').write_bytes((self.sources/'DEMO_PA_0002.xml').read_bytes())
        (self.sources/'broken.xml').write_text('<import>')
        self.catalog.refresh(force=True)
        result = self.catalog.query(page_size=100)
        self.assertEqual(result['total'], 18)  # deleted1 and duplicate identity excluded
        self.assertEqual(len(result['warnings']), 2)
        (self.sources/'duplicate.xml').unlink()
        self.catalog.refresh(force=True)
        self.assertEqual(self.catalog.query()['total'], 19)

    def test_apis_select_correct_book_without_model(self):
        client = TestClient(app)
        with patch('backend.catalog_api.get_catalog', return_value=self.catalog), patch('core.ask_ratebook.call_ollama') as model:
            listing = client.get('/api/catalog?dataset=demo&page_size=5').json()
            self.assertEqual(listing['total'], 20)
            self.assertEqual(len(listing['books']), 5)
            chosen = listing['books'][0]
            book_id = chosen['book_id']
            suffix = f'dataset=demo&book_id={book_id}'
            explorer = client.get('/api/explorer?'+suffix).json()
            self.assertEqual(explorer['book_id'], book_id)
            self.assertEqual(explorer['book_name'], chosen['name'])
            routines = client.get('/api/routines?'+suffix).json()
            code = routines['routines'][0]['code']
            detail = client.get(f'/api/routines/{code}?'+suffix).json()
            self.assertEqual(detail['book_id'], book_id)
            self.assertTrue(detail['routine']['xml'])
            other = next(b for b in self.catalog.query(page_size=100)['books'] if b['edition']==chosen['edition'] and b['book_id']!=book_id)
            compare = client.get(f'/api/compare?dataset=demo&a_id={book_id}&b_id={other["book_id"]}')
            self.assertEqual(compare.status_code, 200, compare.text)
            self.assertEqual(compare.json()['a_book']['book_id'], book_id)
            assessment = client.post('/api/assessment',json={'dataset':'demo','book_id':book_id})
            self.assertEqual(assessment.status_code, 200, assessment.text)
            self.assertEqual(assessment.json()['scope']['book_id'], book_id)
            answer = client.post('/api/ask',json={'question':'Show base rate table','dataset':'demo','book_id':book_id})
            self.assertEqual(answer.status_code, 200)
            self.assertIn('SYNTHETIC', answer.json()['answer'])
            model.assert_not_called()

    def test_inheritance_is_same_family_and_loaded_only_when_needed(self):
        from project_paths import RATEBOOKS_DIR
        local = Catalog(RATEBOOKS_DIR, 'local', self.root/'local-catalog.sqlite3')
        record = next(b for b in local.query(page_size=100)['books'] if b['edition']==2)
        store, selected = local.selected_store(record['book_id'])
        self.assertEqual(len(local.loaded), 1)
        empty = next(t.code for t in selected.tables.values() if not t.rows)
        table, source, inherited = store.resolve_table(empty)
        self.assertTrue(inherited)
        self.assertEqual(source.code, selected.code)
        self.assertTrue(table.rows)
        self.assertEqual(len(local.loaded), 2)
        # Global legacy lookup also cannot inherit from an unrelated family.
        from core.ask_ratebook import RateBook, Table
        unrelated = RateBook('other','Other',1,'','Active','other.xml', tables={'T':Table('x','T','T',[],[],[{'Factor':9}])})
        chosen = RateBook('chosen','Chosen',2,'','Stage','chosen.xml',tables={'T':Table('y','T','T',[],[],[])})
        direct = object.__new__(RatebookStore)
        direct.books = [unrelated, chosen]
        resolved, source, inherited = direct.resolve_table('T', 2)
        self.assertFalse(inherited)
        self.assertEqual(resolved.rows, [])

    def test_removed_metadata_cache_is_rebuilt_without_losing_sources(self):
        self.assertEqual(self.catalog.query()['total'], 20)
        self.catalog.path.unlink()
        self.assertEqual(self.catalog.query()['total'], 20)
        self.assertEqual(len(list(self.sources.glob('*.xml'))), 20)

    def test_generator_preserves_modified_files_and_real_sources(self):
        generate(self.sources, 20)  # idempotent
        path = self.sources/'DEMO_PA_0001.xml'
        path.write_text('modified')
        with self.assertRaises(ValueError):generate(self.sources, 20)


if __name__ == '__main__':unittest.main()
