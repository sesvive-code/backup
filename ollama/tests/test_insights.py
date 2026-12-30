import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.main import app
from backend.catalog_api import get_catalog


class InsightTests(unittest.TestCase):
    def test_requires_selected_book(self):
        response=TestClient(app).post('/api/insights/ask',json={'question':'Explain this book'})
        self.assertEqual(response.status_code,400)

    def test_demo_generates_from_exact_book_evidence(self):
        book=get_catalog('demo').query(page_size=1)['books'][0]
        with patch('backend.insights.answer_question',return_value={'answer':'supported','citations':[]}) as answer:
            response=TestClient(app).post('/api/insights/ask',json={'dataset':'demo','book_id':book['book_id'],'question':'Explain routines'})
        self.assertEqual(response.status_code,200,response.text)
        evidence=json.loads(answer.call_args.kwargs['structured_context'])
        self.assertEqual(evidence['book']['code'],book['code'])
        self.assertEqual(evidence['totals']['tables'],book['table_count'])
        self.assertEqual(answer.call_args.kwargs['projects'],[])
        self.assertEqual(response.json()['sources'][0]['file'],book['source_file'])

    def test_local_retrieval_is_filtered_to_selected_file(self):
        book=get_catalog('local').query(page_size=1)['books'][0]
        with patch('backend.insights.answer_question',return_value={'answer':'supported','citations':[]}) as answer:
            response=TestClient(app).post('/api/insights/ask',json={'dataset':'local','book_id':book['book_id'],'question':'Explain tables'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(answer.call_args.kwargs['projects'],['ratebooks'])
        self.assertEqual(answer.call_args.kwargs['retrieval_filters'],{'path':book['source_file']})
