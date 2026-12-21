from django.test import TestCase


class PageTests(TestCase):
    def test_pages_load_on_an_empty_database(self):
        for url in ['/', '/rooms/', '/login/']:
            self.assertEqual(self.client.get(url).status_code, 200, url)
