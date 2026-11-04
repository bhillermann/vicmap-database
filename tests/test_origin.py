"""Regressions for the pure authenticated-origin policy module."""

from __future__ import annotations

import inspect
import unittest
from datetime import timedelta
from email.message import EmailMessage

from vicmap_acquire.candidates import CandidatePolicy
from vicmap_acquire.inventory import InventoryPolicy
from vicmap_acquire import origin as origin_module
from vicmap_acquire.origin import (
    DEFAULT_TRUSTED_AUTHSERV_IDS,
    OriginPolicy,
    OriginUnauthenticated,
    authentication_results_pass,
    parse_authentication_results,
    parse_authentication_results_entries,
    parse_authentication_results_field,
    verify_authenticated_origin,
)


SENDER = "noreply@datashare.maps.vic.gov.au"
AUTH_RESULTS_PASS = (
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)

# D-106 real header shapes (06-01-SUMMARY "Origin finding"); IPs are RFC 5737.
_LEGACY_BODY = (
    "spf=pass (sender IP is 192.0.2.10) smtp.mailfrom=datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
TRUSTED_REAL_SHAPE = "mx.microsoft.com 1; " + _LEGACY_BODY
LEGACY_REAL_SHAPE = _LEGACY_BODY
BESTGUESS_LEGACY = _LEGACY_BODY.replace("dmarc=pass", "dmarc=bestguesspass")

# D-112: the two shapes Exchange Online stamped on genuine DataShare mail four
# seconds apart on 2026-11-04 (~01:36Z), verbatim apart from the RFC 5737 IP.
# The legacy one was rejected by the old D-111 cutoff; both must now pass.
LIVE_2026_11_04_LEGACY = (
    "spf=pass (sender IP is 192.0.2.1) smtp.mailfrom=em418246.datashare.maps.vic.gov.au; "
    "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)
LIVE_2026_11_04_TRUSTED = "mx.microsoft.com 1; " + LIVE_2026_11_04_LEGACY

FROM_DOMAIN = "datashare.maps.vic.gov.au"
REQUIRED = ("dkim", "dmarc", "compauth")
TRUSTED = ("mx.microsoft.com",)


def _passes(*values: str, trusted: tuple[str, ...] = TRUSTED) -> bool:
    return authentication_results_pass(
        tuple(values),
        from_domain=FROM_DOMAIN,
        required_authentication_results=REQUIRED,
        trusted_authserv_ids=trusted,
    )


def _passes_with(values, **kwargs) -> bool:
    return authentication_results_pass(values, **kwargs)


def _verify(mime_content, sender, policy) -> str:
    return verify_authenticated_origin(mime_content, sender, policy)


def _policy(**overrides) -> OriginPolicy:
    arguments = {
        "allowed_senders": (SENDER,),
        "required_authentication_results": ("dkim", "dmarc", "compauth"),
    }
    arguments.update(overrides)
    return OriginPolicy(**arguments)


def _mime(*, from_header: str = SENDER, auth_results: str | tuple[str, ...] | None = AUTH_RESULTS_PASS) -> bytes:
    message = EmailMessage()
    message["From"] = from_header
    message["To"] = "automations@vegetationlink.com.au"
    message["Subject"] = "Your DataShare Order OK0VUZ is ready to download"
    if auth_results is None:
        pass
    elif isinstance(auth_results, tuple):
        for value in auth_results:
            message["Authentication-Results"] = value
    else:
        message["Authentication-Results"] = auth_results
    message.set_content("See the archive link.")
    return message.as_bytes()


def _auth_header(
    *,
    spf: str = "pass",
    dkim: str = "pass",
    dmarc: str = "pass",
    compauth: str = "pass",
    header_d: str = "maps.vic.gov.au",
    header_from: str = "datashare.maps.vic.gov.au",
) -> str:
    return (
        f"spf={spf} smtp.mailfrom=maps.vic.gov.au;"
        f"dkim={dkim} (signature was verified) header.d={header_d};"
        f"dmarc={dmarc} action=none header.from={header_from};"
        f"compauth={compauth} reason=100"
    )


class ParseAuthenticationResultsTest(unittest.TestCase):
    def test_verdicts_and_properties_are_extracted_with_comments_discarded(self):
        verdicts, properties = parse_authentication_results(AUTH_RESULTS_PASS)

        self.assertEqual(
            {"spf": "pass", "dkim": "pass", "dmarc": "pass", "compauth": "pass"},
            verdicts,
        )
        self.assertEqual("maps.vic.gov.au", properties["header.d"])
        self.assertEqual("datashare.maps.vic.gov.au", properties["header.from"])


class VerifyAuthenticatedOriginTest(unittest.TestCase):
    def test_passing_dkim_dmarc_compauth_returns_the_authenticated_from_address(self):
        address = _verify(_mime(), SENDER, _policy())

        self.assertEqual(SENDER, address)

    def test_from_address_not_in_allowlist_is_rejected(self):
        with self.assertRaises(OriginUnauthenticated) as caught:
            _verify(
                _mime(from_header="noreply@attacker.example"),
                "noreply@attacker.example",
                _policy(),
            )

        self.assertEqual("origin_unauthenticated", caught.exception.code)

    def test_metadata_sender_disagreement_is_rejected(self):
        with self.assertRaises(OriginUnauthenticated):
            _verify(_mime(), "someone-else@example.test", _policy())

    def test_missing_authentication_results_header_is_rejected(self):
        with self.assertRaises(OriginUnauthenticated):
            _verify(
                _mime(auth_results=None), SENDER, _policy()
            )

    def test_failing_required_verdict_is_rejected(self):
        failing = (
            "spf=pass smtp.mailfrom=maps.vic.gov.au;"
            "dkim=fail (signature verification failed) header.d=maps.vic.gov.au;"
            "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
            "compauth=pass reason=100"
        )
        with self.assertRaises(OriginUnauthenticated):
            _verify(_mime(auth_results=failing), SENDER, _policy())


class HardenedOriginParserTest(unittest.TestCase):
    def test_empty_whitespace_and_unterminated_comment_headers_are_rejected(self):
        for auth_results in ("", "   ", "dkim=pass (unterminated comment"):
            with self.subTest(auth_results=auth_results):
                with self.assertRaises(OriginUnauthenticated):
                    _verify(
                        _mime(auth_results=auth_results), SENDER, _policy()
                    )

    def test_required_method_absent_from_header_is_rejected(self):
        header = (
            "spf=pass smtp.mailfrom=maps.vic.gov.au;"
            "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
            "dmarc=pass action=none header.from=datashare.maps.vic.gov.au"
        )
        with self.assertRaises(OriginUnauthenticated):
            _verify(_mime(auth_results=header), SENDER, _policy())

    def test_non_pass_verdicts_are_all_rejected(self):
        for verdict in (
            "fail",
            "none",
            "neutral",
            "temperror",
            "permerror",
            "softfail",
            "bestguesspass",
        ):
            with self.subTest(verdict=verdict):
                header = _auth_header(dkim=verdict)
                with self.assertRaises(OriginUnauthenticated):
                    _verify(
                        _mime(auth_results=header), SENDER, _policy()
                    )

    def test_sibling_domain_sharing_a_suffix_is_rejected_but_true_parent_is_accepted(self):
        header = _auth_header(header_d="evilmaps.vic.gov.au")
        with self.assertRaises(OriginUnauthenticated):
            _verify(_mime(auth_results=header), SENDER, _policy())

        accepted_header = _auth_header(header_d="maps.vic.gov.au")
        address = _verify(
            _mime(auth_results=accepted_header), SENDER, _policy()
        )
        self.assertEqual(SENDER, address)

    def test_header_from_disagreeing_with_from_domain_is_rejected(self):
        header = _auth_header(header_from="attacker.example")
        with self.assertRaises(OriginUnauthenticated):
            _verify(_mime(auth_results=header), SENDER, _policy())

    def test_dmarc_header_from_absent_entirely_is_rejected(self):
        # Unlike the mismatched-value case above, this DMARC part carries
        # no header.from property at all -- absence must fail the same
        # closed path as a mismatch, not be skipped as "nothing to check".
        header = (
            "spf=pass smtp.mailfrom=maps.vic.gov.au;"
            "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
            "dmarc=pass action=none;"
            "compauth=pass reason=100"
        )
        with self.assertRaises(OriginUnauthenticated) as caught:
            _verify(_mime(auth_results=header), SENDER, _policy())
        self.assertEqual("origin_unauthenticated", caught.exception.code)

    def test_dmarc_header_from_blank_or_whitespace_only_is_rejected(self):
        # The tokenizer splits each Authentication-Results segment on
        # whitespace before a token's value is ever inspected, so a value
        # consisting purely of whitespace can never survive as non-empty
        # token content -- it always resolves to the same reachable empty
        # string as a quoted-empty value. Both spellings below exercise
        # that same "blank" outcome through the two ways it is reachable:
        # an explicit empty quoted value, and a bare trailing "=" with
        # nothing after it.
        blank_headers = (
            _auth_header(header_from='""'),
            (
                "spf=pass smtp.mailfrom=maps.vic.gov.au;"
                "dkim=pass header.d=maps.vic.gov.au;"
                "dmarc=pass action=none header.from=;"
                "compauth=pass reason=100"
            ),
        )
        for header in blank_headers:
            with self.subTest(header=header):
                with self.assertRaises(OriginUnauthenticated) as caught:
                    _verify(
                        _mime(auth_results=header), SENDER, _policy()
                    )
                self.assertEqual("origin_unauthenticated", caught.exception.code)

    def test_dmarc_header_from_unparseable_as_a_domain_is_rejected(self):
        header = _auth_header(header_from="not_a_domain###")
        with self.assertRaises(OriginUnauthenticated) as caught:
            _verify(_mime(auth_results=header), SENDER, _policy())
        self.assertEqual("origin_unauthenticated", caught.exception.code)

    def test_dmarc_header_from_present_and_aligned_is_still_accepted(self):
        # The real, live-observed verdict/property shape: dkim=pass,
        # dmarc=pass, compauth=pass with header.d and header.from both
        # naming the sending subdomain. The fix must not reject real mail.
        header = _auth_header(
            header_d="datashare.maps.vic.gov.au",
            header_from="datashare.maps.vic.gov.au",
        )
        address = _verify(
            _mime(auth_results=header), SENDER, _policy()
        )
        self.assertEqual(SENDER, address)

    def test_from_header_cardinality_violations_are_rejected(self):
        subject = "Subject: Your DataShare Order OK0VUZ is ready to download\r\n"
        auth = f"Authentication-Results: {AUTH_RESULTS_PASS}\r\n"
        to_header = "To: automations@vegetationlink.com.au\r\n"

        two_from = (
            f"From: {SENDER}\r\nFrom: {SENDER}\r\n{to_header}{subject}{auth}\r\nbody\r\n"
        ).encode()
        zero_from = (f"{to_header}{subject}{auth}\r\nbody\r\n").encode()
        two_addresses = (
            f"From: {SENDER}, other@datashare.maps.vic.gov.au\r\n"
            f"{to_header}{subject}{auth}\r\nbody\r\n"
        ).encode()

        for mime_content in (two_from, zero_from, two_addresses):
            with self.subTest(mime_content=mime_content[:40]):
                with self.assertRaises(OriginUnauthenticated):
                    _verify(mime_content, SENDER, _policy())

    def test_non_bytes_empty_and_unparseable_mime_content_is_rejected(self):
        for mime_content in (None, "not-bytes", b"", 12345):
            with self.subTest(mime_content=mime_content):
                with self.assertRaises(OriginUnauthenticated):
                    _verify(mime_content, SENDER, _policy())

    def test_verdict_and_property_comparison_is_casefolded(self):
        header = (
            "SPF=Pass smtp.mailfrom=maps.vic.gov.au;"
            "DKIM=Pass (signature was verified) header.D=Maps.Vic.Gov.AU;"
            "DMARC=Pass action=none header.From=Datashare.Maps.Vic.Gov.AU;"
            "COMPAUTH=Pass reason=100"
        )
        address = _verify(
            _mime(auth_results=header), SENDER, _policy()
        )
        self.assertEqual(SENDER, address)

    def test_no_raised_error_leaks_seeded_private_mime_content(self):
        message = EmailMessage()
        message["From"] = "noreply@attacker.example"
        message["To"] = "automations@vegetationlink.com.au"
        message["Subject"] = "private-seeded-subject-marker"
        message["Message-ID"] = "<private-seeded-message-id-marker@example.test>"
        message.set_content("private-seeded-body-marker")
        mime_content = message.as_bytes()

        with self.assertRaises(OriginUnauthenticated) as caught:
            _verify(mime_content, SENDER, _policy())

        for marker in (
            "private-seeded-subject-marker",
            "private-seeded-message-id-marker",
            "private-seeded-body-marker",
            "attacker.example",
        ):
            self.assertNotIn(marker, str(caught.exception))
            self.assertNotIn(marker, repr(caught.exception))


class AuthservIdRegressionTest(unittest.TestCase):
    """D-106: the RFC 8601 authserv-id prefix Exchange Online adds since 2026-09-23."""

    def test_real_trusted_shape_authenticates_the_allowlisted_sender(self):
        self.assertTrue(_passes(TRUSTED_REAL_SHAPE))
        address = _verify(
            _mime(auth_results=TRUSTED_REAL_SHAPE), SENDER, _policy()
        )
        self.assertEqual(SENDER, address)

    def test_legacy_shapes_still_authenticate(self):
        self.assertTrue(_passes(LEGACY_REAL_SHAPE))
        self.assertTrue(
            _passes_with(
                (_auth_header(header_d=FROM_DOMAIN, header_from=FROM_DOMAIN),),
                from_domain=FROM_DOMAIN,
                required_authentication_results=REQUIRED,
                trusted_authserv_ids=TRUSTED,
            )
        )
        address = _verify(
            _mime(auth_results=AUTH_RESULTS_PASS), SENDER, _policy()
        )
        self.assertEqual(SENDER, address)

    def test_bestguesspass_fails_in_both_shapes(self):
        self.assertFalse(_passes(BESTGUESS_LEGACY))
        self.assertFalse(
            _passes(TRUSTED_REAL_SHAPE.replace("dmarc=pass", "dmarc=bestguesspass"))
        )
        with self.assertRaises(OriginUnauthenticated):
            _verify(
                _mime(auth_results=BESTGUESS_LEGACY), SENDER, _policy()
            )

    def test_first_segment_forms_that_pass(self):
        body = TRUSTED_REAL_SHAPE.split("; ", 1)[1]
        for prefix in (
            "MX.Microsoft.COM 1; ",
            "mx.microsoft.com; ",
            "mx.microsoft.com (comment) 1; ",
            "mx.microsoft.com\t1; ",
        ):
            with self.subTest(prefix=prefix):
                self.assertTrue(_passes(prefix + body))

    def test_first_segment_forms_that_fail(self):
        body = TRUSTED_REAL_SHAPE.split("; ", 1)[1]
        for prefix in (
            "mx.microsoft.com 2; ",
            "mx.microsoft.com 01; ",
            "mx.microsoft.com 1.0; ",
            "mx.microsoft.com x; ",
            "mx.microsoft.com \u0661; ",
            "mx.microsoft.com 1 1; ",
            "mx.microsoft.com dkim=pass; ",
            "; ",
        ):
            with self.subTest(prefix=prefix):
                self.assertFalse(_passes(prefix + body))

    def test_untrusted_ids_fail_even_with_all_results_passing(self):
        body = TRUSTED_REAL_SHAPE.split("; ", 1)[1]
        for prefix in (
            "evil.example 1; ",
            "mx.microsoft.com.evil.example 1; ",
            "mx.microsoft.co 1; ",
            "mx.microsoft.com. 1; ",
            '"mx.microsoft.com" 1; ',
        ):
            with self.subTest(prefix=prefix):
                self.assertFalse(_passes(prefix + body))
                with self.assertRaises(OriginUnauthenticated):
                    _verify(
                        _mime(auth_results=prefix + body), SENDER, _policy()
                    )

    def test_non_ascii_header_text_fails(self):
        body = TRUSTED_REAL_SHAPE.split("; ", 1)[1]
        variants = (
            "mx.microsoft.com 1; ".replace("s", "\u017f") + body,
            "mx.microsoft.com\u00a01; " + body,
            "\ufeffmx.microsoft.com 1; " + body,
            ("mx.microsoft.com 1; " + body).replace("dkim=pass", "dkim=p\u0430ss"),
            ("mx.microsoft.com 1; " + body).replace("dkim=pass", "dkim=pa\u017fs"),
            LEGACY_REAL_SHAPE.replace("dkim=pass", "dkim=pa\u017fs"),
        )
        self.assertTrue(_passes("mx.microsoft.com 1; " + body))
        for variant in variants:
            with self.subTest(variant=variant):
                self.assertFalse(_passes(variant))

    def test_header_sets(self):
        self.assertTrue(_passes(TRUSTED_REAL_SHAPE, LEGACY_REAL_SHAPE))
        failing = TRUSTED_REAL_SHAPE.replace("dkim=pass", "dkim=fail")
        self.assertFalse(_passes(failing, LEGACY_REAL_SHAPE))
        self.assertFalse(_passes(LEGACY_REAL_SHAPE, failing))
        # Resolution R1: an untrusted id fails the whole set, it is not skipped.
        foreign = "evil.example 1; " + TRUSTED_REAL_SHAPE.split("; ", 1)[1]
        self.assertFalse(_passes(TRUSTED_REAL_SHAPE, foreign))
        trusted_bestguess = TRUSTED_REAL_SHAPE.replace("dmarc=pass", "dmarc=bestguesspass")
        self.assertFalse(_passes(LEGACY_REAL_SHAPE, trusted_bestguess))

    def test_empty_and_non_str_sets_fail_and_nothing_raises(self):
        self.assertFalse(_passes())
        self.assertFalse(
            _passes_with(
                (TRUSTED_REAL_SHAPE, 5),
                from_domain=FROM_DOMAIN,
                required_authentication_results=REQUIRED,
                trusted_authserv_ids=TRUSTED,
            )
        )
        for value in ("", ";", "(", ")", "=", "a b c d", "\x00", "mx.microsoft.com 1"):
            with self.subTest(value=value):
                self.assertFalse(_passes(value))

    def test_pinning_follows_the_configured_list(self):
        for trusted in (("mx.example.net",), ()):
            with self.subTest(trusted=trusted):
                self.assertFalse(_passes(TRUSTED_REAL_SHAPE, trusted=trusted))
                self.assertTrue(_passes(LEGACY_REAL_SHAPE, trusted=trusted))
        self.assertTrue(
            _passes(
                "mx.example.net 1; " + TRUSTED_REAL_SHAPE.split("; ", 1)[1],
                trusted=("mx.example.net",),
            )
        )

    def test_field_parser_reports_id_and_version(self):
        self.assertEqual(
            ("mx.microsoft.com", "1"),
            parse_authentication_results_field(TRUSTED_REAL_SHAPE)[:2],
        )
        self.assertEqual(
            (None, None), parse_authentication_results_field(LEGACY_REAL_SHAPE)[:2]
        )
        self.assertEqual(
            parse_authentication_results(TRUSTED_REAL_SHAPE),
            parse_authentication_results(LEGACY_REAL_SHAPE),
        )


class PerResultPairingTest(unittest.TestCase):
    """Review WR-03: each result keeps its own properties; no result is last-wins."""

    D = FROM_DOMAIN

    def test_reviewer_probe_inputs_fail(self):
        d = self.D
        probes = (
            # A failing dkim result masked by a later pass.
            f"mx.microsoft.com 1; dkim=fail header.d={d}; dkim=pass header.d={d}; "
            f"dmarc=pass header.from={d}; compauth=pass",
            # A failing dmarc result masked by a later pass.
            f"mx.microsoft.com 1; dkim=pass header.d={d}; dmarc=fail header.from={d}; "
            f"dmarc=pass header.from={d}; compauth=pass",
            # dkim passed for evil.com; header.d borrowed from the dmarc result.
            f"mx.microsoft.com 1; dkim=pass header.d=evil.com; "
            f"dmarc=pass header.from={d} header.d={d}; compauth=pass",
        )
        for value in probes:
            with self.subTest(value=value):
                self.assertFalse(_passes(value))
                with self.assertRaises(OriginUnauthenticated):
                    _verify(_mime(auth_results=value), SENDER, _policy())

    def test_failures_in_either_order_and_in_compauth_are_not_masked(self):
        d = self.D
        for value in (
            f"mx.microsoft.com 1; dkim=pass header.d={d}; dkim=fail header.d={d}; "
            f"dmarc=pass header.from={d}; compauth=pass",
            f"mx.microsoft.com 1; dkim=pass header.d={d}; dmarc=pass header.from={d}; "
            "compauth=fail reason=000; compauth=pass reason=100",
            f"mx.microsoft.com 1; dkim=pass header.d={d}; dkim=pass header.d=evil.com; "
            f"dmarc=pass header.from={d}; compauth=pass",
        ):
            with self.subTest(value=value):
                self.assertFalse(_passes(value))

    def test_a_property_outside_its_result_or_named_twice_does_not_count(self):
        d = self.D
        for value in (
            # header.from only in the dkim result, none in the dmarc result.
            f"mx.microsoft.com 1; dkim=pass header.d={d} header.from={d}; "
            "dmarc=pass action=none; compauth=pass",
            # header.d only in a segment with no recognised method.
            f"mx.microsoft.com 1; dkim=pass; x-note=1 header.d={d}; "
            f"dmarc=pass header.from={d}; compauth=pass",
            # The same property twice in one result, in either order.
            f"mx.microsoft.com 1; dkim=pass header.d=evil.com header.d={d}; "
            f"dmarc=pass header.from={d}; compauth=pass",
            f"mx.microsoft.com 1; dkim=pass header.d={d} header.d=evil.com; "
            f"dmarc=pass header.from={d}; compauth=pass",
        ):
            with self.subTest(value=value):
                self.assertFalse(_passes(value))

    def test_repeated_results_that_all_pass_and_align_still_pass(self):
        d = self.D
        value = (
            f"mx.microsoft.com 1; dkim=pass header.d={d}; dkim=pass header.d=maps.vic.gov.au; "
            f"dmarc=pass header.from={d}; compauth=pass"
        )
        self.assertTrue(_passes(value))
        self.assertTrue(_passes(TRUSTED_REAL_SHAPE))

    def test_entries_parser_keeps_every_result_with_its_own_properties(self):
        d = self.D
        _, _, results = parse_authentication_results_entries(
            f"mx.microsoft.com 1; dkim=fail header.d=evil.com; dkim=pass header.d={d}; "
            f"dmarc=pass header.from={d}"
        )
        self.assertEqual(
            (
                ("dkim", "fail", {"header.d": "evil.com"}),
                ("dkim", "pass", {"header.d": d}),
                ("dmarc", "pass", {"header.from": d}),
            ),
            results,
        )


class OneMethodPerSegmentTest(unittest.TestCase):
    """Review iteration 2 WR-01: a second method in one segment is refused."""

    D = FROM_DOMAIN
    PROBES = (
        # dkim=fail after a passing dkim result, with no ';' before it.
        "mx.microsoft.com 1; spf=pass smtp.mailfrom=maps.vic.gov.au; "
        "dkim=pass header.d=maps.vic.gov.au dkim=fail; "
        f"dmarc=pass action=none header.from={FROM_DOMAIN}; compauth=pass reason=100",
        # dmarc=fail straight after dmarc=pass in the same segment.
        "mx.microsoft.com 1; spf=pass smtp.mailfrom=maps.vic.gov.au; "
        "dkim=pass header.d=maps.vic.gov.au; "
        f"dmarc=pass dmarc=fail action=none header.from={FROM_DOMAIN}; "
        "compauth=pass reason=100",
        # compauth=fail hidden inside the spf result.
        "mx.microsoft.com 1; spf=pass smtp.mailfrom=maps.vic.gov.au compauth=fail; "
        "dkim=pass header.d=maps.vic.gov.au; "
        f"dmarc=pass action=none header.from={FROM_DOMAIN}; compauth=pass reason=100",
    )

    def test_reviewer_probe_inputs_fail(self):
        for value in self.PROBES:
            with self.subTest(value=value):
                self.assertFalse(_passes(value))
                self.assertFalse(
                    _passes_with(
                        (value,),
                        from_domain=FROM_DOMAIN,
                        required_authentication_results=("dkim", "dmarc"),
                        trusted_authserv_ids=TRUSTED,
                    )
                )
                with self.assertRaises(OriginUnauthenticated):
                    _verify(_mime(auth_results=value), SENDER, _policy())

    def test_the_probes_differ_from_a_passing_header_only_by_the_extra_method(self):
        for value, extra in zip(self.PROBES, (" dkim=fail", " dmarc=fail", " compauth=fail")):
            with self.subTest(extra=extra):
                self.assertTrue(_passes(value.replace(extra, "", 1)))

    def test_two_methods_in_either_order_or_both_passing_still_fail(self):
        d = self.D
        for segment in (
            f"dkim=fail dkim=pass header.d={d}",
            f"dkim=pass dkim=pass header.d={d}",
            f"spf=pass dkim=pass header.d={d}",
            f"dkim=pass header.d={d} arc=pass",
        ):
            with self.subTest(segment=segment):
                value = (
                    f"mx.microsoft.com 1; {segment}; "
                    f"dmarc=pass header.from={d}; compauth=pass"
                )
                self.assertFalse(_passes(value))

    def test_the_entries_parser_raises_on_a_segment_naming_two_methods(self):
        with self.assertRaises(ValueError):
            parse_authentication_results_entries(
                f"mx.microsoft.com 1; dkim=pass header.d={self.D} dkim=fail"
            )
        with self.assertRaises(ValueError):
            parse_authentication_results_entries("spf=pass compauth=fail")

    def test_one_method_per_segment_including_exchanges_real_shape_still_passes(self):
        self.assertTrue(_passes(TRUSTED_REAL_SHAPE))
        self.assertTrue(_passes(LEGACY_REAL_SHAPE))


class LegacyShapeAcceptedTest(unittest.TestCase):
    """D-112 (supersedes D-110/D-111): the legacy shape counts on any date."""

    def test_the_live_2026_11_04_legacy_shape_passes(self):
        # Regression: this exact header was rejected by the D-111 cutoff.
        self.assertTrue(_passes(LIVE_2026_11_04_LEGACY))
        self.assertEqual(
            (None, None), parse_authentication_results_field(LIVE_2026_11_04_LEGACY)[:2]
        )
        self.assertEqual(
            SENDER, _verify(_mime(auth_results=LIVE_2026_11_04_LEGACY), SENDER, _policy())
        )
        self.assertEqual(
            SENDER,
            _verify(_raw_mime(LIVE_2026_11_04_LEGACY.encode("ascii")), SENDER, _policy()),
        )

    def test_the_live_trusted_shape_from_four_seconds_earlier_passes(self):
        self.assertTrue(_passes(LIVE_2026_11_04_TRUSTED))
        self.assertEqual(
            SENDER, _verify(_mime(auth_results=LIVE_2026_11_04_TRUSTED), SENDER, _policy())
        )

    def test_a_legacy_header_beside_a_trusted_one_passes_in_either_order(self):
        for values in (
            (TRUSTED_REAL_SHAPE, LEGACY_REAL_SHAPE),
            (LEGACY_REAL_SHAPE, TRUSTED_REAL_SHAPE),
            (LIVE_2026_11_04_TRUSTED, LIVE_2026_11_04_LEGACY),
        ):
            with self.subTest(values=values):
                self.assertTrue(_passes(*values))
                self.assertEqual(
                    SENDER, _verify(_mime(auth_results=values), SENDER, _policy())
                )

    def test_every_header_must_still_pass_beside_a_legacy_one(self):
        # A passing forged legacy header cannot rescue a failing Exchange
        # header, and a failing legacy one fails a passing trusted one.
        for values in (
            (LIVE_2026_11_04_LEGACY, LIVE_2026_11_04_TRUSTED.replace("dkim=pass", "dkim=fail")),
            (LIVE_2026_11_04_TRUSTED, LIVE_2026_11_04_LEGACY.replace("dkim=pass", "dkim=fail")),
            (LIVE_2026_11_04_LEGACY, "evil.example 1; " + LIVE_2026_11_04_LEGACY),
            (LIVE_2026_11_04_TRUSTED, BESTGUESS_LEGACY),
        ):
            with self.subTest(values=values):
                self.assertFalse(_passes(*values))
                with self.assertRaises(OriginUnauthenticated):
                    _verify(_mime(auth_results=values), SENDER, _policy())

    def test_r1_an_untrusted_authserv_id_still_fails_closed(self):
        for value in (
            "evil.example 1; " + LIVE_2026_11_04_LEGACY,
            "mx.microsoft.com.evil.example 1; " + LIVE_2026_11_04_LEGACY,
        ):
            with self.subTest(value=value):
                self.assertFalse(_passes(value))
                with self.assertRaises(OriginUnauthenticated):
                    _verify(_mime(auth_results=value), SENDER, _policy())

    def test_a_legacy_header_must_still_pass_and_align_on_its_own_terms(self):
        for value in (
            LIVE_2026_11_04_LEGACY.replace("dmarc=pass", "dmarc=bestguesspass"),
            LIVE_2026_11_04_LEGACY.replace("compauth=pass", "compauth=fail"),
            LIVE_2026_11_04_LEGACY.replace(
                "header.d=datashare.maps.vic.gov.au", "header.d=evil.example"
            ),
            LIVE_2026_11_04_LEGACY.replace(
                "header.from=datashare.maps.vic.gov.au", "header.from=evil.example"
            ),
            LIVE_2026_11_04_LEGACY.replace("dkim=pass", "dkim=pass dkim=fail"),
        ):
            with self.subTest(value=value):
                self.assertFalse(_passes(value))

    def test_the_verdict_takes_no_received_time(self):
        # D-112: nothing about the receive date can change the verdict.
        self.assertFalse(hasattr(origin_module, "LEGACY_AUTHENTICATION_RESULTS_CUTOFF_UTC"))
        self.assertFalse(hasattr(origin_module, "_legacy_shape_allowed"))
        for function in (authentication_results_pass, verify_authenticated_origin):
            with self.subTest(function=function.__name__):
                self.assertNotIn(
                    "received_datetime_utc", inspect.signature(function).parameters
                )


def _raw_mime(*auth_values: bytes) -> bytes:
    """Build MIME bytes by hand so no header value is encoded or folded for us."""

    lines = [
        b"From: " + SENDER.encode("ascii"),
        b"To: automations@vegetationlink.com.au",
        b"Subject: Your DataShare Order OK0VUZ is ready to download",
    ]
    lines.extend(b"Authentication-Results: " + value for value in auth_values)
    return b"\r\n".join(lines) + b"\r\n\r\nSee the archive link.\r\n"


_D = FROM_DOMAIN.encode("ascii")


class RawAuthenticationResultsTest(unittest.TestCase):
    """Review WR-01: Authentication-Results is read raw, never RFC 2047-decoded."""

    def test_raw_real_shapes_still_authenticate_including_folded_lines(self):
        for value in (
            TRUSTED_REAL_SHAPE.encode("ascii"),
            LEGACY_REAL_SHAPE.encode("ascii"),
            TRUSTED_REAL_SHAPE.replace("; dkim=", ";\r\n\tdkim=").encode("ascii"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    SENDER, _verify(_raw_mime(value), SENDER, _policy())
                )

    def test_reviewer_probe_inputs_are_refused(self):
        # The probe inputs from the WR-01 review, verbatim apart from the
        # passing trusted real shape that makes each one otherwise valid.
        probes = (
            # A whole value that only passes once decoded.
            b"=?us-ascii?q?dkim=3Dpass_header.d=3D" + _D + b"=3B_dmarc=3Dpass_header.from=3D"
            + _D + b"=3B_compauth=3Dpass?=",
            # An encoded-word in header.d that decodes into a new ';' segment.
            TRUSTED_REAL_SHAPE.encode("ascii") + b"; dkim=pass header.d==?us-ascii?q?a=3Bb?=",
            # An encoded-word in a comment that closes it and adds a result.
            TRUSTED_REAL_SHAPE.encode("ascii").replace(
                b"(sender IP is 192.0.2.10)",
                b"(sender IP is =?us-ascii?q?=29=3B_dkim=3Dpass?=)",
            ),
            # An encoded-word in a reflected smtp.helo value.
            TRUSTED_REAL_SHAPE.encode("ascii")
            + b"; spf=pass smtp.helo= =?us-ascii?q?a=3B_dmarc=3Dpass?=",
        )
        for value in probes:
            with self.subTest(value=value):
                with self.assertRaises(OriginUnauthenticated):
                    _verify(_raw_mime(value), SENDER, _policy())

    def test_reflected_header_from_cannot_inject_passing_results(self):
        # Decoded, this value would read "... dmarc=fail header.from=evil.example;
        # dkim=pass header.d=<D>; dmarc=pass header.from=<D>; compauth=pass".
        injected = (
            b"mx.microsoft.com 1; spf=pass smtp.mailfrom=evil.example;"
            b" dkim=fail header.d=evil.example;"
            b" dmarc=fail action=none header.from==?us-ascii?q?evil.example=3B_dkim=3Dpass"
            b"_header.d=3D" + _D + b"=3B_dmarc=3Dpass_header.from=3D" + _D + b"?=;"
            b" compauth=pass reason=100"
        )
        for required in (("dkim", "dmarc", "compauth"), ("dkim", "dmarc")):
            with self.subTest(required=required):
                with self.assertRaises(OriginUnauthenticated):
                    _verify(
                        _raw_mime(injected),
                        SENDER,
                        _policy(required_authentication_results=required),
                    )

    def test_non_ascii_raw_bytes_are_refused(self):
        value = TRUSTED_REAL_SHAPE.encode("ascii").replace(
            b"signature was verified", b"signature was v\xc3\xa9rified"
        )
        with self.assertRaises(OriginUnauthenticated):
            _verify(_raw_mime(value), SENDER, _policy())


class TrustedAuthservPolicyTest(unittest.TestCase):
    def test_every_policy_defaults_to_the_closed_trusted_list(self):
        self.assertEqual(("mx.microsoft.com",), DEFAULT_TRUSTED_AUTHSERV_IDS)
        origin = OriginPolicy(
            allowed_senders=(SENDER,),
            required_authentication_results=REQUIRED,
        )
        candidate = CandidatePolicy(allowed_senders=(SENDER,), allowed_order_ids=())
        inventory = InventoryPolicy(
            allowed_senders=(SENDER,),
            required_authentication_results=REQUIRED,
            allow_order_id_mismatch=False,
            expiry_margin=timedelta(0),
            link_retention=timedelta(days=7),
            allowed_hosts=("s3.ap-southeast-2.amazonaws.com",),
            allowed_url_prefixes=(
                "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/",
            ),
        )
        for policy in (origin, candidate, inventory):
            with self.subTest(policy=type(policy).__name__):
                self.assertEqual(
                    DEFAULT_TRUSTED_AUTHSERV_IDS, policy.trusted_authserv_ids
                )

    def test_origin_policy_pins_the_id_in__verify(self):
        mime = _mime(auth_results=TRUSTED_REAL_SHAPE)
        self.assertEqual(SENDER, _verify(mime, SENDER, _policy()))
        for trusted in (("mx.example.net",), ()):
            with self.subTest(trusted=trusted):
                with self.assertRaises(OriginUnauthenticated):
                    _verify(
                        mime, SENDER, _policy(trusted_authserv_ids=trusted)
                    )
        legacy_mime = _mime(auth_results=LEGACY_REAL_SHAPE)
        self.assertEqual(
            SENDER,
            _verify(
                legacy_mime, SENDER, _policy(trusted_authserv_ids=("mx.example.net",))
            ),
        )

    def test_injected_trusted_header_cannot_rescue_a_failing_legacy_one(self):
        failing_legacy = BESTGUESS_LEGACY
        with self.assertRaises(OriginUnauthenticated):
            _verify(
                _mime(auth_results=(failing_legacy, TRUSTED_REAL_SHAPE)),
                SENDER,
                _policy(),
            )


if __name__ == "__main__":
    unittest.main()
