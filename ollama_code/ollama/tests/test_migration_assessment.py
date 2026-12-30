import json
import unittest
from unittest.mock import patch
from core.migration_assessment import assess
from core.ask_ratebook import get_store


class MigrationAssessmentTests(unittest.TestCase):
    def test_scope_resolves_inherited_rows(self):
        store = get_store()
        for edition in store.editions():
            report = assess(store, {'edition': edition})
            tables = [store.resolve_table(code, edition) for code in store.get_book(edition).tables]
            self.assertEqual(report['scope']['resolved_rows'], sum(len(t.rows) for t, _, _ in tables))
            self.assertEqual(report['scope']['inherited_tables'], sum(bool(i) for _, _, i in tables))
            self.assertEqual(report['status'], 'Needs discovery')
            json.dumps(report, allow_nan=False)

    def test_phase_totals_capacity_and_scaling(self):
        store = get_store()
        report = assess(store, {'team': 2, 'days_per_week': 4, 'contingency': 0})
        totals = report['estimate']
        self.assertEqual(totals['low_days'], round(sum(p['low_days'] for p in report['phases']), 2))
        self.assertLessEqual(totals['low_days'], totals['high_days'])
        self.assertEqual(totals['low_weeks'], round(totals['low_days'] / 8, 1))
        larger = assess(store, {'assumptions': {'table_days': 10}})
        self.assertGreater(larger['estimate']['low_days'], totals['low_days'])

    def test_invalid_inputs(self):
        for payload in [[], {'edition': True}, {'edition': 999}, {'team': 0}, {'team': 1.2}, {'team': True}, {'days_per_week': 0}, {'contingency': -1}, {'contingency': float('nan')}, {'team': float('inf')}, {'assumptions': {'table_days': 0}}, {'assumptions': {'unknown': 1}}, {'target': 12}, {'confirmed': ['unknown']}, {'scenario': 'unknown'}, {'scenario': []}, {'scenario': {}}, {'unknown': 1}]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                assess(get_store(), payload)

    def test_http_assessment(self):
        from legacy import ratebook_web as web
        import threading
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.RatebookHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/api/assessment'
            with patch.object(web, 'ask_ratebook') as model:
                with urlopen(Request(url, data=b'{}', headers={'Content-Type': 'application/json'})) as response:
                    self.assertTrue(json.load(response)['phases'])
                model.assert_not_called()
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(url, data=b'{"team":0}', headers={'Content-Type': 'application/json'}))
            self.assertEqual(error.exception.code, 400)
            error.exception.close()
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
