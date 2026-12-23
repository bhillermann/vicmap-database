"""D-99 regression for the four v0.1 loaders plus ``[inventory]`` validation."""

from __future__ import annotations

import dataclasses
import tempfile
import tomllib
import unittest
from pathlib import Path

import read_mailbox
from read_mailbox import AcquisitionFailure, InventoryRunConfig
from vicmap_acquire import config as shared_config
from vicmap_acquire.config import OperatorZipConfig


REPO_ROOT = Path(__file__).resolve().parent.parent
SHIPPED = (REPO_ROOT / "vicmap.toml").read_text(encoding="utf-8")

_MARGIN_LINE = "expiry_margin_seconds = 3600"
_RETENTION_LINE = "link_retention_days = 15"
_REPORT_DIR_LINE = 'report_dir = "reports"'
_LOOKBACK_LINE = "lookback_days = 15"
_ORDER_IDS_LINE = 'allowed_order_ids = ["OK0VUZ"]'

_V01_LOADERS = (
    read_mailbox.load_config,
    read_mailbox.load_discovery_config,
    read_mailbox.load_database_config,
)


def _replace_once(text: str, old: str, new: str) -> str:
    """Single replacement that fails loudly if vicmap.toml has drifted."""

    if text.count(old) != 1:
        raise AssertionError(f"anchor must occur exactly once: {old!r}")
    return text.replace(old, new)


def _without_inventory_block(text: str) -> str:
    index = text.index("[inventory]")
    if text.count("[inventory]") != 1:
        raise AssertionError("[inventory] must occur exactly once")
    return text[:index]


class _ConfigCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / "vicmap.toml"

    def write(self, text: str) -> Path:
        self.path.write_text(text, encoding="utf-8")
        return self.path

    def assertConfigInvalid(self, loader, text: str) -> None:
        path = self.write(text)
        with self.assertRaises(AcquisitionFailure) as caught:
            loader(path)
        self.assertEqual("config_invalid", caught.exception.code)


class SharedConfigRegressionTest(_ConfigCase):
    def test_shipped_vicmap_toml_loads_through_all_four_loaders(self):
        path = REPO_ROOT / "vicmap.toml"

        mailbox = read_mailbox.load_config(path)
        discovery = read_mailbox.load_discovery_config(path)
        database = read_mailbox.load_database_config(path)
        inventory = read_mailbox.load_inventory_config(path)

        self.assertEqual(("OK0VUZ",), discovery.allowed_order_ids)
        self.assertEqual(15, mailbox.lookback_days)
        self.assertEqual(200, discovery.max_compression_ratio)
        self.assertEqual("vicmap_reader", database.reader_user)
        self.assertEqual(3600, inventory.expiry_margin_seconds)
        self.assertEqual(15, inventory.link_retention_days)
        self.assertEqual("reports", inventory.report_root.name)
        self.assertEqual(REPO_ROOT.resolve(), inventory.report_root.parent)
        # Review WR-06: the inventory carries the same [download] URL policy.
        self.assertEqual(mailbox.allowed_hosts, inventory.allowed_hosts)
        self.assertEqual(mailbox.allowed_url_prefixes, inventory.allowed_url_prefixes)

    def test_removing_inventory_block_leaves_v01_loaders_unchanged(self):
        path = self.write(SHIPPED)
        six_section = [loader(path) for loader in _V01_LOADERS]

        path = self.write(_without_inventory_block(SHIPPED))
        five_section = [loader(path) for loader in _V01_LOADERS]

        self.assertEqual(six_section, five_section)
        with self.assertRaises(AcquisitionFailure) as caught:
            read_mailbox.load_inventory_config(path)
        self.assertEqual("config_invalid", caught.exception.code)

    def test_unknown_top_level_section_is_rejected_by_all_four_loaders(self):
        text = SHIPPED + "\n[extra]\nkey = 1\n"
        for loader in (*_V01_LOADERS, read_mailbox.load_inventory_config):
            with self.subTest(loader=loader.__name__):
                self.assertConfigInvalid(loader, text)

    def test_extra_key_in_inventory_only_breaks_the_inventory_loader(self):
        text = _replace_once(SHIPPED, _REPORT_DIR_LINE, _REPORT_DIR_LINE + "\nextra_key = 1")
        path = self.write(text)

        for loader in _V01_LOADERS:
            with self.subTest(loader=loader.__name__):
                loader(path)
        self.assertConfigInvalid(read_mailbox.load_inventory_config, text)


