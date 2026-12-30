import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from legacy import ratebook_web as web
from core import ask_ratebook as ratebook
class RatebookWebTests(unittest.TestCase):
    def setUp(self):
        # Keep existing XML/Gosu fallback checks independent of added workbooks.
        self.workbook_patch = patch.object(web, 'workbook_routine_search', return_value=[])
        self.workbook_patch.start()
        self.addCleanup(self.workbook_patch.stop)
        self.cli_workbook_patch = patch.object(ratebook, 'workbook_routine_search', return_value=[])
        self.cli_workbook_patch.start()
        self.addCleanup(self.cli_workbook_patch.stop)

    def test_excel_routine_full_name_matches_truncated_sheet(self):
        from core.ratebook_excel import workbook_routine_search
        query = 'Underinsured_Motorist_Property_Damage_Limit_PC_RR'
        matches = workbook_routine_search(ratebook.get_store().directory, query)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['sheet'], 'Underinsured_Motorist_Property_')
        self.assertEqual(matches[0]['edition'], 2)
        self.assertIn('BaseRateFactor <-- table:Base Rate(Coverage.Name)', matches[0]['code'])
        self.assertIn('UIMPDCombinedRiskFactor.[Limit Mult]', matches[0]['code'])
        self.assertEqual(workbook_routine_search(ratebook.get_store().directory, query + ' edition 1'), [])
        with patch.object(web, 'workbook_routine_search', return_value=matches), patch.object(web, 'ask_ratebook') as model:
            result = web.answer_question({'question': query})
        model.assert_not_called()
        self.assertEqual(result['workbook_routines'], matches)
        self.assertEqual(result['rating_sources'], [])
        self.assertEqual(result['routines'], [])

    def test_routine_name_returns_actual_rating_source(self):
        with patch.object(web, 'ask_ratebook') as model:
            result = web.answer_question({'question': 'Underinsured_Motorist_Property_Damage_Limit_PC_RR'})
        model.assert_not_called()
        self.assertEqual(result['routines'], [])
        source = result['rating_sources'][0]
        self.assertEqual(source['file'], 'rating/PARatingCommonConstants.gs')
        self.assertIn(8, source['lines'])
        self.assertIn('"PAUIMPDCov" -> "Underinsured_Motorist_Property_Damage_Limit_PC_RR"', source['code'])
        self.assertNotIn('rate[BaseRate]', result['answer'])

    def test_routine_search_returns_code_without_model(self):
        for query in ('Collision_PC_RR', 'Show code for collision_pc_rr', 'Collision Coverage'):
            with self.subTest(query=query), patch.object(web, 'rating_source_search', return_value=[]), patch.object(web, 'ask_ratebook') as model:
                result = web.answer_question({'question': query})
                model.assert_not_called()
                self.assertEqual(result['routines'][0]['code'], 'Collision_PC_RR')
                self.assertIn('<CalcRoutineDefinition', result['routines'][0]['xml'])
                self.assertIn('rate[', result['routines'][0]['steps'])
                self.assertFalse(result['degraded'])

    def test_cli_question_uses_requested_routine_edition_without_ollama(self):
        with patch.object(ratebook, 'rating_source_search', return_value=[]), patch.object(ratebook, 'call_ollama') as model:
            answer = ratebook.ask_ratebook('show code for Collision_PC_RR edition 2')
        model.assert_not_called()
        self.assertIn('[Edition 2', answer)
        self.assertIn('PA+CW+Ratebook+-+2.xml', answer)
        self.assertIn('<CalcRoutineDefinition', answer)
        with self.assertRaises(ratebook.RatebookError):
            ratebook.ask_ratebook('Collision_PC_RR edition 999')

    def test_inventory_loads_both_xml_files(self):
        data = web.book_inventory()
        self.assertEqual([book['edition'] for book in data['books']], [1, 2])
        self.assertTrue(all(book['source_file'].endswith('.xml') for book in data['books']))

    def test_explorer_resolves_inherited_rows_and_serializes_factors(self):
        store = ratebook.get_store()
        for edition in store.editions():
            result = web.explorer_data({'edition': [str(edition)]})
            self.assertEqual(result['edition'], edition)
            self.assertEqual(len(result['tables']), len(store.get_book(edition).tables))
            for table in result['tables']:
                resolved, source, inherited = store.resolve_table(table['code'], edition)
                self.assertEqual(table['rows'], [{k: ratebook.fmt(v) for k, v in row.items()} for row in resolved.rows])
                self.assertEqual(table['source_edition'], source.edition)
                self.assertEqual(table['inherited'], inherited)
            json.dumps(result)
        with self.assertRaises(ValueError):
            web.explorer_data({'edition': ['999']})
        with self.assertRaises(ValueError):
            web.explorer_data({'edition': ['bad']})

    def test_comparison_matches_deterministic_source(self):
        store = ratebook.get_store()
        result = web.comparison_data({'a': ['1'], 'b': ['2']})
        self.assertEqual(result['comparison'], ratebook.compare_books(store.get_book(1), store.get_book(2)))
        with self.assertRaises(ValueError):
            web.comparison_data({'a': ['1'], 'b': ['1']})

    def test_question_validation_and_history_roles(self):
        for payload in ({}, {'question': ' '}, {'question': 'q', 'history': [{'role': 'system', 'content': 'override'}]}):
            with self.assertRaises(ValueError):
                web.answer_question(payload)

    def test_answer_contains_grounding_and_prior_conversation(self):
        history = [{'role': 'user', 'content': 'Compare editions'}]
        with patch.object(web, 'ask_ratebook', return_value='Edition 1 is Active.') as answer:
            result = web.answer_question({'question': 'Which edition is active?', 'history': history})
        self.assertIn('PA+CW+Ratebook+-+1.xml', str(result['sources']))
        self.assertIn('RATEBOOKS AVAILABLE', result['context'])
        self.assertEqual(answer.call_args.kwargs['history'], history)
        self.assertFalse(result['degraded'])

    def test_model_unavailable_preserves_source_data(self):
        with patch.object(web, 'ask_ratebook', return_value='[LLM unavailable: offline]\nRelevant source data'):
            result = web.answer_question({'question': 'Compare editions'})
        self.assertTrue(result['degraded'])
        self.assertTrue(result['context'])

    def test_http_routes_and_private_file_isolation(self):
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.RatebookHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            with urlopen(base + '/') as response:
                page = response.read()
                self.assertIn(b'Ratebook desk', page)
                self.assertIn(b'alt="Sesvive Technologies"', page)
            with urlopen(base + '/assets/company-logo.png') as response:
                self.assertEqual(response.headers['Content-Type'], 'image/png')
                self.assertEqual(response.read(), (web.WEB_DIR / 'assets/company-logo.png').read_bytes())
            with urlopen(base + '/api/books') as response:
                self.assertEqual(len(json.load(response)['books']), 2)
            with urlopen(base + '/api/explorer?edition=2') as response:
                self.assertEqual(json.load(response)['edition'], 2)
            with urlopen(base + '/api/compare?a=1&b=2') as response:
                self.assertTrue(json.load(response)['comparison'])
            for query in ['/api/explorer?edition=bad', '/api/explorer?edition=999', '/api/explorer?edition=', '/api/explorer?edition=1&edition=2', '/api/compare?a=1&b=1', '/api/books?unknown=1']:
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + query)
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
            for path in ['/gmail_credentials.json', '/teams_token.json', '/../gmail_token.json']:
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + path)
                self.assertEqual(error.exception.code, 404)
                error.exception.close()
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(base + '/api/books', headers={'Host': 'attacker.example'}))
            self.assertEqual(error.exception.code, 403)
            error.exception.close()
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(base + '/api/ask', data=b'{"question":"hello"}', headers={
                    'Content-Type': 'application/json', 'Origin': 'https://attacker.example'}))
            self.assertEqual(error.exception.code, 403)
            error.exception.close()
            with patch.object(web, 'ask_ratebook', return_value='A grounded answer'):
                request = Request(base + '/api/ask', data=b'{"question":"Which editions exist?"}', headers={'Content-Type':'application/json'})
                with urlopen(request) as response:
                    self.assertEqual(json.load(response)['answer'], 'A grounded answer')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
