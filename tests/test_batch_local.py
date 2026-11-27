"""Local run-directory state for the batch (Plan 09-06).

Recognition runs over real run directories produced by
``discover_order.run_discovery`` on a copy of ``tests/fixtures/Order_TRACER1.zip``;
the expected digests and targets are computed here directly from the files'
bytes, never by the code under test. The publication classification and the
table owners are injected fakes: nothing here touches a database.

Every test works inside its own temp directory. Nothing points at the
repository's ``runs/`` or ``artifacts/``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_ARCHIVE = REPO_ROOT / "tests" / "fixtures" / "Order_TRACER1.zip"

ORDER = "TRACER1"
OLDER_TS = "20261108T225016Z"
NEWER_TS = "20261109T010203Z"
FINGERPRINT = "1b2479b901be77cd"


def _sha256_and_size(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _tree_state(root: Path) -> dict[str, tuple]:
    """Every entry under ``root`` (lstat, never followed) with its content."""

    state: dict[str, tuple] = {}
    for directory, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(directory) / name
            info = os.lstat(path)
            if os.path.islink(path):
                content = ("link", os.readlink(path))
            elif os.path.isdir(path):
                content = ("dir",)
            else:
                content = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
            state[str(path.relative_to(root))] = (info.st_size, info.st_mtime_ns, content)
    return state


class _DiscoveredRuns:
    """A template tree, built once per class with the real discovery:
    ``artifacts/Order_TRACER1.zip`` and ``runs/TRACER1/<OLDER_TS>`` and
    ``runs/TRACER1/<NEWER_TS>``. Each test copies it into its own temp dir."""

    template: Path

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import discover_order
        from vicmap_acquire import discovery, extraction

        cls.template = Path(tempfile.mkdtemp(prefix="batch-local-template-"))
        artifacts = cls.template / "artifacts"
        artifacts.mkdir()
        zip_path = artifacts / f"Order_{ORDER}.zip"
        shutil.copyfile(FIXTURE_ARCHIVE, zip_path)
        cls.zip_sha256, cls.zip_bytes = _sha256_and_size(zip_path)
        for run_ts in (OLDER_TS, NEWER_TS):
            config = discover_order.DiscoveryConfig(
                artifact_path=zip_path,
                order_id=ORDER,
                run_timestamp=run_ts,
                expected_sha256=cls.zip_sha256,
                expected_byte_count=cls.zip_bytes,
                message_fingerprint=FINGERPRINT,
                extraction_policy=extraction.ExtractionPolicy(
                    run_root=cls.template / "runs",
                    max_total_bytes=5 * 1024 * 1024,
                    max_member_bytes=2 * 1024 * 1024,
                    max_member_count=64,
                    max_compression_ratio=200,
                ),
                discovery_policy=discovery.DiscoveryPolicy(
                    supported_formats=("OpenFileGDB",),
                    ogrinfo_timeout_seconds=60,
                ),
            )
            discover_order.run_discovery(config, event_sink=lambda event: None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.template, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.scratch = Path(tempfile.mkdtemp(prefix="batch-local-"))
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        shutil.copytree(self.template, self.scratch / "tree", symlinks=True)
        self.root = self.scratch / "tree"
        self.run_root = self.root / "runs"
        self.artifacts = self.root / "artifacts"
        self.order_root = self.run_root / ORDER
        self.classify_calls: list[tuple] = []
        self.owner_calls: list[tuple] = []

    # -- helpers ---------------------------------------------------------

    def local(self, **overrides):
        from vicmap_acquire.batch_plan import LocalZip, LocalZipState

        values = dict(
            state=LocalZipState.OK,
            sha256=self.zip_sha256,
            message_fingerprint=FINGERPRINT,
            byte_count=self.zip_bytes,
            source="email_download",
        )
        values.update(overrides)
        return LocalZip(**values)

    def only(self, run_ts: str) -> Path:
        """Keep one run directory; return it."""

        for name in (OLDER_TS, NEWER_TS):
            if name != run_ts:
                shutil.rmtree(self.order_root / name)
        return self.order_root / run_ts

    @staticmethod
    def independent_digest(run_directory: Path) -> str:
        data = (run_directory / "manifest.json").read_bytes()
        assert data.endswith(b"\n")
        return hashlib.sha256(data[:-1]).hexdigest()

    @staticmethod
    def independent_targets(run_directory: Path) -> tuple[str, ...]:
        payload = json.loads((run_directory / "manifest.json").read_text(encoding="utf-8"))
        return tuple(layer["target_table"] for layer in payload["layers"])

    @staticmethod
    def rewrite_manifest(run_directory: Path, **changes) -> None:
        """Replace the manifest with a validly digested one carrying ``changes``."""

        from vicmap_acquire import manifest

        found = manifest.read_manifest(run_directory)
        (run_directory / "manifest.json").unlink()
        (run_directory / "manifest.json.sha256").unlink()
        manifest.write_manifest(dataclasses.replace(found, **changes), run_directory)

    def classification(self, verdict):
        from vicmap_acquire.publish import LayerCase, PublicationClassification

        return PublicationClassification(verdict=verdict, cases=(LayerCase.RESUMABLE,), records=())

    def classify_returning(self, verdict_by_run):
        """A classify fake: ``verdict_by_run`` maps run_ts to a verdict or an
        exception instance to raise; a plain verdict applies to every run."""

        def classify(run_ts, digest, targets):
            self.classify_calls.append((run_ts, digest, targets))
            outcome = (
                verdict_by_run.get(run_ts) if isinstance(verdict_by_run, dict) else verdict_by_run
            )
            if isinstance(outcome, BaseException):
                raise outcome
            return self.classification(outcome)

        return classify

    def owners_returning(self, owner):
        def owners(targets):
            self.owner_calls.append(targets)
            if isinstance(owner, BaseException):
                raise owner
            if callable(owner):
                return owner(targets)
            return {target: owner for target in targets}

        return owners

    def recognise(self, *, local=None, classify=None, owners=None):
        from vicmap_acquire import batch_local
        from vicmap_acquire.publish import PublicationVerdict

        return batch_local.recognise_published(
            run_root=self.run_root,
            artifacts_dir=self.artifacts,
            order_id=ORDER,
            local=self.local() if local is None else local,
            classify=(
                self.classify_returning(PublicationVerdict.RESUME) if classify is None else classify
            ),
            owners=self.owners_returning(ORDER) if owners is None else owners,
        )


class RecognitionTracerTest(_DiscoveredRuns, unittest.TestCase):
    def test_matching_run_is_recognised(self):
        from vicmap_acquire.batch_plan import RecognitionProof

        run_directory = self.only(OLDER_TS)
        before = _tree_state(self.root)

        proof = self.recognise()

        digest = self.independent_digest(run_directory)
        targets = self.independent_targets(run_directory)
        self.assertEqual(("vmadd_address",), targets)
        self.assertEqual(
            RecognitionProof(run_ts=OLDER_TS, manifest_digest=digest, target_tables=targets),
            proof,
        )
        self.assertEqual([(OLDER_TS, digest, targets)], self.classify_calls)
        self.assertEqual([targets], self.owner_calls)
        # PROHIB-33: recognition writes nothing anywhere.
        self.assertEqual(before, _tree_state(self.root))

    def test_newest_matching_run_wins_when_both_resume(self):
        proof = self.recognise()
        self.assertEqual(NEWER_TS, proof.run_ts)
        self.assertEqual([NEWER_TS], [call[0] for call in self.classify_calls])

    def test_newer_ambiguous_run_falls_back_to_older_resume(self):
        from vicmap_acquire.publish import PublicationAmbiguous, PublicationVerdict

        proof = self.recognise(
            classify=self.classify_returning(
                {NEWER_TS: PublicationAmbiguous(), OLDER_TS: PublicationVerdict.RESUME}
            )
        )
        self.assertEqual(OLDER_TS, proof.run_ts)
        self.assertEqual(
            self.independent_digest(self.order_root / OLDER_TS), proof.manifest_digest
        )
        self.assertEqual([NEWER_TS, OLDER_TS], [call[0] for call in self.classify_calls])


class RecognitionRefusalTest(_DiscoveredRuns, unittest.TestCase):
    def assertNotRecognised(self, **kwargs):
        self.assertIsNone(self.recognise(**kwargs))

    def test_manifest_digest_mismatch(self):
        run_directory = self.only(OLDER_TS)
        manifest_path = run_directory / "manifest.json"
        data = manifest_path.read_bytes()
        manifest_path.write_bytes(data.replace(b"vmadd_address", b"vmadd_addresz", 1))
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_missing_manifest_sidecar(self):
        run_directory = self.only(OLDER_TS)
        (run_directory / "manifest.json.sha256").unlink()
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_manifest_artifact_sha256_differs(self):
        self.rewrite_manifest(self.only(OLDER_TS), artifact_sha256="f" * 64)
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_manifest_byte_count_differs(self):
        self.rewrite_manifest(self.only(OLDER_TS), artifact_byte_count=self.zip_bytes + 1)
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_manifest_fingerprint_differs(self):
        self.rewrite_manifest(self.only(OLDER_TS), message_fingerprint="aaaaaaaaaaaaaaaa")
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_local_fingerprint_differs(self):
        self.only(OLDER_TS)
        self.assertNotRecognised(local=self.local(message_fingerprint="0123456789abcdef"))
        self.assertEqual([], self.classify_calls)

    def test_manifest_names_another_order(self):
        self.rewrite_manifest(self.only(OLDER_TS), order_id="OTHER1")
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_run_directory_name_differs_from_manifest_timestamp(self):
        run_directory = self.only(OLDER_TS)
        run_directory.rename(self.order_root / "20261110T000000Z")
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_zip_bytes_no_longer_hash_to_sidecar_value(self):
        self.only(OLDER_TS)
        zip_path = self.artifacts / f"Order_{ORDER}.zip"
        data = bytearray(zip_path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        zip_path.write_bytes(bytes(data))
        self.assertEqual(self.zip_bytes, zip_path.stat().st_size)
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_local_sha256_differs_from_zip_bytes(self):
        self.only(OLDER_TS)
        self.assertNotRecognised(local=self.local(sha256="e" * 64))
        self.assertEqual([], self.classify_calls)

    def test_zip_missing(self):
        self.only(OLDER_TS)
        (self.artifacts / f"Order_{ORDER}.zip").unlink()
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_classify_raises_superseded(self):
        from vicmap_acquire.publish import PublicationSuperseded

        self.only(OLDER_TS)
        self.assertNotRecognised(classify=self.classify_returning(PublicationSuperseded()))
        self.assertEqual(1, len(self.classify_calls))
        self.assertEqual([], self.owner_calls)

    def test_classify_raises_ambiguous(self):
        from vicmap_acquire.publish import PublicationAmbiguous

        self.only(OLDER_TS)
        self.assertNotRecognised(classify=self.classify_returning(PublicationAmbiguous()))
        self.assertEqual(1, len(self.classify_calls))
        self.assertEqual([], self.owner_calls)

    def test_classify_returns_any_verdict_but_resume(self):
        from vicmap_acquire.publish import PublicationVerdict

        self.only(OLDER_TS)
        for verdict in (
            PublicationVerdict.PROMOTE,
            PublicationVerdict.SUPERSEDED,
            PublicationVerdict.AMBIGUOUS,
        ):
            with self.subTest(verdict=verdict):
                self.owner_calls.clear()
                self.assertNotRecognised(classify=self.classify_returning(verdict))
                self.assertEqual([], self.owner_calls)

    def test_target_owned_by_another_order(self):
        self.only(OLDER_TS)
        self.assertNotRecognised(owners=self.owners_returning("OTHER1"))
        self.assertEqual(1, len(self.owner_calls))

    def test_target_owned_by_nobody(self):
        self.only(OLDER_TS)
        self.assertNotRecognised(owners=self.owners_returning(None))

    def test_target_missing_from_owner_mapping(self):
        self.only(OLDER_TS)
        self.assertNotRecognised(owners=self.owners_returning(lambda targets: {}))

    def test_run_root_without_any_run_directory(self):
        shutil.rmtree(self.order_root)
        self.assertNotRecognised()
        self.order_root.mkdir()
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_run_root_itself_missing(self):
        shutil.rmtree(self.run_root)
        self.assertNotRecognised()

    def test_non_run_entries_are_never_read_as_runs(self):
        # Move both real runs out of the order directory, then put back only
        # shapes that must never count: a symlink carrying the exact run
        # name, a .tmp-* copy, a name that is not a run timestamp, and a
        # plain file with a run-timestamp name.
        outside = self.scratch / "outside"
        outside.mkdir()
        older = outside / OLDER_TS
        (self.order_root / OLDER_TS).rename(older)
        shutil.rmtree(self.order_root / NEWER_TS)

        os.symlink(older, self.order_root / OLDER_TS)
        shutil.copytree(older, self.order_root / f".tmp-{OLDER_TS}")
        shutil.copytree(older, self.order_root / OLDER_TS[:-1])
        (self.order_root / NEWER_TS).write_text("not a directory\n", encoding="utf-8")

        from unittest import mock

        from vicmap_acquire import batch_local, manifest

        with mock.patch.object(
            batch_local.manifest, "read_manifest", wraps=manifest.read_manifest
        ) as reader:
            self.assertNotRecognised()
        self.assertEqual([], reader.call_args_list)
        self.assertEqual([], self.classify_calls)

    def test_one_foreign_target_among_several_is_not_recognised(self):
        from vicmap_acquire import manifest

        run_directory = self.only(OLDER_TS)
        layer = manifest.read_manifest(run_directory).layers[0]
        second = dataclasses.replace(layer, target_table="vmadd_address_two")
        self.rewrite_manifest(run_directory, layers=(layer, second))

        mixed = {"vmadd_address": ORDER, "vmadd_address_two": "OTHER1"}
        self.assertNotRecognised(owners=self.owners_returning(lambda targets: mixed))

        proof = self.recognise()
        self.assertEqual(("vmadd_address", "vmadd_address_two"), proof.target_tables)

    def test_symlinked_order_directory_is_not_read(self):
        outside = self.scratch / "outside-order"
        self.order_root.rename(outside)
        os.symlink(outside, self.order_root)
        self.assertNotRecognised()
        self.assertEqual([], self.classify_calls)

    def test_local_zip_not_ok_is_a_caller_error(self):
        from vicmap_acquire.batch_plan import LocalZip, LocalZipState

        with self.assertRaises(ValueError):
            self.recognise(local=LocalZip(state=LocalZipState.BAD))

    def test_unsafe_order_id_is_a_caller_error(self):
        from vicmap_acquire import batch_local
        from vicmap_acquire.publish import PublicationVerdict

        for order_id in ("../TRACER1", "TRACER1/x", "", "TRA CER1"):
            with self.subTest(order_id=order_id), self.assertRaises(ValueError):
                batch_local.recognise_published(
                    run_root=self.run_root,
                    artifacts_dir=self.artifacts,
                    order_id=order_id,
                    local=self.local(),
                    classify=self.classify_returning(PublicationVerdict.RESUME),
                    owners=self.owners_returning(ORDER),
                )


class RecognitionFailureTest(_DiscoveredRuns, unittest.TestCase):
    """A database read error fails the order; it never means "reload"."""

    def assertFailsOrder(self, **kwargs):
        from vicmap_acquire.batch_plan import OrderRunStatus, StepFailure
        from vicmap_acquire.evidence import ReasonCode

        with self.assertRaises(StepFailure) as caught:
            self.recognise(**kwargs)
        self.assertIs(ReasonCode.DB_AUDIT_READ_FAILED, caught.exception.reason)
        self.assertIs(OrderRunStatus.FAILED, caught.exception.status)
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def failures(self):
        from vicmap_acquire import audit, staging
        from vicmap_acquire.publish import (
            AuditReadFailed,
            PromotionFailed,
            PublicationValidationMissing,
        )

        return (
            AuditReadFailed(),
            audit.ReadFailed(),
            audit.ConnectionFailed(),
            staging.DatabaseConnectionFailed(),
            PromotionFailed(),
            PublicationValidationMissing(),
            OSError("connection reset"),
            RuntimeError("anything else"),
            ValueError("bad value"),
        )

    def test_classify_errors_fail_the_order(self):
        self.only(OLDER_TS)
        for error in self.failures():
            with self.subTest(error=type(error).__name__):
                self.owner_calls.clear()
                self.assertFailsOrder(classify=self.classify_returning(error))
                self.assertEqual([], self.owner_calls)

    def test_owner_errors_fail_the_order(self):
        self.only(OLDER_TS)
        for error in self.failures():
            with self.subTest(error=type(error).__name__):
                self.assertFailsOrder(owners=self.owners_returning(error))

    def test_newer_run_read_error_is_not_masked_by_older_run(self):
        from vicmap_acquire.publish import AuditReadFailed, PublicationVerdict

        self.assertFailsOrder(
            classify=self.classify_returning(
                {NEWER_TS: AuditReadFailed(), OLDER_TS: PublicationVerdict.RESUME}
            )
        )
        self.assertEqual([NEWER_TS], [call[0] for call in self.classify_calls])

    def test_keyboard_interrupt_is_not_converted(self):
        self.only(OLDER_TS)
        with self.assertRaises(KeyboardInterrupt):
            self.recognise(classify=self.classify_returning(KeyboardInterrupt()))
        with self.assertRaises(KeyboardInterrupt):
            self.recognise(owners=self.owners_returning(KeyboardInterrupt()))



# -- D-167 cleanup and D-168 leftovers ----------------------------------------

RUN_TS = "20261108T225016Z"
STDERR_LOG = "db_load_vmadd_address_20261108t225016z.stderr"
PROOF_NAMES = {"manifest.json", "manifest.json.sha256", "summary.json"}


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _build_published_run(run_directory: Path) -> None:
    """A run folder shaped like the measured OK0VUZ run (RESEARCH Pattern 10)."""

    gdb = run_directory / "gda2020_vicgrid" / "VICMAP_ADDRESS.gdb"
    _write(gdb / "a00000001.gdbtable", b"t" * 5000)
    _write(gdb / "a00000001.gdbtablx", b"x" * 700)
    _write(gdb / "a00000009.spx", b"s" * 1234)
    _write(gdb / "nested" / "deeper" / "timestamps", b"n" * 17)
    _write(run_directory / "Creative Commons Licence.html", b"<html>licence</html>")
    _write(
        run_directory / "VICMAP_ADDRESS_6b1f0c2e-1d1b-4a6e-9a3c-2a8d1d0f2e11.pdf",
        b"%PDF" + b"p" * 900,
    )
    _write(run_directory / "manifest.json", b'{"manifest":true}\n')
    _write(run_directory / "manifest.json.sha256", b"a" * 64 + b"\n")
    _write(run_directory / "summary.json", b'{"summary":true}\n')
    _write(run_directory / STDERR_LOG, b"")


def _oracle_bytes(path: Path) -> int:
    """Independent of the code: ``os.walk`` without following links."""

    total = os.lstat(path).st_size
    if os.path.islink(path) or not os.path.isdir(path):
        return total
    for directory, directories, files in os.walk(path, followlinks=False):
        for name in directories + files:
            total += os.lstat(os.path.join(directory, name)).st_size
    return total


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="batch-cleanup-"))
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        self.run_root = self.scratch / "runs"
        self.order_root = self.run_root / "OK0VUZ"
        self.run_directory = self.order_root / RUN_TS
        _build_published_run(self.run_directory)
        self.outside = self.scratch / "outside"
        self.sentinel = self.outside / "sentinel"
        _write(self.sentinel / "keep-me.txt", b"sentinel bytes")

    def clean(self, order_id="OK0VUZ", run_timestamp=RUN_TS):
        from vicmap_acquire import batch_local

        return batch_local.clean_run_directory(self.run_root, order_id, run_timestamp)

    def removable_bytes(self) -> int:
        return sum(
            _oracle_bytes(self.run_directory / name)
            for name in os.listdir(self.run_directory)
            if name not in PROOF_NAMES and not (
                name.startswith("db_load_") and name.endswith(".stderr")
            )
        )

    def assertRefused(self, **kwargs):
        from vicmap_acquire import batch_local

        before = _tree_state(self.scratch)
        with self.assertRaises(batch_local.CleanupRefused) as caught:
            self.clean(**kwargs)
        self.assertEqual("batch_cleanup_failed", caught.exception.code)
        self.assertEqual("batch_cleanup_failed", str(caught.exception))
        self.assertEqual(before, _tree_state(self.scratch))

    def test_published_run_keeps_only_proof_files_and_load_log(self):
        proof_before = {
            name: (self.run_directory / name).read_bytes()
            for name in PROOF_NAMES | {STDERR_LOG}
        }
        expected = self.removable_bytes()
        self.assertGreater(expected, 7000)

        freed = self.clean()

        self.assertEqual(expected, freed)
        self.assertEqual(PROOF_NAMES | {STDERR_LOG}, set(os.listdir(self.run_directory)))
        for name, data in proof_before.items():
            self.assertEqual(data, (self.run_directory / name).read_bytes())

    def test_cleaning_twice_frees_nothing_more(self):
        self.clean()
        self.assertEqual(0, self.clean())

    def test_keep_names_are_exactly_the_three_proof_files(self):
        from vicmap_acquire import batch_local

        self.assertEqual(frozenset(PROOF_NAMES), batch_local.KEEP_NAMES)

    def test_inner_symlink_to_outside_directory_is_unlinked_not_followed(self):
        os.symlink(self.sentinel, self.run_directory / "evil-dir-link")
        nested = self.run_directory / "gda2020_vicgrid" / "VICMAP_ADDRESS.gdb"
        os.symlink(self.sentinel, nested / "nested-evil-link")
        expected = self.removable_bytes()
        sentinel_before = _tree_state(self.outside)

        self.assertEqual(expected, self.clean())

        self.assertFalse(os.path.lexists(self.run_directory / "evil-dir-link"))
        self.assertEqual(sentinel_before, _tree_state(self.outside))
        self.assertEqual(b"sentinel bytes", (self.sentinel / "keep-me.txt").read_bytes())

    def test_inner_symlink_to_outside_file_is_unlinked_not_followed(self):
        target = self.sentinel / "keep-me.txt"
        os.symlink(target, self.run_directory / "evil-file-link")
        self.clean()
        self.assertFalse(os.path.lexists(self.run_directory / "evil-file-link"))
        self.assertEqual(b"sentinel bytes", target.read_bytes())

    def test_run_directory_that_is_a_symlink_is_refused(self):
        real = self.outside / "real-run"
        self.run_directory.rename(real)
        os.symlink(real, self.run_directory)
        self.assertRefused()
        self.assertTrue((real / "gda2020_vicgrid").is_dir())

    def test_order_directory_that_is_a_symlink_is_refused(self):
        real = self.outside / "real-order"
        self.order_root.rename(real)
        os.symlink(real, self.order_root)
        self.assertRefused()
        self.assertTrue((real / RUN_TS / "gda2020_vicgrid").is_dir())

    def test_run_directory_missing_or_not_a_directory_is_refused(self):
        self.assertRefused(run_timestamp="20261109T000000Z")
        _write(self.order_root / "20261110T000000Z", b"a file")
        self.assertRefused(run_timestamp="20261110T000000Z")
        self.assertRefused(order_id="NOSUCH1")

    def test_malformed_names_are_refused_before_any_filesystem_call(self):
        from unittest import mock

        from vicmap_acquire import batch_local

        cases = [
            ("OK0VUZ", "../x"),
            ("OK0VUZ", "20261108T225016"),
            ("OK0VUZ", "20261108T225016Z/.."),
            ("OK0VUZ", "../" + RUN_TS),
            ("OK0VUZ", ".tmp-" + RUN_TS),
            ("OK0VUZ", ""),
            ("OK0VUZ", None),
            ("OK0/VUZ", RUN_TS),
            ("..", RUN_TS),
            ("../OK0VUZ", RUN_TS),
            ("OK0VUZ/..", RUN_TS),
            ("", RUN_TS),
            (None, RUN_TS),
        ]
        before = _tree_state(self.scratch)
        for order_id, run_timestamp in cases:
            with self.subTest(order_id=order_id, run_timestamp=run_timestamp):
                with mock.patch.object(
                    batch_local.os, "lstat", side_effect=AssertionError("lstat called")
                ), mock.patch.object(
                    batch_local.os, "scandir", side_effect=AssertionError("scandir called")
                ), self.assertRaises(batch_local.CleanupRefused):
                    self.clean(order_id=order_id, run_timestamp=run_timestamp)
        self.assertEqual(before, _tree_state(self.scratch))

    def test_siblings_temp_directories_and_artifacts_are_untouched(self):
        sibling = self.order_root / "20261101T000000Z"
        _build_published_run(sibling)
        temp = self.order_root / f".tmp-{RUN_TS}"
        _write(temp / "partial.gdbtable", b"partial")
        other_order = self.run_root / "OTHER1" / RUN_TS
        _build_published_run(other_order)
        artifacts = self.scratch / "artifacts"
        _write(artifacts / "Order_OK0VUZ.zip", b"zip bytes")
        _write(artifacts / "Order_OK0VUZ.zip.provenance.json", b"{}")
        untouched = [sibling, temp, other_order, artifacts]
        before = {str(path): _tree_state(path) for path in untouched}

        self.clean()

        self.assertEqual(before, {str(path): _tree_state(path) for path in untouched})

    def test_deletion_error_is_reported_as_cleanup_failure(self):
        from unittest import mock

        from vicmap_acquire import batch_local

        for name in ("rmtree", "unlink"):
            with self.subTest(failing=name):
                target = batch_local.shutil if name == "rmtree" else batch_local.os
                with mock.patch.object(
                    target, name, side_effect=PermissionError(13, "denied", "/secret/path")
                ), self.assertRaises(batch_local.CleanupRefused) as caught:
                    self.clean()
                self.assertNotIn("/secret/path", str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)
        self.assertTrue((self.run_directory / "manifest.json").exists())


class LeftoversTest(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="batch-leftovers-"))
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        self.run_root = self.scratch / "runs"
        outside = self.scratch / "outside"
        _write(outside / "big" / "payload.bin", b"b" * 50_000)

        aaa = self.run_root / "AAA111"
        # A cleaned run: proof files and its load log only.
        self.cleaned = aaa / "20261101T000000Z"
        for name in PROOF_NAMES | {STDERR_LOG}:
            _write(self.cleaned / name, b"proof")
        # An uncleaned failed run: the unpacked tree, no summary.json.
        self.failed = aaa / "20261102T000000Z"
        _build_published_run(self.failed)
        (self.failed / "summary.json").unlink()
        # A failed extraction's temp directory.
        self.temp = aaa / ".tmp-20261103T000000Z"
        _write(self.temp / "half.gdbtable", b"h" * 300)
        # An empty run directory holds nothing outside the keep list.
        (aaa / "20261105T000000Z").mkdir()
        # Shapes that are never leftovers.
        _write(aaa / "notes.txt", b"note")
        os.symlink(self.failed, aaa / "20261106T000000Z")
        _write(aaa / ".tmp-not-a-timestamp" / "x", b"x")
        _write(aaa / "not-a-run" / "x", b"x")

        # A run with a link to a large outside tree: counts the link only.
        self.linked = self.run_root / "BBB222" / "20261104T000000Z"
        _build_published_run(self.linked)
        os.symlink(outside / "big", self.linked / "big-link")

        _write(self.run_root / ".batch.lock", b"")
        _write(self.run_root / "stray.txt", b"stray")
        _write(self.run_root / "not-an-order!" / RUN_TS / "x.bin", b"x")
        hidden = outside / "CCC333" / RUN_TS
        _build_published_run(hidden)
        os.symlink(outside / "CCC333", self.run_root / "CCC333")

    def test_lists_uncleaned_runs_and_temp_directories_with_sizes(self):
        from vicmap_acquire import batch_local

        before = _tree_state(self.scratch)

        found = batch_local.leftover_run_directories(self.run_root)

        self.assertEqual(
            (
                batch_local.LeftoverRunDirectory(
                    "AAA111", "20261102T000000Z", "run", _oracle_bytes(self.failed)
                ),
                batch_local.LeftoverRunDirectory(
                    "AAA111", "20261103T000000Z", "temp", _oracle_bytes(self.temp)
                ),
                batch_local.LeftoverRunDirectory(
                    "BBB222", "20261104T000000Z", "run", _oracle_bytes(self.linked)
                ),
            ),
            found,
        )
        self.assertLess(found[2].byte_count, 50_000)
        self.assertEqual(before, _tree_state(self.scratch))

    def test_a_cleaned_run_is_no_longer_listed(self):
        from vicmap_acquire import batch_local

        batch_local.clean_run_directory(self.run_root, "AAA111", "20261102T000000Z")
        listed = [
            (item.order_id, item.run_ts, item.kind)
            for item in batch_local.leftover_run_directories(self.run_root)
        ]
        self.assertEqual(
            [("AAA111", "20261103T000000Z", "temp"), ("BBB222", "20261104T000000Z", "run")],
            listed,
        )

    def test_missing_run_root_lists_nothing(self):
        from vicmap_acquire import batch_local

        self.assertEqual((), batch_local.leftover_run_directories(self.scratch / "absent"))

    def test_walk_is_read_only(self):
        from unittest import mock

        from vicmap_acquire import batch_local

        refuse = AssertionError("write attempted")
        with mock.patch.object(batch_local.shutil, "rmtree", side_effect=refuse), \
                mock.patch.object(batch_local.os, "unlink", side_effect=refuse), \
                mock.patch.object(os, "rename", side_effect=refuse), \
                mock.patch.object(os, "mkdir", side_effect=refuse), \
                mock.patch.object(os, "rmdir", side_effect=refuse):
            found = batch_local.leftover_run_directories(self.run_root)
        self.assertEqual(3, len(found))



# -- D-165, D-166 free-space checks -------------------------------------------


class _FakeUsage:
    """An injected ``disk_usage``: fixed ``free``, records the paths asked."""

    def __init__(self, free: int):
        self.free = free
        self.paths: list[Path] = []

    def __call__(self, path):
        import collections

        self.paths.append(Path(path))
        return collections.namedtuple("usage", "total used free")(10**15, 0, self.free)


class DiskCheckTest(unittest.TestCase):
    MAX_BYTES = 10_737_418_240
    ZIP_BYTES = 233_740_027
    MULTIPLE = 5

    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="batch-disk-"))
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        self.artifacts = self.scratch / "artifacts"
        self.artifacts.mkdir()
        self.run_root = self.scratch / "runs"
        self.run_root.mkdir()

    def test_download_check_boundary_is_inclusive(self):
        from vicmap_acquire import batch_local

        for free, expected in (
            (self.MAX_BYTES - 1, False),
            (self.MAX_BYTES, True),
            (self.MAX_BYTES + 1, True),
        ):
            with self.subTest(free=free):
                usage = _FakeUsage(free)
                self.assertIs(
                    expected,
                    batch_local.download_space_ok(
                        self.artifacts, self.MAX_BYTES, disk_usage=usage
                    ),
                )
                self.assertEqual([self.artifacts], usage.paths)

    def test_unpack_check_uses_multiple_times_real_size_inclusive(self):
        from vicmap_acquire import batch_local

        required = self.ZIP_BYTES * self.MULTIPLE
        self.assertEqual(1_168_700_135, required)
        for free, expected in (
            (required - 1, False),
            (required, True),
            (required + 1, True),
            (self.ZIP_BYTES * 4, False),
        ):
            with self.subTest(free=free):
                usage = _FakeUsage(free)
                self.assertIs(
                    expected,
                    batch_local.unpack_space_ok(
                        self.run_root, self.ZIP_BYTES, self.MULTIPLE, disk_usage=usage
                    ),
                )
                self.assertEqual([self.run_root], usage.paths)

    def test_missing_path_is_measured_at_nearest_existing_ancestor(self):
        from vicmap_acquire import batch_local

        not_yet = self.scratch / "later" / "runs"
        usage = _FakeUsage(10**12)
        self.assertTrue(batch_local.unpack_space_ok(not_yet, 10, 5, disk_usage=usage))
        self.assertEqual([self.scratch], usage.paths)

        usage = _FakeUsage(10**12)
        self.assertEqual(10**12, batch_local.free_bytes(not_yet, disk_usage=usage))
        self.assertEqual([self.scratch], usage.paths)

    def test_dangling_symlink_counts_as_existing(self):
        from vicmap_acquire import batch_local

        link = self.scratch / "dangling"
        os.symlink(self.scratch / "nowhere", link)
        usage = _FakeUsage(1)
        batch_local.free_bytes(link / "child", disk_usage=usage)
        self.assertEqual([link], usage.paths)

    def test_real_disk_usage_is_the_default(self):
        from vicmap_acquire import batch_local

        self.assertEqual(
            shutil.disk_usage(self.run_root).free > 0,
            batch_local.free_bytes(self.run_root) > 0,
        )
        self.assertTrue(batch_local.download_space_ok(self.artifacts, 1))

    def test_non_positive_or_bool_sizes_are_caller_errors(self):
        from vicmap_acquire import batch_local

        usage = _FakeUsage(10**15)
        for bad in (0, -1, True, False, 1.5, "5", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    batch_local.download_space_ok(self.artifacts, bad, disk_usage=usage)
                with self.assertRaises(ValueError):
                    batch_local.unpack_space_ok(self.run_root, bad, 5, disk_usage=usage)
                with self.assertRaises(ValueError):
                    batch_local.unpack_space_ok(self.run_root, 10, bad, disk_usage=usage)
        self.assertEqual([], usage.paths)


class ExtraSpaceCheckTest(unittest.TestCase):
    """Review WR-02: the operator's optional extra mount points."""

    MINIMUM = 53_687_091_200

    def test_no_paths_always_passes_without_measuring(self):
        from vicmap_acquire import batch_local

        usage = _FakeUsage(0)
        self.assertTrue(batch_local.extra_space_ok((), None, disk_usage=usage))
        self.assertEqual([], usage.paths)

    def test_every_path_is_measured_as_given_and_the_boundary_is_inclusive(self):
        from vicmap_acquire import batch_local

        paths = (Path("/mnt/c"), Path("/mnt/d"))
        for free, expected in (
            (self.MINIMUM - 1, False),
            (self.MINIMUM, True),
            (self.MINIMUM + 1, True),
        ):
            with self.subTest(free=free):
                usage = _FakeUsage(free)
                self.assertIs(
                    expected,
                    batch_local.extra_space_ok(paths, self.MINIMUM, disk_usage=usage),
                )
                # No nearest-ancestor fallback: the configured paths only.
                expected_paths = list(paths) if expected else [paths[0]]
                self.assertEqual(expected_paths, usage.paths)

    def test_one_short_path_fails_the_check(self):
        from vicmap_acquire import batch_local

        frees = {Path("/mnt/c"): 10**15, Path("/mnt/d"): 1}

        def usage(path):
            import collections

            return collections.namedtuple("usage", "total used free")(0, 0, frees[path])

        self.assertFalse(
            batch_local.extra_space_ok(tuple(frees), self.MINIMUM, disk_usage=usage)
        )

    def test_a_path_that_cannot_be_measured_fails_closed(self):
        from vicmap_acquire import batch_local

        def usage(path):
            raise FileNotFoundError(path)

        self.assertFalse(
            batch_local.extra_space_ok((Path("/gone"),), self.MINIMUM, disk_usage=usage)
        )

    def test_a_bad_minimum_with_paths_is_a_caller_error(self):
        from vicmap_acquire import batch_local

        for bad in (None, 0, -1, True, 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    batch_local.extra_space_ok(
                        (Path("/mnt/c"),), bad, disk_usage=_FakeUsage(10**15)
                    )


if __name__ == "__main__":
    unittest.main()
