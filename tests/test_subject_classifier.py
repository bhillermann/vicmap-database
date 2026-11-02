"""Hand-written tests for the DataShare subject classifier (INV-01, INV-02, INV-05).

The templates are re-declared locally from D-105 on purpose: importing the
implementation's own patterns would make these tests agree with it by
construction. Only the two public functions are imported.
"""

from __future__ import annotations

import unittest

from vicmap_acquire.subjects import classify_subject, extract_order_references

# (template text with an {order_id} slot, expected kind value, expected template id)
CONFIRMED_TEMPLATES = (
    ("Your DataShare Order {order_id} is confirmed", "confirmation", "confirmation"),
    (
        "There was an issue with your DataShare Order {order_id}",
        "order_issue",
        "order_issue",
    ),
    (
        "Your DataShare Order {order_id} is ready to download",
        "ready",
        "datashare_order_ready",
    ),
    ("Your order #{order_id} is ready to download", "ready", "order_hash_ready"),
)

DEECA_TEMPLATE = "OFFICIAL: DataShare Order ID: {first} and {second} Cancelled"
VERIFICATION_CODE_SUBJECT = "Your verification code"

ORDER_IDS = ("AB12CD", "ZZ9999", "PFYVKJ", "ZALMZM", "123456")


class SubjectTemplateTest(unittest.TestCase):
    def test_every_confirmed_template_returns_kind_id_and_template(self):
        for text, kind, template_id in CONFIRMED_TEMPLATES:
            for order_id in ORDER_IDS:
                subject = text.format(order_id=order_id)
                with self.subTest(subject=subject):
                    match = classify_subject(subject)
                    self.assertIsNotNone(match)
                    self.assertEqual(kind, match.kind.value)
                    self.assertEqual(order_id, match.order_id)
                    self.assertEqual(template_id, match.template_id)

    def test_literal_words_match_in_any_ascii_case(self):
        for text, kind, _ in CONFIRMED_TEMPLATES:
            subject = text.format(order_id="AB12CD")
            for variant in (subject.upper(), subject.lower()):
                # The upper/lower variants would also change the ID; restore it.
                variant = variant.replace("ab12cd", "AB12CD")
                with self.subTest(subject=variant):
                    match = classify_subject(variant)
                    self.assertIsNotNone(match)
                    self.assertEqual(kind, match.kind.value)
                    self.assertEqual("AB12CD", match.order_id)

    def test_verification_code_stays_unrecognised(self):
        self.assertIsNone(classify_subject(VERIFICATION_CODE_SUBJECT))

    def test_deeca_cancellation_is_not_a_delivery_subject(self):
        subject = DEECA_TEMPLATE.format(first="AB12CD", second="ZZ9999")
        self.assertIsNone(classify_subject(subject))

    def test_non_str_input_returns_none(self):
        for value in (None, b"Your DataShare Order AB12CD is confirmed", 123, ["x"]):
            with self.subTest(value=value):
                self.assertIsNone(classify_subject(value))

    def test_near_miss_families_return_none(self):
        for text, _kind, _tid in CONFIRMED_TEMPLATES:
            base = text.format(order_id="AB12CD")
            near_misses = {
                "RE prefix": "RE: " + base,
                "FW prefix": "FW: " + base,
                "Fwd prefix": "Fwd: " + base,
                "trailing text": base + " now",
                "trailing space": base + " ",
                "trailing dot": base + ".",
                "leading space": " " + base,
                "doubled space": base.replace(" ", "  ", 1),
                "nbsp": base.replace(" ", " ", 1),
                "tab": base.replace(" ", "\t", 1),
                "lowercase id": base.replace("AB12CD", "ab12cd"),
                "short id": base.replace("AB12CD", "AB12C"),
                "long id": base.replace("AB12CD", "AB12CDE"),
                "dash in id": base.replace("AB12CD", "AB-2CD"),
                "kelvin sign": base.replace("k", "K").replace("K", "K")
                if "k" in base.lower()
                else base.replace("o", "K"),
                "long s": base.replace("s", "ſ", 1),
                "fullwidth letter": base.replace("AB12CD", "ＡB12CD"),
                "fullwidth digit": base.replace("AB12CD", "AB１12CD"[:6]),
                "cyrillic a": base.replace("a", "а", 1),
                "cyrillic o": base.replace("o", "о", 1),
                "cyrillic e": base.replace("e", "е", 1),
                "zero width space": base.replace(" ", "​ ", 1),
                "bidi override": base.replace(" ", "‮ ", 1),
                "bom": "﻿" + base,
                "dotless i": base.replace("i", "ı", 1),
                "sharp s": base.replace("ss", "ß") if "ss" in base else base.replace("s", "ß", 1),
                "newline suffix": base + "\n",
                "empty": "",
            }
            for label, subject in near_misses.items():
                with self.subTest(template=text, family=label):
                    self.assertNotEqual(base, subject)
                    self.assertIsNone(classify_subject(subject))

    def test_hash_variants_are_rejected(self):
        self.assertIsNone(classify_subject("Your order AB12CD is ready to download"))
        self.assertIsNone(classify_subject("Your order ##AB12CD is ready to download"))
        self.assertIsNone(
            classify_subject("Your DataShare Order #AB12CD is ready to download")
        )
        self.assertIsNone(classify_subject("Your order # AB12CD is ready to download"))

    def test_long_s_cannot_stand_in_for_ascii_s(self):
        # Without re.ASCII, (?i) folds U+017F to "s" and U+212A to "k".
        for subject in (
            "Your Data\u017fhare Order AB12CD is confirmed",
            "Your DataShare Order AB12CD i\u017f confirmed",
            "Your DataShare Order AB12CD is con\u017firmed",
            "There was an i\u017f\u017fue with your DataShare Order AB12CD",
            "Your order #AB12CD is ready to download".replace("Your", "Y\u00f6ur"),
        ):
            with self.subTest(subject=subject):
                self.assertIsNone(classify_subject(subject))


