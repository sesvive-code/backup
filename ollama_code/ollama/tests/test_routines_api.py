"""Routine discovery must preserve actual XML and distinguish source references."""
from unittest.mock import patch
import unittest
from fastapi.testclient import TestClient
from backend.main import app
from core.ask_ratebook import get_store


class RoutineAPITests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_inventory_is_edition_scoped_and_never_uses_model(self):
        with patch('core.ask_ratebook.call_ollama') as model:
            for edition in get_store().editions():
                response = self.client.get(f'/api/routines?edition={edition}')
                self.assertEqual(response.status_code, 200)
                data = response.json()
                book = get_store().get_book(edition)
                self.assertEqual({r['code'] for r in data['routines']}, set(book.routines))
                self.assertEqual(data['source_file'], book.source_file)
                self.assertTrue(all(r['step_count'] > 0 for r in data['routines']))
            model.assert_not_called()
        self.assertEqual(self.client.get('/api/routines').json()['edition'], get_store().default_book().edition)

    def test_xml_steps_and_table_inheritance_are_exact(self):
        store = get_store()
        with patch('core.ask_ratebook.call_ollama') as model:
            for edition in store.editions():
                book = store.get_book(edition)
                for code, routine in book.routines.items():
                    result = self.client.get(f'/api/routines/{code}?edition={edition}')
                    self.assertEqual(result.status_code, 200, result.text)
                    data = result.json()
                    self.assertEqual(data['routine']['steps'], routine.text)
                    self.assertEqual(data['routine']['xml'], routine.source_xml)
                    self.assertEqual(data['routine']['tables'], sorted(routine.tables))
                    for reference in data['tables']:
                        if reference['available']:
                            table, source, inherited = store.resolve_table(reference['code'], edition)
                            self.assertEqual(reference['row_count'], len(table.rows))
                            self.assertEqual(reference['source_edition'], source.edition)
                            self.assertEqual(reference['inherited'], inherited)
            model.assert_not_called()

    def test_missing_and_invalid_requests(self):
        self.assertEqual(self.client.get('/api/routines?edition=999').status_code, 400)
        self.assertEqual(self.client.get('/api/routines?edition=nope').status_code, 422)
        self.assertEqual(self.client.get('/api/routines/missing?edition=1').status_code, 404)
        self.assertEqual(self.client.get('/api/routines?edition=1&edition=2').status_code, 400)
        self.assertEqual(self.client.get('/api/routines/Collision_PC_RR?unknown=true').status_code, 400)
        self.assertEqual(self.client.get('/api/routines/collision_pc_rr?edition=1').status_code, 200)

    def test_optional_sources_do_not_replace_or_hide_xml(self):
        with patch('backend.routines_api.workbook_routine_search', side_effect=OSError('unreadable workbook')), \
             patch('backend.routines_api.rating_source_search', side_effect=UnicodeError('bad source')):
            response = self.client.get('/api/routines/Collision_PC_RR?edition=2')
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertIn('<CalcRoutineDefinition', data['routine']['xml'])
            self.assertEqual(data['workbook_routines'], [])
            self.assertEqual(data['rating_sources'], [])
            self.assertEqual(len(data['notices']), 2)


if __name__ == '__main__':
    unittest.main()
