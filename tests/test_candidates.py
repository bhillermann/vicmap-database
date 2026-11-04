from __future__ import annotations

import itertools
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import quote

from vicmap_acquire.candidates import (
    Candidate,
    CandidateAmbiguous,
    CandidateError,
    CandidateNone,
    _extract_html_urls,
    recognize_candidate,
    select_candidate,
)
from vicmap_acquire.graph import MessageMetadata
from vicmap_acquire.origin import OriginUnauthenticated


SENDER = "noreply@datashare.maps.vic.gov.au"
READY = "Your DataShare Order {order_id} is ready to download"
BASE_URL = "https://s3.ap-southeast-2.amazonaws.com/private/{filename}"
AUTH_RESULTS_PASS = (
    "spf=pass smtp.mailfrom=maps.vic.gov.au;"
    "dkim=pass (signature was verified) header.d=maps.vic.gov.au;"
    "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
    "compauth=pass reason=100"
)


def _metadata(
    *,
    sender: str = SENDER,
    order_id: str = "OK0VUZ",
    subject: str | None = None,
) -> MessageMetadata:
    return MessageMetadata(
        graph_message_id="opaque-candidate-id",
        received_datetime_utc=datetime(2026, 9, 7, 1, 2, 3, tzinfo=timezone.utc),
        sender=sender,
        subject=subject if subject is not None else READY.format(order_id=order_id),
    )


def _url(filename: str = "Order_OK0VUZ.zip") -> str:
    return BASE_URL.format(filename=filename)


def _bare_email_head() -> str:
    """Realistic transactional-email `<head>` using bare (unclosed) void

    elements, matching the markup shape traced against the live Vicmap
    DataShare ready message: several bare `<meta>` tags, several bare
    `<link>` tags, and an interior `<style>` block that opens and closes.
    """

    return (
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="X-UA-Compatible" content="IE=edge">'
        '<meta name="format-detection" content="telephone=no">'
        '<link rel="stylesheet" href="https://example.invalid/reset.css">'
        '<link rel="stylesheet" href="https://example.invalid/base.css">'
        '<link rel="preconnect" href="https://example.invalid">'
        "<style>body { margin: 0; }</style>"
        '<meta name="x-apple-disable-message-reformatting">'
        "</head>"
    )


def _mime(
    *, plain: str | None = None, html: str | None = None, auth: str = AUTH_RESULTS_PASS
) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = "automations@vegetationlink.com.au"
    message["Subject"] = READY.format(order_id="OK0VUZ")
    message["Authentication-Results"] = auth
    if plain is not None:
        message.set_content(plain)
        if html is not None:
            message.add_alternative(html, subtype="html")
    elif html is not None:
        message.set_content(html, subtype="html")
    return message.as_bytes()


def _recognize(
    metadata: MessageMetadata,
    mime_bytes: bytes,
    *,
    order_ids: tuple[str, ...] = ("OK0VUZ",),
    allow_mismatch: bool = False,
):
    return recognize_candidate(
        metadata,
        lambda: mime_bytes,
        allowed_senders=(SENDER,),
        allowed_order_ids=order_ids,
        allow_order_id_mismatch=allow_mismatch,
    )