class InventoryConfigValidationTest(_ConfigCase):
    def _load_inventory(self, text: str) -> InventoryRunConfig:
        return read_mailbox.load_inventory_config(self.write(text))

    def test_expiry_margin_accepts_the_bounds(self):
        for value in (0, 3600, 604800):
            with self.subTest(value=value):
                # D-107: retention must exceed the margin, so widen it for the
                # 7-day margin bound.
                text = _replace_once(
                    SHIPPED, _MARGIN_LINE, f"expiry_margin_seconds = {value}"
                )
                text = _replace_once(text, _RETENTION_LINE, "link_retention_days = 8")
                self.assertEqual(value, self._load_inventory(text).expiry_margin_seconds)

    def test_expiry_margin_rejects_out_of_range_and_wrong_types(self):
        for literal in ("-1", "604801", "true", "3600.0", '"3600"'):
            with self.subTest(literal=literal):
                text = _replace_once(
                    SHIPPED, _MARGIN_LINE, f"expiry_margin_seconds = {literal}"
                )
                self.assertConfigInvalid(read_mailbox.load_inventory_config, text)

    def test_report_dir_accepts_relative_reports_directories(self):
        for value in ("reports", "nested/reports"):
            with self.subTest(value=value):
                text = _replace_once(SHIPPED, _REPORT_DIR_LINE, f'report_dir = "{value}"')
                config = self._load_inventory(text)
                self.assertEqual("reports", config.report_root.name)
                self.assertEqual(
                    (self.root.resolve() / value).resolve(), config.report_root
                )

    def test_report_dir_rejects_unsafe_values(self):
        for value in ("/abs/reports", "../reports", "./reports", "reports/..", "report", "", " reports"):
            with self.subTest(value=value):
                text = _replace_once(SHIPPED, _REPORT_DIR_LINE, f'report_dir = "{value}"')
                self.assertConfigInvalid(read_mailbox.load_inventory_config, text)

    def test_report_dir_rejects_a_symlink_escape_out_of_the_config_root(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (self.root / "linked").symlink_to(outside.name, target_is_directory=True)
        text = _replace_once(SHIPPED, _REPORT_DIR_LINE, 'report_dir = "linked/reports"')
        self.assertConfigInvalid(read_mailbox.load_inventory_config, text)

    def test_inventory_run_config_has_no_lookback_or_order_allowlist_field(self):
        names = {field.name for field in dataclasses.fields(InventoryRunConfig)}
        self.assertNotIn("lookback_days", names)
        self.assertNotIn("allowed_order_ids", names)

    def test_lookback_and_order_allowlist_do_not_influence_the_config(self):
        first = self._load_inventory(SHIPPED)
        varied = _replace_once(SHIPPED, _LOOKBACK_LINE, "lookback_days = 3660")
        varied = _replace_once(
            varied, _ORDER_IDS_LINE, 'allowed_order_ids = ["ZZZ999", "AAA111"]'
        )
        second = self._load_inventory(varied)
        self.assertEqual(first, second)

    def _valid(self, **overrides) -> InventoryRunConfig:
        values = dict(
            mailbox="automations@vegetationlink.com.au",
            folder="Inbox",
            allowed_senders=("noreply@datashare.maps.vic.gov.au",),
            required_authentication_results=("dkim", "dmarc", "compauth"),
            allow_order_id_mismatch=False,
            fingerprint_hex_chars=16,
            expiry_margin_seconds=3600,
            report_root=self.root.resolve() / "reports",
            link_retention_days=7,
            allowed_hosts=("s3.ap-southeast-2.amazonaws.com",),
            allowed_url_prefixes=(
                "https://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/",
            ),
        )
        values.update(overrides)
        return InventoryRunConfig(**values)

    def test_validate_inventory_policy_accepts_a_valid_config(self):
        read_mailbox.validate_inventory_policy(self._valid())

    def test_validate_inventory_policy_rejects_directly_constructed_bad_configs(self):
        cases = {
            "relative report_root": {"report_root": Path("reports")},
            "report_root named artifacts": {"report_root": self.root.resolve() / "artifacts"},
            "fingerprint_hex_chars 7": {"fingerprint_hex_chars": 7},
            "no dkim": {"required_authentication_results": ("dmarc", "compauth")},
            "margin above ceiling": {"expiry_margin_seconds": 604801},
            "non-Inbox folder": {"folder": "Archive"},
            "no senders": {"allowed_senders": ()},
            "no allowed hosts": {"allowed_hosts": ()},
            "no url prefixes": {"allowed_url_prefixes": ()},
            "http url prefix": {
                "allowed_url_prefixes": (
                    "http://s3.ap-southeast-2.amazonaws.com/cl-isd-prd-datashare-s3-delivery/",
                )
            },
            "prefix host not allowed": {
                "allowed_url_prefixes": ("https://other.example/cl-isd-prd-datashare-s3-delivery/",)
            },
            "uppercase host": {"allowed_hosts": ("S3.ap-southeast-2.amazonaws.com",)},
        }
        for label, overrides in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(AcquisitionFailure) as caught:
                    read_mailbox.validate_inventory_policy(self._valid(**overrides))
                self.assertEqual("config_invalid", caught.exception.code)


class LinkRetentionConfigTest(_ConfigCase):
    def _load(self, text: str) -> InventoryRunConfig:
        return read_mailbox.load_inventory_config(self.write(text))

    def _valid(self, **overrides) -> InventoryRunConfig:
        return dataclasses.replace(self._load(SHIPPED), **overrides)

    def test_shipped_value_is_fifteen_and_v01_loaders_still_load(self):
        path = self.write(SHIPPED)
        self.assertEqual(15, read_mailbox.load_inventory_config(path).link_retention_days)
        for loader in _V01_LOADERS:
            with self.subTest(loader=loader.__name__):
                loader(path)

    def test_accepts_the_bounds(self):
        for value in (1, 7, 90):
            with self.subTest(value=value):
                text = _replace_once(SHIPPED, _RETENTION_LINE, f"link_retention_days = {value}")
                self.assertEqual(value, self._load(text).link_retention_days)

    def test_rejects_out_of_range_and_wrong_types(self):
        for literal in ("0", "91", "-1", "true", "7.0", '"7"'):
            with self.subTest(literal=literal):
                text = _replace_once(SHIPPED, _RETENTION_LINE, f"link_retention_days = {literal}")
                self.assertConfigInvalid(read_mailbox.load_inventory_config, text)

    def test_retention_must_exceed_the_margin(self):
        tight = _replace_once(SHIPPED, _RETENTION_LINE, "link_retention_days = 1")
        refused = _replace_once(tight, _MARGIN_LINE, "expiry_margin_seconds = 86400")
        self.assertConfigInvalid(read_mailbox.load_inventory_config, refused)
        accepted = _replace_once(tight, _MARGIN_LINE, "expiry_margin_seconds = 86399")
        self.assertEqual(86399, self._load(accepted).expiry_margin_seconds)

    def test_missing_key_is_config_invalid(self):
        text = _replace_once(SHIPPED, _RETENTION_LINE + "\n", "")
        self.assertConfigInvalid(read_mailbox.load_inventory_config, text)

    def test_extra_key_is_still_config_invalid(self):
        text = _replace_once(SHIPPED, _RETENTION_LINE, _RETENTION_LINE + "\nextra_key = 1")
        self.assertConfigInvalid(read_mailbox.load_inventory_config, text)

    def test_validate_inventory_policy_rejects_direct_construction_bypasses(self):
        read_mailbox.validate_inventory_policy(self._valid())
        cases = {
            "zero": {"link_retention_days": 0},
            "above ceiling": {"link_retention_days": 91},
            "bool": {"link_retention_days": True},
            "float": {"link_retention_days": 7.0},
            "equal to margin": {"link_retention_days": 1, "expiry_margin_seconds": 86400},
            "below margin": {"link_retention_days": 1, "expiry_margin_seconds": 604800},
        }
        for label, overrides in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(AcquisitionFailure) as caught:
                    read_mailbox.validate_inventory_policy(self._valid(**overrides))
                self.assertEqual("config_invalid", caught.exception.code)


def _with_operator_zips(text: str, body: str) -> str:
    """``text`` plus a trailing ``[operator_zips]`` table holding ``body``."""

    return text.rstrip("\n") + "\n\n[operator_zips]\n" + body + "\n"


def _drop_dir_line(value) -> str:
    if isinstance(value, str):
        return f'drop_dir = "{value}"'
    return f"drop_dir = {value}"


class OperatorZipsConfigTest(_ConfigCase):
    """D-135/D-152: the optional [operator_zips] drop_dir and its loader."""

    def setUp(self):
        super().setUp()
        # A sibling of the config root: absolute, outside artifacts/, runs/
        # and reports/, and never a real operator folder.
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.drop_dir = Path(outside.name).resolve() / "drop"
        self.drop_dir.mkdir()

    def _load_zip_config(self, text: str) -> OperatorZipConfig:
        path = self.write(text)
        discovery = read_mailbox.load_discovery_config(path)
        inventory = read_mailbox.load_inventory_config(path)
        return shared_config.load_operator_zip_config(
            path,
            artifacts_dir=discovery.artifacts_dir,
            run_root=discovery.run_root,
            report_root=inventory.report_root,
        )

    def _assert_zip_config_refused(self, text: str, code: str = "config_invalid"):
        with self.assertRaises(AcquisitionFailure) as caught:
            self._load_zip_config(text)
        self.assertEqual(code, caught.exception.code)
        return caught.exception

    # -- loader half (Task 1) ------------------------------------------------

    def test_every_existing_loader_tolerates_the_section_unchanged(self):
        loaders = (*_V01_LOADERS, read_mailbox.load_inventory_config)
        path = self.write(SHIPPED)
        without = [loader(path) for loader in loaders]

        path = self.write(_with_operator_zips(SHIPPED, _drop_dir_line(str(self.drop_dir))))
        with_section = [loader(path) for loader in loaders]

        self.assertEqual(without, with_section)

    def test_the_configured_drop_dir_loads(self):
        text = _with_operator_zips(SHIPPED, _drop_dir_line(str(self.drop_dir)))

        self.assertEqual(
            OperatorZipConfig(drop_dir=Path(str(self.drop_dir))), self._load_zip_config(text)
        )

    def test_the_shipped_file_has_no_section_and_refuses_as_not_configured(self):
        self.assertNotIn("operator_zips", tomllib.loads(SHIPPED))
        shipped = REPO_ROOT / "vicmap.toml"
        discovery = read_mailbox.load_discovery_config(shipped)
        inventory = read_mailbox.load_inventory_config(shipped)

        with self.assertRaises(AcquisitionFailure) as caught:
            shared_config.load_operator_zip_config(
                shipped,
                artifacts_dir=discovery.artifacts_dir,
                run_root=discovery.run_root,
                report_root=inventory.report_root,
            )

        self.assertEqual("zip_drop_dir_not_configured", caught.exception.code)
        self.assertEqual("configuration", caught.exception.failure["stage"])

    def test_a_copy_without_the_section_refuses_as_not_configured(self):
        self._assert_zip_config_refused(SHIPPED, "zip_drop_dir_not_configured")

    def test_an_invalid_shared_section_is_still_config_invalid_first(self):
        text = _with_operator_zips(SHIPPED, _drop_dir_line(str(self.drop_dir)))
        text = _replace_once(text, _LOOKBACK_LINE, "lookback_days = 0")
        with self.assertRaises(AcquisitionFailure) as caught:
            shared_config.load_operator_zip_config(
                self.write(text),
                artifacts_dir=self.root / "artifacts",
                run_root=self.root / "runs",
                report_root=self.root / "reports",
            )
        self.assertEqual("config_invalid", caught.exception.code)

    # -- validation half (Task 2) --------------------------------------------

    def test_unsafe_drop_dir_strings_are_config_invalid(self):
        for value in (
            "drop",
            "./drop",
            "/abs/./drop",
            "/abs/../drop",
            "/abs//drop",
            "/abs/drop/",
            "/",
            "",
            " /abs/drop",
            f"{self.drop_dir}/",
            f"{self.drop_dir}/.",
        ):
            with self.subTest(value=value):
                self._assert_zip_config_refused(
                    _with_operator_zips(SHIPPED, _drop_dir_line(value))
                )

    def test_wrong_shapes_are_config_invalid(self):
        cases = {
            "not a string": _with_operator_zips(SHIPPED, _drop_dir_line(123)),
            "a list": _with_operator_zips(SHIPPED, f'drop_dir = ["{self.drop_dir}"]'),
            "extra key": _with_operator_zips(
                SHIPPED, _drop_dir_line(str(self.drop_dir)) + "\nmode = 1"
            ),
            "missing key": _with_operator_zips(SHIPPED, "mode = 1"),
            "empty table": _with_operator_zips(SHIPPED, ""),
            # A bare key before the first table header is a top-level value.
            "not a table": "operator_zips = 1\n" + SHIPPED,
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                self._assert_zip_config_refused(text)

    def test_a_symlinked_drop_dir_is_config_invalid(self):
        link = self.drop_dir.parent / "link"
        link.symlink_to(self.drop_dir, target_is_directory=True)

        self._assert_zip_config_refused(_with_operator_zips(SHIPPED, _drop_dir_line(str(link))))

    def test_an_existing_regular_file_is_config_invalid(self):
        regular = self.drop_dir.parent / "a-file"
        regular.write_text("not a directory\n", encoding="utf-8")

        self._assert_zip_config_refused(
            _with_operator_zips(SHIPPED, _drop_dir_line(str(regular)))
        )

    def test_a_drop_dir_overlapping_the_pipeline_directories_is_config_invalid(self):
        # D-152 / RESEARCH Pitfall 2: an overlap would let the verified move
        # delete the pipeline's own output.
        root = self.root.resolve()
        overlapping = (
            root / "artifacts",
            root / "artifacts" / "drop",
            root,
            root / "runs",
            root / "runs" / "x",
            root / "reports",
            root / "reports" / "x",
        )
        for create in (False, True):
            if create:
                for name in ("artifacts", "runs", "reports"):
                    (root / name).mkdir(exist_ok=True)
            for value in overlapping:
                with self.subTest(created=create, value=value.relative_to(root.parent)):
                    self._assert_zip_config_refused(
                        _with_operator_zips(SHIPPED, _drop_dir_line(str(value)))
                    )

    def test_a_drop_dir_resolving_into_artifacts_through_a_parent_link_is_refused(self):
        artifacts = self.root.resolve() / "artifacts"
        artifacts.mkdir()
        parent_link = self.drop_dir.parent / "parent-link"
        parent_link.symlink_to(artifacts, target_is_directory=True)

        self._assert_zip_config_refused(
            _with_operator_zips(SHIPPED, _drop_dir_line(str(parent_link / "drop")))
        )

    def test_a_sibling_and_a_not_yet_existing_directory_are_accepted(self):
        sibling = self.root.resolve() / "drop"
        sibling.mkdir()
        later = self.drop_dir.parent / "later" / "drop"
        for value in (sibling, later):
            with self.subTest(value=value.name):
                config = self._load_zip_config(
                    _with_operator_zips(SHIPPED, _drop_dir_line(str(value)))
                )
                self.assertEqual(OperatorZipConfig(drop_dir=value), config)
        self.assertFalse(later.exists())

    def test_validate_operator_zip_policy_rejects_direct_construction_bypasses(self):
        root = self.root.resolve()
        directories = dict(
            artifacts_dir=root / "artifacts",
            run_root=root / "runs",
            report_root=root / "reports",
        )
        shared_config.validate_operator_zip_policy(
            OperatorZipConfig(drop_dir=self.drop_dir), **directories
        )
        for label, value in {
            "artifacts": root / "artifacts",
            "inside runs": root / "runs" / "x",
            "containing all three": root,
            "relative": Path("drop"),
            "a string": str(self.drop_dir),
        }.items():
            with self.subTest(case=label):
                with self.assertRaises(AcquisitionFailure) as caught:
                    shared_config.validate_operator_zip_policy(
                        OperatorZipConfig(drop_dir=value), **directories
                    )
                self.assertEqual("config_invalid", caught.exception.code)

    def test_the_tracked_file_mentions_the_section_only_in_comments(self):
        lines = [line for line in SHIPPED.splitlines() if "operator_zips" in line]
        self.assertTrue(lines, "vicmap.toml should document the optional section")
        for line in lines:
            self.assertTrue(line.startswith("#"), line)
        self.assertNotIn("[operator_zips]", SHIPPED)
        self.assertEqual(
            [
                "batch",
                "database",
                "database_disk",
                "discovery",
                "download",
                "extraction",
                "inventory",
                "mailbox",
                "scheduled",
            ],
            sorted(tomllib.loads(SHIPPED)),
        )
        self.assertNotIn("drop_dir =", SHIPPED)



_BATCH_LINE = "free_space_multiple = 5"


def _without_batch_block(text: str) -> str:
    """``text`` minus the shipped ``[batch]`` table (it is the last one)."""

    if text.count("[batch]") != 1 or text.count(_BATCH_LINE) != 1:
        raise AssertionError("[batch] must occur exactly once")
    stripped = text.replace("[batch]\n" + _BATCH_LINE + "\n", "")
    if "[batch]" in stripped:
        raise AssertionError("[batch] must be the last table, holding one key")
    return stripped


class BatchConfigTest(_ConfigCase):
    """D-165: the [batch] section, tolerated by every loader."""

    _ALL_LOADERS = (*_V01_LOADERS, read_mailbox.load_inventory_config)

    def test_shipped_file_loads_free_space_multiple_five(self):
        self.assertEqual(
            shared_config.BatchConfig(free_space_multiple=5),
            shared_config.load_batch_config(REPO_ROOT / "vicmap.toml"),
        )
        self.assertEqual({"free_space_multiple": 5}, tomllib.loads(SHIPPED)["batch"])

    def test_every_existing_loader_is_unchanged_with_and_without_the_section(self):
        with_path = self.root / "with.toml"
        with_path.write_text(SHIPPED, encoding="utf-8")
        without_path = self.root / "without.toml"
        without_path.write_text(_without_batch_block(SHIPPED), encoding="utf-8")
        self.assertNotIn("batch", tomllib.loads(without_path.read_text(encoding="utf-8")))

        for loader in self._ALL_LOADERS:
            with self.subTest(loader=loader.__name__):
                self.assertEqual(loader(with_path), loader(without_path))

        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        drop = Path(outside.name).resolve() / "drop"
        drop.mkdir()
        zip_configs = []
        for path in (with_path, without_path):
            path.write_text(
                path.read_text(encoding="utf-8").rstrip("\n")
                + f'\n\n[operator_zips]\ndrop_dir = "{drop}"\n',
                encoding="utf-8",
            )
            discovery = read_mailbox.load_discovery_config(path)
            inventory = read_mailbox.load_inventory_config(path)
            zip_configs.append(
                shared_config.load_operator_zip_config(
                    path,
                    artifacts_dir=discovery.artifacts_dir,
                    run_root=discovery.run_root,
                    report_root=inventory.report_root,
                )
            )
        self.assertEqual(zip_configs[0], zip_configs[1])

    def test_missing_section_is_config_invalid(self):
        self.assertConfigInvalid(shared_config.load_batch_config, _without_batch_block(SHIPPED))

    def test_bad_shapes_are_config_invalid(self):
        base = _without_batch_block(SHIPPED).rstrip("\n")
        cases = {
            "extra key": "\n\n[batch]\nfree_space_multiple = 5\nextra = 1\n",
            "missing key": "\n\n[batch]\n",
            "bool": "\n\n[batch]\nfree_space_multiple = true\n",
            "float": "\n\n[batch]\nfree_space_multiple = 5.0\n",
            "string": '\n\n[batch]\nfree_space_multiple = "5"\n',
            "zero": "\n\n[batch]\nfree_space_multiple = 0\n",
            "too large": "\n\n[batch]\nfree_space_multiple = 101\n",
            "negative": "\n\n[batch]\nfree_space_multiple = -5\n",
            "array": "\n\n[batch]\nfree_space_multiple = [5]\n",
        }
        for label, tail in cases.items():
            with self.subTest(case=label):
                self.assertConfigInvalid(shared_config.load_batch_config, base + tail)
        with self.subTest(case="not a table"):
            self.assertConfigInvalid(
                shared_config.load_batch_config, "batch = 5\n" + base + "\n"
            )

    def test_bounds_are_inclusive(self):
        base = _without_batch_block(SHIPPED).rstrip("\n")
        for value in (1, 100):
            with self.subTest(value=value):
                path = self.write(base + f"\n\n[batch]\nfree_space_multiple = {value}\n")
                self.assertEqual(
                    shared_config.BatchConfig(free_space_multiple=value),
                    shared_config.load_batch_config(path),
                )

    # -- review WR-02: the optional extra free-space keys ----------------

    def _extra_space(self, lines: str):
        base = _without_batch_block(SHIPPED).rstrip("\n")
        return base + "\n\n[batch]\nfree_space_multiple = 5\n" + lines

    def test_extra_free_space_keys_load_together(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        second = Path(other.name).resolve()
        path = self.write(
            self._extra_space(
                f'free_space_check_paths = ["{self.root}", "{second}"]\n'
                "min_free_bytes = 53687091200\n"
            )
        )
        self.assertEqual(
            shared_config.BatchConfig(
                free_space_multiple=5,
                free_space_check_paths=(Path(str(self.root)), second),
                min_free_bytes=53687091200,
            ),
            shared_config.load_batch_config(path),
        )

    def test_the_extra_keys_are_optional_and_default_to_no_check(self):
        config = shared_config.load_batch_config(REPO_ROOT / "vicmap.toml")
        self.assertEqual((), config.free_space_check_paths)
        self.assertIsNone(config.min_free_bytes)

    def test_bad_extra_free_space_shapes_are_config_invalid(self):
        missing = self.root / "no-such-directory"
        a_file = self.root / "a-file"
        a_file.write_text("", encoding="utf-8")
        good_paths = f'free_space_check_paths = ["{self.root}"]\n'
        good_minimum = "min_free_bytes = 1024\n"
        cases = {
            "paths without minimum": good_paths,
            "minimum without paths": good_minimum,
            "relative path": 'free_space_check_paths = ["mnt/c"]\n' + good_minimum,
            "dot-dot part": f'free_space_check_paths = ["{self.root}/../x"]\n' + good_minimum,
            "trailing slash": f'free_space_check_paths = ["{self.root}/"]\n' + good_minimum,
            "missing directory": f'free_space_check_paths = ["{missing}"]\n' + good_minimum,
            "a file": f'free_space_check_paths = ["{a_file}"]\n' + good_minimum,
            "duplicate": (
                f'free_space_check_paths = ["{self.root}", "{self.root}"]\n' + good_minimum
            ),
            "empty list": "free_space_check_paths = []\n" + good_minimum,
            "not a list": f'free_space_check_paths = "{self.root}"\n' + good_minimum,
            "minimum zero": good_paths + "min_free_bytes = 0\n",
            "minimum bool": good_paths + "min_free_bytes = true\n",
            "minimum float": good_paths + "min_free_bytes = 1.5\n",
            "minimum too large": good_paths + f"min_free_bytes = {1024**5 + 1}\n",
            "unknown key alongside": good_paths + good_minimum + "extra = 1\n",
        }
        for label, lines in cases.items():
            with self.subTest(case=label):
                self.assertConfigInvalid(
                    shared_config.load_batch_config, self._extra_space(lines)
                )

    def test_unknown_top_level_section_is_still_rejected_by_every_loader(self):
        text = SHIPPED + "\n[extra]\nkey = 1\n"
        for loader in (*self._ALL_LOADERS, shared_config.load_batch_config):
            with self.subTest(loader=loader.__name__):
                self.assertConfigInvalid(loader, text)

    def test_a_broken_shared_section_still_fails_the_batch_loader(self):
        text = _replace_once(SHIPPED, _LOOKBACK_LINE, 'lookback_days = "15"')
        self.assertConfigInvalid(shared_config.load_batch_config, text)


if __name__ == "__main__":
    unittest.main()
