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


if __name__ == "__main__":
    unittest.main()