class CandidateRecognitionTest(unittest.TestCase):
    def test_exact_sender_allows_surrounding_whitespace_and_casefolding(self):
        candidate = _recognize(
            _metadata(sender=f"  {SENDER.upper()}  "),
            _mime(plain=f"Download {_url()}"),
        )

        self.assertIsNotNone(candidate)
        self.assertEqual("OK0VUZ", candidate.order_id)

    def test_sender_near_misses_do_not_qualify_or_load_mime(self):
        near_misses = (
            f"Vicmap <{SENDER}>",
            f"prefix-{SENDER}",
            f"{SENDER}.attacker.example",
            "noreply@sub.datashare.maps.vic.gov.au",
        )
        for sender in near_misses:
            with self.subTest(sender=sender):
                loaded = []
                candidate = recognize_candidate(
                    _metadata(sender=sender),
                    lambda: loaded.append(True) or _mime(plain=f"Download {_url()}"),
                    allowed_senders=(SENDER,),
                    allowed_order_ids=("OK0VUZ",),
                )
                self.assertIsNone(candidate)
                self.assertEqual([], loaded)

    def test_each_configured_order_uses_the_whole_ready_template_case_insensitively(self):
        for order_id in ("OK0VUZ", "SECOND2"):
            with self.subTest(order_id=order_id):
                candidate = _recognize(
                    _metadata(
                        order_id=order_id,
                        subject=READY.format(order_id=order_id).swapcase(),
                    ),
                    _mime(plain=f"Download {_url(f'Order_{order_id}.zip')}"),
                    order_ids=("OK0VUZ", "SECOND2"),
                )
                self.assertEqual(order_id, candidate.order_id)

    def test_confirmation_and_subject_adjacency_do_not_qualify(self):
        subjects = (
            "Your DataShare Order OK0VUZ is confirmed",
            f"prefix {READY.format(order_id='OK0VUZ')}",
            f"{READY.format(order_id='OK0VUZ')} suffix",
            READY.format(order_id="UNCONFIGURED"),
        )
        for subject in subjects:
            with self.subTest(subject=subject):
                self.assertIsNone(
                    _recognize(
                        _metadata(subject=subject),
                        _mime(plain=f"Download {_url()}"),
                    )
                )

    def test_missing_mime_body_fails_closed_as_ambiguous(self):
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime())

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_plain_text_archive_occurrence_takes_precedence_over_html(self):
        plain_url = _url()
        html_url = _url("Order_OTHER.zip")
        candidate = _recognize(
            _metadata(),
            _mime(
                plain=f"Download {plain_url}",
                html=f'<a href="{html_url}">other</a>',
            ),
        )

        self.assertEqual(plain_url, candidate.artifact_url)

    def test_html_anchor_href_is_used_when_plain_has_no_archive_candidate(self):
        html_url = _url()
        candidate = _recognize(
            _metadata(),
            _mime(
                plain="See https://example.invalid/instructions for help.",
                html=f'<p><a data-x="1" href="{html_url}">download</a></p>',
            ),
        )

        self.assertEqual(html_url, candidate.artifact_url)

    def test_html_visible_direct_archive_url_is_selected_without_accepting_wrapper(self):
        direct_url = f"{_url()}?signature=synthetic-private-query"
        wrapper_url = (
            "https://tracking.invalid/click?url="
            f"{quote(direct_url, safe='')}"
        )
        candidate = _recognize(
            _metadata(),
            _mime(
                html=(
                    f'<a href="{wrapper_url}">delivery link</a>'
                    f"<p>{direct_url}</p>"
                )
            ),
        )

        self.assertEqual(direct_url, candidate.artifact_url)

        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html=f'<a href="{wrapper_url}">delivery link</a>'),
            )
        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_plain_ambiguity_does_not_fall_back_to_one_html_link(self):
        plain_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(
                    plain=f"First {plain_url}\nSecond {plain_url}",
                    html=f'<a href="{plain_url}">download</a>',
                ),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_zero_archive_links_fails_closed_as_ambiguous(self):
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(plain="No archive here", html="<p>No archive here</p>"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_two_distinct_archive_links_fail_closed_as_ambiguous(self):
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(plain=f"{_url()}\n{_url('Order_SECOND2.zip')}"),
                order_ids=("OK0VUZ", "SECOND2"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_repeated_identical_archive_urls_are_counted_as_two_occurrences(self):
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(plain=f"{archive_url}\n{archive_url}"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_order_mismatch_fails_with_specific_closed_reason(self):
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(plain=f"Download {_url('Order_SECOND2.zip')}"),
                order_ids=("OK0VUZ", "SECOND2"),
            )

        self.assertEqual("order_id_mismatch", caught.exception.code)

    def test_reviewed_mismatch_override_retains_canonical_subject_order(self):
        candidate = _recognize(
            _metadata(),
            _mime(plain=f"Download {_url('Order_SECOND2.zip')}"),
            order_ids=("OK0VUZ", "SECOND2"),
            allow_mismatch=True,
        )

        self.assertEqual("OK0VUZ", candidate.order_id)

    def test_filename_comparison_percent_decodes_once_and_is_case_sensitive(self):
        once_encoded = _url("Order_%4F%4B0VUZ.zip")
        candidate = _recognize(_metadata(), _mime(plain=once_encoded))
        self.assertEqual(once_encoded, candidate.artifact_url)

        for filename in ("Order_ok0vuz.zip", "Order_%254F%254B0VUZ.zip"):
            with self.subTest(filename=filename):
                with self.assertRaises(CandidateError) as caught:
                    _recognize(_metadata(), _mime(plain=_url(filename)))
                self.assertEqual("order_id_mismatch", caught.exception.code)

    def test_malformed_mime_fails_origin_verification_before_link_extraction(self):
        with self.assertRaises(OriginUnauthenticated) as caught:
            _recognize(
                _metadata(),
                b"Content-Type: text/plain; charset=unknown-charset\r\n\r\nsecret",
            )

        self.assertEqual("origin_unauthenticated", caught.exception.code)
        self.assertEqual("origin_unauthenticated", str(caught.exception))

    def test_archive_url_only_inside_script_element_yields_no_candidate(self):
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(html=f"<script>{archive_url}</script>"))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_same_archive_url_moved_to_rendered_text_still_qualifies(self):
        archive_url = _url()
        candidate = _recognize(_metadata(), _mime(html=f"<p>{archive_url}</p>"))

        self.assertEqual(archive_url, candidate.artifact_url)

    def test_anchor_href_nested_inside_script_yields_no_archive_link(self):
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html=f'<script><a href="{archive_url}">x</a></script>'),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_archive_url_inside_html_comment_yields_no_archive_link(self):
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(html=f"<!-- {archive_url} -->"))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_unmatched_closing_tag_does_not_re_enable_collection(self):
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html=f"<style><script>{archive_url}</script></style>"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_every_non_rendered_container_tag_suppresses_its_sole_archive_url(self):
        # `meta` is deliberately excluded here: it is a void element with no
        # content model, so `<meta>{url}</meta>` cannot suppress "contained"
        # text the way a real container can. See
        # test_void_elements_do_not_suppress_paired_content_even_when_explicitly_closed
        # for the corrected, void-element-specific behavior this replaces.
        #
        # Each shape is wrapped in an explicit <body> so the document has
        # already established body content by the time the tag opens. This
        # matters specifically for `noscript`: a real HTML5 parser gives a
        # *standalone*, document-initial `<noscript>` its own "in head
        # noscript" insertion mode, which closes noscript the instant any
        # non-whitespace text follows and relocates that text into an
        # implicitly-created <body> -- a genuine, spec-verified fact about
        # *document position* (html5lib confirms it), not a suppression gap.
        # An explicit `<body>` wrapper sidesteps that irrelevant quirk so
        # this test proves what it says: the tag suppresses its sole
        # archive URL.
        archive_url = _url()
        for tag in (
            "script",
            "style",
            "template",
            "noscript",
            "title",
            "object",
            "iframe",
        ):
            with self.subTest(tag=tag):
                html = f"<body><{tag}>{archive_url}</{tag}></body>"
                with self.assertRaises(CandidateError) as caught:
                    _recognize(_metadata(), _mime(html=html))
                self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_void_elements_do_not_suppress_paired_content_even_when_explicitly_closed(
        self,
    ):
        # meta and link cannot contain anything (void elements), so a
        # paired-looking `<meta>text</meta>` cannot suppress "text" as
        # contained content -- there is no content model to suppress.
        archive_url = _url()
        for tag in ("meta", "link"):
            with self.subTest(tag=tag):
                candidate = _recognize(
                    _metadata(), _mime(html=f"<{tag}>{archive_url}</{tag}>")
                )
                self.assertEqual(archive_url, candidate.artifact_url)

    def test_malformed_non_rendered_nesting_never_yields_an_archive_link(self):
        archive_url = _url()
        malformed_bodies = {
            "unclosed_script": f"<script>{archive_url}",
            "script_closed_by_mismatched_style_tag": f"<script>{archive_url}</style>",
            "script_nested_inside_style": (
                f"<style><script>{archive_url}</script></style>"
            ),
            "non_rendered_start_tag_after_the_url_text": (
                f"<script>{archive_url}<style></script>"
            ),
        }
        for name, html in malformed_bodies.items():
            with self.subTest(shape=name):
                with self.assertRaises(CandidateError) as caught:
                    _recognize(_metadata(), _mime(html=html))
                self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_repeated_identical_archive_url_in_rendered_html_text_is_ambiguous(self):
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html=f"<p>{archive_url}</p><p>{archive_url}</p>"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_legacy_header_counts_whatever_the_received_time(self):
        # D-112 (supersedes D-110/D-111): the v0.1 path accepts a legacy-shape
        # header on any date, including the live 2026-11-04 shape the old
        # cutoff stranded. An untrusted authserv-id still fails closed (R1).
        live_legacy = (
            "spf=pass (sender IP is 192.0.2.1) "
            "smtp.mailfrom=em418246.datashare.maps.vic.gov.au; "
            "dkim=pass (signature was verified) header.d=datashare.maps.vic.gov.au;"
            "dmarc=pass action=none header.from=datashare.maps.vic.gov.au;"
            "compauth=pass reason=100"
        )
        body = f"Download {_url()}"
        accepted = (
            _mime(plain=body),  # the fixture's own legacy-shape header
            _mime(plain=body, auth=live_legacy),
        )
        rejected = _mime(plain=body, auth="evil.example 1; " + live_legacy)
        for received in (
            datetime(2026, 9, 7, 1, 2, 3, tzinfo=timezone.utc),
            datetime(2026, 10, 7, 0, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 4, 1, 36, 0, tzinfo=timezone.utc),
        ):
            metadata = MessageMetadata(
                graph_message_id="opaque-candidate-id",
                received_datetime_utc=received,
                sender=SENDER,
                subject=READY.format(order_id="OK0VUZ"),
            )
            with self.subTest(received=received):
                for mime_bytes in accepted:
                    self.assertEqual("OK0VUZ", _recognize(metadata, mime_bytes).order_id)
                with self.assertRaises(OriginUnauthenticated):
                    _recognize(metadata, rejected)

    def test_empty_bytes_mime_fails_closed_before_any_link_extraction(self):
        with self.assertRaises(OriginUnauthenticated) as caught:
            _recognize(_metadata(), b"")

        self.assertEqual("origin_unauthenticated", caught.exception.code)

    def test_html_body_with_no_archive_url_fails_closed_as_ambiguous(self):
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html="<p>No archive link anywhere in this body.</p>"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_non_strictly_decodable_percent_encoding_is_not_an_archive_link(self):
        undecodable_url = _url("Order_%FFsuffix.zip")
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(plain=undecodable_url))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_html_only_prefers_anchor_hrefs_over_rendered_text(self):
        archive_url = _url()
        decorative_text = "See the attached instructions for details."
        candidate = _recognize(
            _metadata(),
            _mime(
                html=(
                    f'<p><a href="{archive_url}">download</a></p>'
                    f"<p>{decorative_text}</p>"
                )
            ),
        )

        self.assertEqual(archive_url, candidate.artifact_url)

    def test_html_only_falls_back_to_rendered_text_when_no_anchor_matches(self):
        archive_url = _url()
        decorative_href = "https://example.invalid/help"
        candidate = _recognize(
            _metadata(),
            _mime(
                html=(
                    f'<p><a href="{decorative_href}">help</a></p>'
                    f"<p>{archive_url}</p>"
                )
            ),
        )

        self.assertEqual(archive_url, candidate.artifact_url)

    def test_bare_void_elements_in_realistic_head_do_not_suppress_the_body(self):
        archive_url = _url()
        html = f"<html>{_bare_email_head()}<body><p>{archive_url}</p></body></html>"
        candidate = _recognize(_metadata(), _mime(html=html))

        self.assertEqual(archive_url, candidate.artifact_url)

    def test_hidden_state_does_not_leak_past_the_realistic_bare_head(self):
        # There is no depth counter to inspect against a tree-based
        # implementation, so this proves the equivalent guarantee
        # behaviorally: visibility re-opens correctly after the bare head,
        # and stays open for content that follows the archive URL too --
        # nothing about the head's hidden state gets stuck applying to the
        # rest of the document.
        archive_url = _url()
        trailing_marker = "https://example.invalid/still-visible-after"
        html = (
            f"<html>{_bare_email_head()}<body><p>{archive_url}</p>"
            f"<p>{trailing_marker}</p></body></html>"
        )

        urls = _extract_html_urls(html)

        self.assertIn(archive_url, urls)
        self.assertIn(trailing_marker, urls)

    def test_bare_and_self_closing_void_spellings_are_equivalent(self):
        archive_url = _url()
        void_tags = (
            ("meta", ' charset="utf-8"'),
            ("link", ' rel="stylesheet" href="https://example.invalid/a.css"'),
        )
        for tag, attrs in void_tags:
            with self.subTest(tag=tag):
                bare_html = (
                    f"<head><{tag}{attrs}></head>"
                    f"<body><p>{archive_url}</p></body>"
                )
                self_closing_html = (
                    f"<head><{tag}{attrs} /></head>"
                    f"<body><p>{archive_url}</p></body>"
                )

                bare_candidate = _recognize(_metadata(), _mime(html=bare_html))
                self_closing_candidate = _recognize(
                    _metadata(), _mime(html=self_closing_html)
                )

                self.assertEqual(archive_url, bare_candidate.artifact_url)
                self.assertEqual(archive_url, self_closing_candidate.artifact_url)

                self.assertEqual(
                    _extract_html_urls(bare_html),
                    _extract_html_urls(self_closing_html),
                )

    def test_stray_void_end_tag_does_not_re_enable_collection(self):
        # A stray `</meta>` end tag inside an open `<noscript>` is a parse
        # error a real HTML5 parser ignores outright (a void element's end
        # tag never matches anything on the stack of open elements), so it
        # must not re-open collection for what follows. Wrapped in an
        # explicit <body> for the same document-position reason as
        # test_every_non_rendered_container_tag_suppresses_its_sole_archive_url:
        # a standalone, document-initial `<noscript>` has its own unrelated
        # "in head noscript" auto-close quirk this test is not about.
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html=f"<body><noscript></meta>{archive_url}</noscript></body>"),
            )

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_archive_url_inside_title_or_style_within_head_still_yields_no_link(
        self,
    ):
        archive_url = _url()
        for container in ("title", "style"):
            with self.subTest(container=container):
                html = (
                    f"<head><{container}>{archive_url}</{container}></head>"
                    "<body><p>No link here.</p></body>"
                )
                with self.assertRaises(CandidateError) as caught:
                    _recognize(_metadata(), _mime(html=html))

                self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_self_closing_syntax_on_non_void_elements_does_not_close_them(self):
        # HTML5 ignores a trailing "/" on a non-void element: the element
        # stays open and swallows what follows, exactly like an ordinary
        # unclosed start tag. A mail reader would never display this text.
        #
        # `head` is deliberately excluded here and covered by its own test
        # below (test_head_never_suppresses_trailing_text_regardless_of_spelling):
        # unlike these elements, `head`'s content model has no place for
        # free text AT ALL, self-closed or not -- a real HTML5 parser
        # relocates ANY text encountered while parsing head straight into
        # an implicitly-created <body>, so "self-closing doesn't close it"
        # was never the operative fact for `head` to begin with.
        #
        # `noscript` is wrapped in an explicit <body>, for the same
        # document-position reason given in
        # test_every_non_rendered_container_tag_suppresses_its_sole_archive_url:
        # a standalone, document-initial `<noscript>` has its own unrelated
        # "in head noscript" auto-close quirk this test is not about.
        archive_url = _url()
        self_closing_shapes = {
            "script": f'<script src="x"/>{archive_url}',
            "style": f"<style/>{archive_url}",
            "noscript": f"<body><noscript/>{archive_url}</body>",
            "template": f"<template/>{archive_url}",
            "title": f"<title/>{archive_url}",
        }
        for tag, html in self_closing_shapes.items():
            with self.subTest(tag=tag):
                with self.assertRaises(CandidateError) as caught:
                    _recognize(_metadata(), _mime(html=html))
                self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_head_never_suppresses_trailing_text_regardless_of_spelling(self):
        # `head`'s content model admits only a fixed whitelist of element
        # children (title, style, script, meta, link, base, noscript,
        # template) -- free text is never valid content of `head` under
        # the HTML5 spec, so a real parser relocates ANY text encountered
        # while "in head" into an implicitly-created <body> and renders it
        # there. This holds for a self-closed `<head/>`, a bare unclosed
        # `<head>`, and an explicitly closed `<head></head>` alike -- the
        # spelling of the tag was never what mattered. (The pre-rewrite
        # counter model treated self-closing `<head/>` as suppressing
        # trailing text; that was an artifact of the counter, not a fact
        # about real HTML5 parsing, and does not survive the move to a
        # real parse tree.)
        archive_url = _url()
        for spelling, html in {
            "self_closing": f"<head/>{archive_url}",
            "bare_unclosed": f"<head>{archive_url}",
            "explicitly_closed": f"<head>{archive_url}</head>",
        }.items():
            with self.subTest(spelling=spelling):
                candidate = _recognize(_metadata(), _mime(html=html))
                self.assertEqual(archive_url, candidate.artifact_url)

    def test_self_closing_script_with_src_and_real_end_tag_control_is_still_suppressed(
        self,
    ):
        # The control case from the CR-01 reproduction: a properly-closed
        # script (self-closing spelling on the *open* tag plus a real end
        # tag) must remain correctly suppressed.
        archive_url = _url()
        with self.assertRaises(CandidateError) as caught:
            _recognize(
                _metadata(),
                _mime(html=f'<script src="x">{archive_url}</script>'),
            )
        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_self_closing_anchor_still_contributes_its_href_attribute(self):
        # `a` is neither void nor non-rendered, and its href is an
        # attribute, not content, so self-closing spelling must not change
        # anchor recognition.
        archive_url = _url()
        candidate = _recognize(
            _metadata(), _mime(html=f'<a href="{archive_url}"/>')
        )
        self.assertEqual(archive_url, candidate.artifact_url)

    def test_head_implicitly_closes_when_body_content_begins(self):
        # A <head> with no </head> at all is still closed implicitly the
        # moment body content begins, exactly as every real HTML5 parser
        # does, so an omitted end tag cannot permanently strand
        # suppression for the rest of the document.
        archive_url = _url()
        html = (
            "<html><head><meta charset='utf-8'>"
            f"<body><p>{archive_url}</p></body></html>"
        )
        candidate = _recognize(_metadata(), _mime(html=html))

        self.assertEqual(archive_url, candidate.artifact_url)

    def test_head_implicit_closure_control_with_explicit_head_end_tag(self):
        archive_url = _url()
        html = (
            "<html><head><meta charset='utf-8'></head>"
            f"<body><p>{archive_url}</p></body></html>"
        )
        candidate = _recognize(_metadata(), _mime(html=html))

        self.assertEqual(archive_url, candidate.artifact_url)

    def test_title_inside_unclosed_head_still_suppresses_its_own_content(self):
        archive_url = _url()
        html = (
            f"<html><head><title>{archive_url}</title><meta charset='utf-8'>"
            "<body><p>No link here.</p></body></html>"
        )
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(html=html))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_style_inside_unclosed_head_still_suppresses_its_own_content(self):
        archive_url = _url()
        html = (
            f"<html><head><style>{archive_url}</style><meta charset='utf-8'>"
            "<body><p>No link here.</p></body></html>"
        )
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(html=html))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_unclosed_mid_body_script_still_suppresses_the_remainder(self):
        # The genuine swallowing strand must survive: a real mail reader
        # swallows the rest of the document when <script> is never closed.
        archive_url = _url()
        html = f"<html><body><script>{archive_url}</body></html>"
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(html=html))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_hidden_state_does_not_leak_past_a_well_formed_head(self):
        # Equivalent guarantee to the retired counter-reset check, expressed
        # behaviorally: a well-formed <head> (title + meta) does not leave
        # any hidden state applying past its own close.
        archive_url = _url()
        html = (
            "<html><head><title>Hi</title><meta charset='utf-8'></head>"
            f"<body><p>{archive_url}</p></body></html>"
        )

        self.assertEqual([archive_url], _extract_html_urls(html))

    def test_stray_body_tag_does_not_implicitly_close_an_open_noscript(self):
        # A flat depth counter cannot tell WHICH suppressing container is
        # open. The one-shot <body>-triggered decrement (01-13) was written
        # to close an unclosed <head>, but it fires on the first <body>
        # start tag unconditionally -- so it also wrongly closes an open
        # <noscript>, leaking content a real HTML5 parser never renders: a
        # <body> element is inserted for a "before body content" <noscript>
        # opened with self-closing syntax, and a second, later <body> start
        # tag while one is already open is simply ignored (parse error,
        # attributes-only merge) rather than closing anything. This is a
        # tree-construction fact a flat counter cannot represent.
        archive_url = _url()
        html = f"<p>x</p><noscript/><body>{archive_url}</body>"
        with self.assertRaises(CandidateError) as caught:
            _recognize(_metadata(), _mime(html=html))

        self.assertEqual("candidate_ambiguous", caught.exception.code)

    def test_real_ready_message_structural_shape_yields_exactly_one_link(self):
        # Reproduces the genuine Vicmap DataShare ready message's structural
        # shape ONLY -- no live message content -- so a future parser change
        # that would break production fails the suite rather than the
        # mailbox: an HTML-only body (no plain-text alternative part), a
        # <head> carrying several bare (unclosed) <meta> and <link> tags and
        # an interior <style> block, and the archive URL in ordinary
        # visible body text.
        archive_url = _url()
        html = (
            f"<html>{_bare_email_head()}"
            f"<body><p>Your order is ready. Download it here: {archive_url}</p>"
            "</body></html>"
        )

        candidate = _recognize(_metadata(), _mime(html=html))

        self.assertEqual(archive_url, candidate.artifact_url)


