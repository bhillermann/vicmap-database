"""Boundary, tightening, strictness and fail-closed tests for ``expiry`` (D-107)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from vicmap_acquire.expiry import (
    MAX_PRESIGNED_EXPIRES_SECONDS,
    estimated_link_expiry,
    link_is_downloadable,
    presigned_expiry,
)

UTC = timezone.utc
RETENTION = timedelta(days=7)
UNSIGNED = (
    "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/"
    "test/Order_AB12CD.zip"
)
SIGNATURE = "ab" * 32


def _signed(date: str = "20260819T012345Z", expires: str = "604800", **extra) -> str:
    query = (
        "X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAEXAMPLE%2F20260819%2Fap-southeast-2%2Fs3%2Faws4_request"
        f"&X-Amz-Date={date}"
        f"&X-Amz-Expires={expires}"
        "&X-Amz-SignedHeaders=host"
        f"&X-Amz-Signature={SIGNATURE}"
    )
    for name, value in extra.items():
        query += f"&{name}={value}"
    return f"{UNSIGNED}?{query}"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%SZ")


class EstimatedLinkExpiryTest(unittest.TestCase):
    def test_unsigned_real_shape_is_received_plus_retention(self):
        received = datetime(2026, 10, 28, 5, 12, 34, 567890, tzinfo=UTC)
        self.assertEqual(
            datetime(2026, 11, 4, 5, 12, 34, 567890, tzinfo=UTC),
            estimated_link_expiry(received, UNSIGNED, retention=RETENTION),
        )

    def test_a_non_utc_received_time_gives_the_same_utc_instant(self):
        offset = timezone(timedelta(hours=10))
        received = datetime(2026, 10, 28, 15, 12, 34, 567890, tzinfo=offset)
        result = estimated_link_expiry(received, UNSIGNED, retention=RETENTION)
        self.assertEqual(datetime(2026, 11, 4, 5, 12, 34, 567890, tzinfo=UTC), result)
        self.assertEqual(timedelta(0), result.utcoffset())

    def test_trailing_question_mark_and_fragment_do_not_change_the_result(self):
        received = datetime(2026, 10, 28, 5, 0, tzinfo=UTC)
        expected = received + RETENTION
        for suffix in ("?", "#frag", "?#frag", "#?a=b", "#X-Amz-Date=bad"):
            with self.subTest(suffix=suffix):
                self.assertEqual(
                    expected,
                    estimated_link_expiry(received, UNSIGNED + suffix, retention=RETENTION),
                )

    def test_an_earlier_signed_expiry_tightens_the_window(self):
        received = datetime(2026, 8, 19, 1, 0, tzinfo=UTC)
        url = _signed("20260819T010000Z", "3600")
        self.assertEqual(
            datetime(2026, 8, 19, 2, 0, tzinfo=UTC),
            estimated_link_expiry(received, url, retention=RETENTION),
        )

    def test_a_later_signed_expiry_never_extends_the_window(self):
        received = datetime(2026, 8, 19, 1, 0, tzinfo=UTC)
        url = _signed("20260819T010000Z", "604800")
        self.assertEqual(
            received + timedelta(days=3),
            estimated_link_expiry(received, url, retention=timedelta(days=3)),
        )

    def test_an_equal_signed_expiry_returns_that_instant(self):
        received = datetime(2026, 8, 19, 1, 0, tzinfo=UTC)
        url = _signed("20260819T010000Z", "259200")
        self.assertEqual(
            received + timedelta(days=3),
            estimated_link_expiry(received, url, retention=timedelta(days=3)),
        )

    def test_unreadable_queries_fail_closed(self):
        received = datetime(2026, 8, 19, 1, 0, tzinfo=UTC)
        cases = {
            "versionId": UNSIGNED + "?versionId=abc",
            "case-variant names": (
                UNSIGNED + "?x-amz-date=20260819T010000Z&x-amz-expires=3600"
            ),
            "date without expires": UNSIGNED + "?X-Amz-Date=20260819T010000Z",
            "expires without date": UNSIGNED + "?X-Amz-Expires=3600",
            "duplicated date": _signed() + "&X-Amz-Date=20260819T010000Z",
            "expires 0": _signed(expires="0"),
            "expires 604801": _signed(expires="604801"),
            "ampersands only": UNSIGNED + "?&&",
            "semicolon": UNSIGNED + "?;",
            "unrelated pair": UNSIGNED + "?a=b",
        }
        for label, url in cases.items():
            with self.subTest(case=label):
                self.assertIsNone(estimated_link_expiry(received, url, retention=RETENTION))

    def test_non_printable_or_non_ascii_characters_fail_closed(self):
        received = datetime(2026, 8, 19, 1, 0, tzinfo=UTC)
        for character in ("\t", "\n", "\r", "\x00", " ", " ", "٠", "é"):
            for template in (
                UNSIGNED + "{}",
                UNSIGNED.replace("test/", "te{}st/"),
                _signed().replace("host", "ho{}st"),
            ):
                with self.subTest(character=repr(character), template=template[-20:]):
                    self.assertIsNone(
                        estimated_link_expiry(
                            received, template.format(character), retention=RETENTION
                        )
                    )

    def test_a_non_str_url_returns_none(self):
        received = datetime(2026, 8, 19, 1, 0, tzinfo=UTC)
        for value in (None, b"https://x/", 7, ["https://x/"]):
            with self.subTest(value=value):
                self.assertIsNone(estimated_link_expiry(received, value, retention=RETENTION))

    def test_overflow_returns_none(self):
        received = datetime(9999, 12, 30, tzinfo=UTC)
        self.assertIsNone(estimated_link_expiry(received, UNSIGNED, retention=RETENTION))
        near_minimum = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=10)))
        self.assertIsNone(estimated_link_expiry(near_minimum, UNSIGNED, retention=RETENTION))

    def test_contract_violations_raise_value_error(self):
        aware = datetime(2026, 8, 19, tzinfo=UTC)
        with self.assertRaises(ValueError):
            estimated_link_expiry(datetime(2026, 8, 19), UNSIGNED, retention=RETENTION)
        for retention in (timedelta(0), timedelta(days=-1), 7, 604800.0, None):
            with self.subTest(retention=retention):
                with self.assertRaises(ValueError):
                    estimated_link_expiry(aware, UNSIGNED, retention=retention)


class PresignedExpiryTest(unittest.TestCase):
    def test_returns_signed_time_plus_expires(self):
        self.assertEqual(
            datetime(2026, 8, 26, 1, 23, 45, tzinfo=UTC),
            presigned_expiry(_signed("20260819T012345Z", "604800")),
        )

    def test_parameter_order_and_fragment_do_not_change_the_result(self):
        expected = datetime(2026, 8, 26, 1, 23, 45, tzinfo=UTC)
        parameters = [
            "X-Amz-Algorithm=AWS4-HMAC-SHA256",
            "X-Amz-Date=20260819T012345Z",
            "X-Amz-Expires=604800",
            "X-Amz-SignedHeaders=host",
            f"X-Amz-Signature={SIGNATURE}",
        ]
        for rotation in range(len(parameters)):
            ordered = parameters[rotation:] + parameters[:rotation]
            with self.subTest(rotation=rotation):
                url = UNSIGNED + "?" + "&".join(ordered)
                self.assertEqual(expected, presigned_expiry(url))
                self.assertEqual(expected, presigned_expiry(url + "#X-Amz-Expires=1"))
        self.assertEqual(
            expected, presigned_expiry(UNSIGNED + "?" + "&".join(reversed(parameters)))
        )

    def test_missing_empty_or_duplicated_parameters_return_none(self):
        date = "X-Amz-Date=20260819T012345Z"
        expires = "X-Amz-Expires=3600"
        cases = {
            "no query": UNSIGNED,
            "date only": f"{UNSIGNED}?{date}",
            "expires only": f"{UNSIGNED}?{expires}",
            "empty date": f"{UNSIGNED}?X-Amz-Date=&{expires}",
            "empty expires": f"{UNSIGNED}?{date}&X-Amz-Expires=",
            "bare date name": f"{UNSIGNED}?X-Amz-Date&{expires}",
            "duplicated date": f"{UNSIGNED}?{date}&{date}&{expires}",
            "duplicated expires": f"{UNSIGNED}?{date}&{expires}&{expires}",
            "case-variant names alone": (
                f"{UNSIGNED}?x-amz-date=20260819T012345Z&x-amz-expires=3600"
            ),
        }
        for label, url in cases.items():
            with self.subTest(case=label):
                self.assertIsNone(presigned_expiry(url))

    def test_malformed_expires_values_return_none(self):
        for value in (
            "0",
            "604801",
            "+3600",
            "-3600",
            "3600.0",
            "%203600",
            "0003600",
            "1234567",
            "٣٦٠٠",
            "３６００",
            "²",
        ):
            with self.subTest(value=value):
                self.assertIsNone(presigned_expiry(_signed(expires=value)))

    def test_accepted_expires_values(self):
        base = datetime(2026, 8, 19, 1, 23, 45, tzinfo=UTC)
        for value, seconds in (("1", 1), ("604800", 604800), ("003600", 3600)):
            with self.subTest(value=value):
                self.assertEqual(
                    base + timedelta(seconds=seconds),
                    presigned_expiry(_signed("20260819T012345Z", value)),
                )
        self.assertEqual(MAX_PRESIGNED_EXPIRES_SECONDS, 604800)

    def test_impossible_dates_return_none(self):
        for date in (
            "20260230T000000Z",
            "20260229T000000Z",
            "20261301T000000Z",
            "20260800T000000Z",
            "20260819T240000Z",
            "20260819T006000Z",
            "20260819T000060Z",
            "20260819T000061Z",
            "00000819T000000Z",
            "20260819T012345z",
            "20260819 012345Z",
            "20260819T01234Z",
            "2026081T0123456Z",
            "99991231T235959Z",
        ):
            with self.subTest(date=date):
                self.assertIsNone(presigned_expiry(_signed(date, "604800")))

    def test_a_real_leap_day_is_accepted(self):
        self.assertEqual(
            datetime(2028, 2, 29, 0, 0, 1, tzinfo=UTC),
            presigned_expiry(_signed("20280229T000000Z", "1")),
        )

    def test_non_printable_ascii_returns_none(self):
        for character in ("\t", "\n", "\r", "\x00", " ", "\x7f", " ", "٠"):
            with self.subTest(character=repr(character)):
                self.assertIsNone(presigned_expiry(_signed() + character))
                self.assertIsNone(
                    presigned_expiry(_signed().replace("X-Amz-Date", f"X-Amz-D{character}ate"))
                )

    def test_non_str_returns_none(self):
        for value in (None, b"x", 0, ["x"]):
            with self.subTest(value=value):
                self.assertIsNone(presigned_expiry(value))


class LinkDownloadableBoundaryTest(unittest.TestCase):
    REFERENCE = datetime(2026, 11, 2, 5, 0, tzinfo=UTC)
    MARGIN = timedelta(hours=1)

    def _downloadable(self, received: datetime, *, margin=None) -> bool:
        estimate = estimated_link_expiry(received, UNSIGNED, retention=RETENTION)
        return link_is_downloadable(
            estimate,
            reference_time=self.REFERENCE,
            margin=self.MARGIN if margin is None else margin,
        )

    def test_exactly_at_the_boundary_is_downloadable(self):
        boundary = self.REFERENCE + self.MARGIN - RETENTION
        self.assertTrue(self._downloadable(boundary))

    def test_one_microsecond_earlier_is_not(self):
        boundary = self.REFERENCE + self.MARGIN - RETENTION
        self.assertFalse(self._downloadable(boundary - timedelta(microseconds=1)))

    def test_one_microsecond_later_is_downloadable(self):
        boundary = self.REFERENCE + self.MARGIN - RETENTION
        self.assertTrue(self._downloadable(boundary + timedelta(microseconds=1)))

    def test_margin_zero_at_equality_is_downloadable(self):
        boundary = self.REFERENCE - RETENTION
        self.assertTrue(self._downloadable(boundary, margin=timedelta(0)))
        self.assertFalse(
            self._downloadable(boundary - timedelta(microseconds=1), margin=timedelta(0))
        )

    def test_none_is_never_downloadable(self):
        self.assertFalse(
            link_is_downloadable(None, reference_time=self.REFERENCE, margin=self.MARGIN)
        )

    def test_naive_datetimes_raise_value_error(self):
        aware = self.REFERENCE
        naive = datetime(2026, 11, 2, 5, 0)
        with self.assertRaises(ValueError):
            link_is_downloadable(naive, reference_time=aware, margin=self.MARGIN)
        with self.assertRaises(ValueError):
            link_is_downloadable(aware, reference_time=naive, margin=self.MARGIN)


if __name__ == "__main__":
    unittest.main()
