import json
import re
import unittest
from pathlib import Path

from label_printer.common import ERRORS
from label_printer.dymo import MEDIA


class TranslationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = (Path(__file__).resolve().parents[1] / "label_printer/page.html").read_text()
        cls.catalog, _ = json.JSONDecoder().raw_decode(cls.page.split("const strings = ", 1)[1])

    def test_complete_catalogs(self):
        english = self.catalog["en"]
        self.assertIn("de", self.catalog)
        for language, messages in self.catalog.items():
            with self.subTest(language=language):
                self.assertEqual(messages.keys(), english.keys())
                self.assertTrue(all(message.strip() for message in messages.values()))
        keys = re.findall(r'data-t="([^"]+)"|\bt\(\x27(\w+)\x27\)', self.page)
        self.assertFalse({a or b for a, b in keys} - english.keys())

    def test_language_is_managed_by_filaman(self):
        self.assertIn("/api/v1/me", self.page)
        self.assertNotIn("label_printer.language", self.page)
        self.assertNotIn('id="language"', self.page)
        self.assertNotIn("localStorage.setItem", self.page)

    def test_driver_messages(self):
        for code, message in ERRORS.items():
            self.assertEqual(self.catalog["en"][code], message)
        for code in MEDIA:
            self.assertIn("media_" + code, self.catalog["en"])