def _candidate(
    graph_message_id: str,
    received_datetime_utc: object,
    *,
    order_id: str = "OK0VUZ",
    sender: str = SENDER,
    artifact_url: str | None = None,
) -> Candidate:
    return Candidate(
        order_id=order_id,
        received_datetime_utc=received_datetime_utc,
        graph_message_id=graph_message_id,
        sender=sender,
        artifact_url=artifact_url or _url(f"Order_{order_id}.zip"),
    )


class CandidateSelectionTest(unittest.TestCase):
    def setUp(self):
        self.oldest = _candidate(
            "id-oldest",
            datetime(2026, 9, 5, tzinfo=timezone.utc),
            order_id="OK0VUZ",
        )
        self.newest = _candidate(
            "id-newest",
            datetime(2026, 9, 7, tzinfo=timezone.utc),
            order_id="SECOND2",
        )
        self.middle = _candidate(
            "id-middle",
            datetime(2026, 9, 6, tzinfo=timezone.utc),
            order_id="OK0VUZ",
        )

    def assertClosedFailure(self, expected_type, callable_object):
        try:
            callable_object()
        except Exception as error:
            self.assertIsInstance(error, expected_type)
            self.assertEqual(expected_type.code, error.code)
            self.assertEqual(expected_type.code, str(error))
        else:
            self.fail(f"{expected_type.__name__} was not raised")

    def test_newest_candidate_wins_across_orders_after_complete_consumption(self):
        consumed = []

        def stream():
            for candidate in (self.oldest, self.newest, self.middle):
                consumed.append(candidate.graph_message_id)
                yield candidate

        selected = select_candidate(stream())

        self.assertIs(self.newest, selected)
        self.assertEqual(
            ["id-oldest", "id-newest", "id-middle"],
            consumed,
        )

    def test_selection_is_independent_of_iterator_and_page_order(self):
        candidates = (self.oldest, self.middle, self.newest)
        for ordering in itertools.permutations(candidates):
            with self.subTest(ordering=[item.graph_message_id for item in ordering]):
                self.assertIs(self.newest, select_candidate(iter(ordering)))

    def test_equal_timestamp_uses_complete_unicode_graph_id(self):
        received = datetime(2026, 9, 7, tzinfo=timezone.utc)
        lower_id = "opaque-" + ("x" * 4096) + "Ω"
        higher_id = "opaque-" + ("x" * 4096) + "🚀"
        lower = _candidate(lower_id, received)
        higher = _candidate(higher_id, received)

        self.assertIs(higher, select_candidate([lower, higher]))
        self.assertIs(higher, select_candidate([higher, lower]))
        self.assertEqual((received, higher_id), higher.selection_key)

    def test_aware_offset_datetimes_are_compared_as_utc_instants(self):
        same_instant_a = _candidate(
            "id-a",
            datetime(2026, 9, 7, 10, tzinfo=timezone(timedelta(hours=10))),
        )
        same_instant_b = _candidate(
            "id-b",
            datetime(2026, 9, 7, 0, tzinfo=timezone.utc),
        )

        self.assertIs(same_instant_b, select_candidate([same_instant_a, same_instant_b]))

    def test_identical_duplicate_records_are_coalesced(self):
        duplicate = _candidate(
            self.newest.graph_message_id,
            self.newest.received_datetime_utc,
            order_id=self.newest.order_id,
            sender=self.newest.sender,
            artifact_url=self.newest.artifact_url,
        )

        selected = select_candidate([self.newest, duplicate, self.oldest])

        self.assertEqual(self.newest, selected)

    def test_conflicting_records_with_the_same_total_key_fail_ambiguous(self):
        conflict = _candidate(
            self.newest.graph_message_id,
            self.newest.received_datetime_utc,
            order_id=self.newest.order_id,
            artifact_url=_url("Order_CONFLICT.zip"),
        )

        self.assertClosedFailure(
            CandidateAmbiguous,
            lambda: select_candidate([self.newest, conflict]),
        )

    def test_empty_iterable_and_null_input_fail_candidate_none(self):
        for values in ([], iter(()), None):
            with self.subTest(values=values):
                self.assertClosedFailure(
                    CandidateNone,
                    lambda values=values: select_candidate(values),
                )

    def test_explicit_null_item_fails_candidate_ambiguous(self):
        self.assertClosedFailure(
            CandidateAmbiguous,
            lambda: select_candidate([self.oldest, None]),
        )

    def test_naive_and_malformed_candidate_times_fail_ambiguous(self):
        invalid_times = (
            datetime(2026, 9, 7),
            "2026-09-07T00:00:00Z",
            None,
        )
        for invalid_time in invalid_times:
            with self.subTest(invalid_time=invalid_time):
                invalid = _candidate("invalid-time", invalid_time)
                self.assertClosedFailure(
                    CandidateAmbiguous,
                    lambda invalid=invalid: select_candidate([invalid]),
                )

    def test_single_element_input_selects_that_element(self):
        self.assertIs(self.oldest, select_candidate([self.oldest]))

    def test_tie_break_ordering_is_stable_across_case_and_normalization_variants(self):
        received = datetime(2026, 9, 7, tzinfo=timezone.utc)
        case_lower = _candidate("id-ı", received)
        case_upper = _candidate("id-İ", received)
        nfc_form = _candidate("id-é", received)
        nfd_form = _candidate("id-é", received)

        expected_case_winner = max(case_lower, case_upper, key=lambda c: c.graph_message_id)
        expected_norm_winner = max(nfc_form, nfd_form, key=lambda c: c.graph_message_id)

        for ordering in itertools.permutations((case_lower, case_upper)):
            with self.subTest(kind="case", ordering=[c.graph_message_id for c in ordering]):
                self.assertIs(expected_case_winner, select_candidate(list(ordering)))

        for ordering in itertools.permutations((nfc_form, nfd_form)):
            with self.subTest(kind="normalization", ordering=[c.graph_message_id for c in ordering]):
                self.assertIs(expected_norm_winner, select_candidate(list(ordering)))


if __name__ == "__main__":
    unittest.main()
