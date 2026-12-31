import unittest

from label_printer.media import dimensions, media_name, profiles, roll_range


class MediaTests(unittest.TestCase):
    def test_static_and_dynamic_fixed(self):
        names = ["iso_a4_210x297mm", "na_letter_8.5x11in", "na_index-4x6_4x6in",
                 "label_38x90mm", "label_12x12.7mm", "roll_62x100mm"]
        self.assertEqual(profiles(names), ["A4", "Letter", "4x6", "38x90", "12x12.7", "62x100"])
        self.assertEqual(dimensions("12x12.7"), (12, 12.7))
        self.assertEqual(media_name("Letter", names), names[1])
        self.assertEqual(media_name("38x90", names), names[3])
        self.assertEqual(media_name("29x90", ["label_29x90mm"]), "label_29x90mm")
        self.assertEqual(media_name("A4", ["a4"]), "a4")

    def test_continuous_range(self):
        names = ["roll_min_12x12.7mm", "roll_max_62x1000mm"]
        self.assertEqual(profiles(names), [])
        self.assertEqual(roll_range(names), dict(min_width=12, max_width=62, min_length=12.7, max_length=1000))
        self.assertEqual(media_name("roll-62x80", names), "custom_62x80mm")
        self.assertEqual(media_name("roll-12x12.7", names), "custom_12x12.7mm")
        self.assertIsNone(media_name("roll-63x80", names))
        self.assertIsNone(media_name("62x80", names))
        self.assertIsNone(roll_range(names[:1]))
        self.assertIsNone(roll_range(["roll_min_62x90mm", "roll_max_12x80mm"]))

    def test_safety_and_canonical_ids(self):
        for value in ("11x90", "217x90", "12x1001", "216x1000", "12x12.123", "foo", "12x12in"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dimensions(value)
        self.assertEqual(profiles(["bad_999x999mm", "roll_min_12x12mm",
                                   "custom_max_62x1000mm", "label-38x90mm"]), [])
        self.assertIsNone(media_name("roll-216x1000", ["roll_min_12x12mm", "roll_max_216x1000mm"]))
        self.assertEqual(profiles(["label_38.25x90mm", "other_38.25x90mm"]), ["38.25x90"])
        self.assertEqual(dimensions("38.25x90"), (38.25, 90))
