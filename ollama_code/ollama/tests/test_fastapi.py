"""HTTP contract and integration checks for the FastAPI migration."""
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.main import app
from backend import services

class APITests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_inventory_explorer_and_comparison(self):
        inventory = self.client.get('/api/books').json()
        self.assertEqual([b['edition'] for b in inventory['books']], [1, 2])
        data = self.client.get('/api/explorer?edition=2').json()
        self.assertTrue(data['tables'])
        self.assertTrue(any(t['inherited'] for t in data['tables']))
        result = self.client.get('/api/compare?a=1&b=2')
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()['comparison'])

    def test_validation_and_errors(self):
        for payload in ({'question': '   '}, {'question': 'x', 'history': [{'role': 'system', 'content': 'bad'}]}, {'question': 'x', 'extra': True}):
            result = self.client.post('/api/ask', json=payload)
            self.assertEqual(result.status_code, 422)
            self.assertIn('error', result.json())
        self.assertEqual(self.client.get('/api/explorer?edition=999').status_code, 400)
        self.assertEqual(self.client.get('/api/compare?a=2&b=2').status_code, 400)
        self.assertEqual(self.client.post('/api/assessment', json={'team': True}).status_code, 422)
        self.assertEqual(self.client.post('/api/ask', content='{}').status_code, 415)
        self.assertEqual(self.client.post('/api/ask', content='x'*64001, headers={'content-type':'application/json'}).status_code, 413)
        self.assertEqual(self.client.get('/api/missing').status_code, 404)
        self.assertEqual(self.client.get('/api/books?unknown=1').status_code, 400)
        self.assertEqual(self.client.get('/api/explorer?edition=1&edition=2').status_code, 400)

    def test_origin_boundary(self):
        self.assertEqual(self.client.post('/api/ask', json={'question':'hello'}, headers={'origin':'https://untrusted.example'}).status_code, 403)
        self.assertEqual(self.client.get('/api/books', headers={'origin':'http://testserver'}).status_code, 200)

    def test_question_service_and_unavailable(self):
        with patch.object(services, 'answer_question', return_value={'answer':'local answer'}) as answer:
            result = self.client.post('/api/ask', json={'question':' base rate '})
            self.assertEqual(result.json()['answer'], 'local answer')
            self.assertEqual(answer.call_args.args[0]['question'], 'base rate')
        with patch.object(services, 'book_inventory', side_effect=services.RatebookError('Unavailable')):
            self.assertEqual(self.client.get('/api/books').status_code, 503)

    def test_exact_routine_answer_without_model(self):
        with patch.object(services, 'workbook_routine_search', return_value=[]), patch.object(services, 'rating_source_search', return_value=[]), patch.object(services, 'ask_ratebook') as model:
            result = self.client.post('/api/ask', json={'question':'Collision_PC_RR'})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['routines'][0]['code'], 'Collision_PC_RR')
            model.assert_not_called()

    def test_assessment_defaults_and_overrides(self):
        result = self.client.post('/api/assessment', json={})
        self.assertEqual(result.status_code, 200)
        report = result.json()
        self.assertGreater(report['estimate']['low_days'], 0)
        self.assertEqual(len(report['phases']), 5)
        custom = self.client.post('/api/assessment', json={'edition':2,'team':4,'assumptions':{'table_days':1}})
        self.assertEqual(custom.status_code, 200)
        self.assertEqual(custom.json()['inputs']['team'], 4)

if __name__ == '__main__':
    unittest.main()
