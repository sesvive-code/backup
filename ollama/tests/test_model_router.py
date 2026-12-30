import unittest

from rag.routing import parse_route_prefix, route_question


class ModelRouterTests(unittest.TestCase):
    def test_fifteen_sample_questions(self):
        samples = [
            ("Hello!", "chat"),
            ("Good morning", "chat"),
            ("Thanks!", "chat"),
            ("How are you?", "chat"),
            ("What does the rate table say about collision?", "ratebook"),
            ("Find the rate factor for age 25", "ratebook"),
            ("What is the base rate in this state?", "ratebook"),
            ("When is the effective date in the XML?", "ratebook"),
            ("Explain this .gs file", "code"),
            ("What does this .gsx method do?", "code"),
            ("How does this Java class work?", "code"),
            ("Explain this function's exception", "code"),
            ("Analyze this stack trace", "code"),
            ("Summarize the uploaded policy document", "docs"),
            ("What does the invoice say about payment?", "docs"),
        ]
        for question, expected in samples:
            with self.subTest(question=question):
                self.assertEqual(route_question(question, []), expected)

    def test_manual_route_override(self):
        self.assertEqual(parse_route_prefix("/code explain this"), ("code", False, "explain this"))

    def test_search_all_prefix(self):
        self.assertEqual(parse_route_prefix("/all /ratebook table details"),
                         ("ratebook", True, "table details"))

    def test_short_followup_keeps_previous_route(self):
        history = [{"role": "user", "content": "Explain this Java class"}]
        self.assertEqual(route_question("explain that more", history), "code")


if __name__ == "__main__":
    unittest.main()