class OrderReferenceExtractionTest(unittest.TestCase):
    def test_confirmed_templates_give_a_one_element_tuple(self):
        for text, _kind, _tid in CONFIRMED_TEMPLATES:
            for order_id in ORDER_IDS:
                subject = text.format(order_id=order_id)
                with self.subTest(subject=subject):
                    self.assertEqual((order_id,), extract_order_references(subject))

    def test_deeca_shape_gives_both_ids_in_subject_order(self):
        subject = DEECA_TEMPLATE.format(first="AB12CD", second="ZZ9999")
        self.assertEqual(("AB12CD", "ZZ9999"), extract_order_references(subject))
        subject = DEECA_TEMPLATE.format(first="ZZ9999", second="AB12CD")
        self.assertEqual(("ZZ9999", "AB12CD"), extract_order_references(subject))

    def test_deeca_shape_with_equal_ids_is_deduplicated(self):
        subject = DEECA_TEMPLATE.format(first="AB12CD", second="AB12CD")
        self.assertEqual(("AB12CD",), extract_order_references(subject))

    def test_deeca_literal_words_match_in_any_ascii_case(self):
        subject = "official: datashare order id: AB12CD AND ZZ9999 CANCELLED"
        self.assertEqual(("AB12CD", "ZZ9999"), extract_order_references(subject))

    def test_deeca_near_misses_give_empty(self):
        near_misses = (
            "OFFICIAL: DataShare Order ID: AB12CD Cancelled",
            "OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 and PFYVKJ Cancelled",
            "OFFICIAL: DataShare Order ID: AB12CD or ZZ9999 Cancelled",
            "OFFICIAL: DataShare Order ID AB12CD and ZZ9999 Cancelled",
            "OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 Cancelled.",
            "OFFICIAL: DataShare Order ID: ab12cd and ZZ9999 Cancelled",
            "OFFICIAL: DataShare Order ID: AB12CD and zz9999 Cancelled",
            "RE: OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 Cancelled",
            "OFFICIAL: DataShare Order ID: AB12CD  and ZZ9999 Cancelled",
            "OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 Cancelled ",
            "OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 Cancelled\n",
            "OFFICIAL: DataShare Order ID: AB12CD and ZZ9999 CancelKled",
        )
        for subject in near_misses:
            with self.subTest(subject=subject):
                self.assertEqual((), extract_order_references(subject))

    def test_verification_code_gives_empty(self):
        self.assertEqual((), extract_order_references(VERIFICATION_CODE_SUBJECT))

    def test_unrelated_and_empty_give_empty(self):
        for subject in ("", "Meeting notes", "RE: Your DataShare Order AB12CD is confirmed"):
            with self.subTest(subject=subject):
                self.assertEqual((), extract_order_references(subject))

    def test_non_str_input_gives_empty(self):
        for value in (None, b"OFFICIAL", 7, ("AB12CD",)):
            with self.subTest(value=value):
                self.assertEqual((), extract_order_references(value))

    def test_result_is_a_tuple_of_str(self):
        result = extract_order_references(
            DEECA_TEMPLATE.format(first="AB12CD", second="ZZ9999")
        )
        self.assertIsInstance(result, tuple)
        self.assertTrue(all(isinstance(item, str) for item in result))


class TemplateDisjointnessTest(unittest.TestCase):
    def _corpus(self):
        subjects = []
        for text, _kind, _tid in CONFIRMED_TEMPLATES:
            for order_id in ORDER_IDS:
                subjects.append(text.format(order_id=order_id))
        subjects.append(DEECA_TEMPLATE.format(first="AB12CD", second="ZZ9999"))
        subjects.append(VERIFICATION_CODE_SUBJECT)
        return subjects

    def test_each_corpus_subject_is_classified_to_at_most_its_own_template(self):
        expected = {text: tid for text, _kind, tid in CONFIRMED_TEMPLATES}
        for text, template_id in expected.items():
            for order_id in ORDER_IDS:
                subject = text.format(order_id=order_id)
                with self.subTest(subject=subject):
                    match = classify_subject(subject)
                    self.assertIsNotNone(
                        match, "disjoint templates must not collide into None"
                    )
                    self.assertEqual(template_id, match.template_id)

    def test_deeca_subject_is_not_matched_by_the_classifier(self):
        for subject in self._corpus():
            if subject.startswith("OFFICIAL:"):
                self.assertIsNone(classify_subject(subject))

    def test_classifying_the_corpus_twice_is_identical(self):
        first = [classify_subject(s) for s in self._corpus()]
        second = [classify_subject(s) for s in self._corpus()]
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
