"""Shared ``vicmap.toml`` loading and policy validation, with no network code.

Holds the ``[mailbox]``/``[download]`` contract (``load_config``,
``validate_acquisition_policy``) and the ``[inventory]`` contract
(``load_inventory_config``, ``validate_inventory_policy``) that
``read_mailbox`` re-exports, plus the optional ``[operator_zips]`` contract
(``load_operator_zip_config``, ``validate_operator_zip_policy``, D-152).
Review WR-07: ``run_baseline.py --inventory-only`` imports its
configuration from here rather than from ``read_mailbox``, which imports ``download`` and ``requests`` at module
level, so the inventory process never loads the downloader (INV-06). This
module must not import ``read_mailbox``, ``download``, ``requests`` or any
database driver; ``tests/test_run_baseline.py`` checks that transitively.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from vicmap_acquire.evidence import ReasonCode, SafeFailure
from vicmap_acquire.origin import _AUTH_METHODS, DEFAULT_TRUSTED_AUTHSERV_IDS
from vicmap_acquire.url_policy import normalize_url_prefix as _normalize_url_prefix


_MAILBOX_KEYS = {
    "address",
    "folder",
    "allowed_senders",
    "allowed_order_ids",
    "lookback_days",
    "allow_order_id_mismatch",
    "required_authentication_results",
}
# D-106: optional so the four v0.1 CLIs keep loading an older vicmap.toml.
_MAILBOX_OPTIONAL_KEYS = frozenset({"trusted_authserv_ids"})
_DOWNLOAD_KEYS = {
    "allowed_hosts",
    "max_bytes",
    "connect_timeout_seconds",
    "read_timeout_seconds",
    "progress_interval_seconds",
    "max_redirects",
    "fingerprint_hex_chars",
    "output_dir",
    "allowed_url_prefixes",
}
_ORDER_ID = re.compile(r"[A-Za-z0-9]+")
_HOSTNAME = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
_INVENTORY_KEYS = {"expiry_margin_seconds", "link_retention_days", "report_dir"}
# D-152: sections load_config tolerates but never reads; each has its own loader.
_OPTIONAL_SECTIONS = frozenset(
    {"inventory", "operator_zips", "batch", "scheduled", "notify", "database_disk"}
)
_OPERATOR_ZIP_KEYS = frozenset({"drop_dir"})
# D-165: the batch's unpack check; 1..100 is a typo guard (OK0VUZ measured 4.18).
_BATCH_REQUIRED_KEYS = frozenset({"free_space_multiple"})
# Review WR-02/IN-03: optional keys, so a new knob never breaks an existing
# vicmap.toml. The two extra free-space keys come together or not at all.
_BATCH_FREE_SPACE_KEYS = frozenset({"free_space_check_paths", "min_free_bytes"})
_BATCH_OPTIONAL_KEYS = _BATCH_FREE_SPACE_KEYS
_FREE_SPACE_MULTIPLE_BOUNDS = (1, 100)
# D-211: the scheduled run's retention and escalation policy. Every key is
# required and none has a code default: the defaults live in vicmap.toml.
_SCHEDULED_KEYS = frozenset(
    {
        "keep_superseded",
        "report_retention_days",
        "staging_retention_days",
        "run_retention_days",
        "standing_escalation_days",
    }
)
_KEEP_SUPERSEDED_BOUNDS = (0, 100)
# 3650 is prune_staging's own --older-than ceiling, so a staging value can
# never produce an argv that prune_staging rejects.
_RETENTION_DAYS_BOUNDS = (1, 3650)
_STANDING_ESCALATION_DAYS_BOUNDS = (1, 365)
# 1 byte to 1 PiB; the upper bound is a typo guard.
_MIN_FREE_BYTES_BOUNDS = (1, 1024**5)
# D-107: link_retention_days is bounded 1..90. The upper bound is a typo guard,
# not a claim about the vendor's real retention (measured in Phase 9).
_LINK_RETENTION_DAYS_BOUNDS = (1, 90)
# D-236, D-247, NOTIF-02: the failure notifier's own settings. Every key is
# required; the shipped vicmap.toml documents the table but leaves it
# commented, so a host that never enables notifications sends nothing.
_NOTIFY_KEYS = frozenset({"recipients", "label", "renotify_days"})
# A plain address only: no display name, no space, no CR or LF, one @, a dotted
# domain. Stricter than _strict_email because it ends up in a To: header, and
# shaped to what Graph's sendMail accepts (WR-04): dot-separated local atoms (no
# leading, trailing or doubled dot), domain labels that start and end with a
# letter or digit, and a final label that starts with a letter (so "a@1.2" and
# "a@x.c-" are refused). The text is a plain POSIX ERE with no lookaround so
# nix/module.nix can carry the identical pattern for builtins.match; the
# local-part length (at most 64) is checked separately in both places because
# an ERE cannot bound it across the dots. tests/test_notify_recipient_pattern.py
# keeps the two copies in step.
_NOTIFY_RECIPIENT_PATTERN = (
    r"[A-Za-z0-9_%+-]+(\.[A-Za-z0-9_%+-]+)*"
    r"@([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z][A-Za-z0-9-]{0,61}[A-Za-z0-9]"
)
_NOTIFY_RECIPIENT = re.compile(_NOTIFY_RECIPIENT_PATTERN)
_MAX_NOTIFY_RECIPIENT_LOCAL_LENGTH = 64
_NOTIFY_LABEL = re.compile(r"[a-z0-9-]{1,32}")
_MAX_NOTIFY_RECIPIENTS = 10
_MAX_NOTIFY_RECIPIENT_LENGTH = 254
# D-247: 3 days is the shipped default (rendered by the module); 1..365 is a
# typo guard.
_RENOTIFY_DAYS_BOUNDS = (1, 365)
# D-259: the database disk gate. Each mode loads exactly its own keys.
_DATABASE_DISK_KEYS = MappingProxyType(
    {
        "off": frozenset({"mode"}),
        "local": frozenset({"mode", "paths", "multiple", "min_free_bytes"}),
        "system_stats": frozenset({"mode", "mount_point", "multiple", "min_free_bytes"}),
        "budget": frozenset({"mode", "multiple", "max_database_bytes"}),
    }
)
# D-261: the budget ceiling is an operator-chosen number of bytes, 1 byte to
# 1 PiB. The upper bound is a typo guard (a ceiling in the wrong unit), not a
# limit anyone is expected to approach.
_MAX_DATABASE_BYTES_BOUNDS = (1, 1024**5)
_ALLOWED_OUTPUT_NAMES = frozenset({"artifacts"})
_ALLOWED_REPORT_DIR_NAMES = frozenset({"reports"})
_REASON_ALIASES = {
    "authentication_failed": ReasonCode.GRAPH_AUTH_FAILED,
}


@dataclass(frozen=True)
class AcquisitionConfig:
    mailbox: str
    folder: str
    allowed_senders: tuple[str, ...]
    allowed_order_ids: tuple[str, ...]
    allowed_hosts: tuple[str, ...]
    lookback_days: int
    max_bytes: int
    connect_timeout_seconds: int
    read_timeout_seconds: int
    progress_interval_seconds: int
    max_redirects: int
    fingerprint_hex_chars: int
    allow_order_id_mismatch: bool
    output_dir: Path
    required_authentication_results: tuple[str, ...]
    allowed_url_prefixes: tuple[str, ...]
    trusted_authserv_ids: tuple[str, ...] = DEFAULT_TRUSTED_AUTHSERV_IDS


@dataclass(frozen=True)
class InventoryRunConfig:
    """Complete non-secret Phase 6 inventory-only policy (D-96/D-99/D-100).

    Deliberately has no ``lookback_days`` or ``allowed_order_ids`` field:
    inventory always scans the entire Inbox with a fixed far-past cutoff and
    extracts order IDs from subjects, never from a pre-configured allowlist
    (D-99) -- those two keys remain but are read only by the four v0.1 CLIs.
    """

    mailbox: str
    folder: str
    allowed_senders: tuple[str, ...]
    required_authentication_results: tuple[str, ...]
    allow_order_id_mismatch: bool
    fingerprint_hex_chars: int
    expiry_margin_seconds: int
    report_root: Path
    link_retention_days: int
    # Review WR-06: the shared [download] policy, so a ready link is only
    # ever called downloadable when download.py would accept it.
    allowed_hosts: tuple[str, ...]
    allowed_url_prefixes: tuple[str, ...]
    trusted_authserv_ids: tuple[str, ...] = DEFAULT_TRUSTED_AUTHSERV_IDS


class AcquisitionFailure(RuntimeError):
    """A closed acquisition failure carrying no untrusted detail."""

    def __init__(self, reason: ReasonCode | str, *, reported: bool = False):
        self.failure = SafeFailure(_reason_code(reason))
        self.code = self.failure.reason.value
        self.reported = reported
        super().__init__(self.code)


def _reason_code(reason: ReasonCode | str) -> ReasonCode:
    if isinstance(reason, ReasonCode):
        return reason
    if isinstance(reason, str):
        if reason in _REASON_ALIASES:
            return _REASON_ALIASES[reason]
        try:
            return ReasonCode(reason)
        except ValueError:
            pass
    return ReasonCode.INTERNAL_FAILURE


def _strict_string(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise AcquisitionFailure("config_invalid")
    return value


def _string_list(value: object) -> tuple[str, ...]:
    """Extract a non-empty tuple of strict strings; no semantic checks here.

    Format, duplicate, and closed-set checks all live in
    ``validate_acquisition_policy`` -- the one configuration contract -- so a
    directly constructed ``AcquisitionConfig`` cannot bypass them.
    """

    if not isinstance(value, list) or not value:
        raise AcquisitionFailure("config_invalid")
    return tuple(_strict_string(item) for item in value)


def _strict_email(value: object) -> str:
    value = _strict_string(value)
    if value.count("@") != 1 or any(character.isspace() for character in value):
        raise AcquisitionFailure("config_invalid")
    return value


def _bounded_integer(value: object, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AcquisitionFailure("config_invalid")
    if value < minimum or value > maximum:
        raise AcquisitionFailure("config_invalid")
    return value


def _validate_trusted_authserv_ids(value: object) -> None:
    """D-106: a closed, non-empty list of distinct lowercase hostnames.

    No wildcards, no trailing dot, no non-ASCII: the list is compared by
    equality against the authserv-id Exchange Online stamps, so any looser
    form would widen the trust boundary.
    """

    if not isinstance(value, tuple) or not value:
        raise AcquisitionFailure("config_invalid")
    for item in value:
        if (
            not isinstance(item, str)
            or item.endswith(".")
            or _HOSTNAME.fullmatch(item) is None
        ):
            raise AcquisitionFailure("config_invalid")
    if len(set(value)) != len(value):
        raise AcquisitionFailure("config_invalid")


def _validate_download_targets(
    allowed_hosts: object, allowed_url_prefixes: object
) -> None:
    """The ``[download]`` host and URL-prefix rules, shared by v0.1 and inventory."""

    if not isinstance(allowed_hosts, tuple) or not allowed_hosts:
        raise AcquisitionFailure("config_invalid")
    for host in allowed_hosts:
        if (
            not isinstance(host, str)
            or host != host.casefold()
            or host.endswith(".")
            or _HOSTNAME.fullmatch(host) is None
        ):
            raise AcquisitionFailure("config_invalid")
    if len(set(allowed_hosts)) != len(allowed_hosts):
        raise AcquisitionFailure("config_invalid")

    if not isinstance(allowed_url_prefixes, tuple) or not allowed_url_prefixes:
        raise AcquisitionFailure("config_invalid")
    allowed_host_set = set(allowed_hosts)
    normalized_prefixes = []
    for prefix in allowed_url_prefixes:
        try:
            normalized = _normalize_url_prefix(prefix)
        except ValueError:
            raise AcquisitionFailure("config_invalid") from None
        prefix_host = urlsplit(normalized).hostname
        if prefix_host is None or prefix_host not in allowed_host_set:
            raise AcquisitionFailure("config_invalid")
        normalized_prefixes.append(normalized)
    if len(set(normalized_prefixes)) != len(normalized_prefixes):
        raise AcquisitionFailure("config_invalid")


def validate_acquisition_policy(config: AcquisitionConfig) -> None:
    """The one configuration contract enforced identically by every entry point.

    Both ``load_config`` (the TOML path) and ``run_acquisition`` (the
    programmatic seam) call this and nothing else for semantic policy
    checks, so a directly constructed ``AcquisitionConfig`` cannot bypass a
    rule the TOML loader would have enforced. Every check here runs before
    any credential is read, any Graph adapter is constructed, any network
    call is made, and any directory is created.

    All string comparisons use ``str.casefold()`` on the exact code-point
    sequence; nothing here calls ``unicodedata.normalize``, so two values
    that are canonically equivalent but differ in code points are treated as
    different values, while two values differing only by ASCII case are
    treated as the same value.
    """

    _strict_email(config.mailbox)
    if config.folder != "Inbox":
        raise AcquisitionFailure("config_invalid")

    if not isinstance(config.allowed_senders, tuple) or not config.allowed_senders:
        raise AcquisitionFailure("config_invalid")
    for sender in config.allowed_senders:
        _strict_email(sender)
    if len({sender.casefold() for sender in config.allowed_senders}) != len(
        config.allowed_senders
    ):
        raise AcquisitionFailure("config_invalid")

    if not isinstance(config.allowed_order_ids, tuple) or not config.allowed_order_ids:
        raise AcquisitionFailure("config_invalid")
    for order_id in config.allowed_order_ids:
        if not isinstance(order_id, str) or _ORDER_ID.fullmatch(order_id) is None:
            raise AcquisitionFailure("config_invalid")
    if len(set(config.allowed_order_ids)) != len(config.allowed_order_ids):
        raise AcquisitionFailure("config_invalid")

    _validate_download_targets(config.allowed_hosts, config.allowed_url_prefixes)

    if (
        not isinstance(config.required_authentication_results, tuple)
        or not config.required_authentication_results
    ):
        raise AcquisitionFailure("config_invalid")
    for method in config.required_authentication_results:
        if (
            not isinstance(method, str)
            or method != method.casefold()
            or method not in _AUTH_METHODS
        ):
            raise AcquisitionFailure("config_invalid")
    if "dkim" not in config.required_authentication_results:
        raise AcquisitionFailure("config_invalid")
    if len(set(config.required_authentication_results)) != len(
        config.required_authentication_results
    ):
        raise AcquisitionFailure("config_invalid")
    _validate_trusted_authserv_ids(config.trusted_authserv_ids)

    _bounded_integer(config.lookback_days, 1, 3660)
    _bounded_integer(config.max_bytes, 1, 10 * 1024**4)
    _bounded_integer(config.connect_timeout_seconds, 1, 3600)
    _bounded_integer(config.read_timeout_seconds, 1, 3600)
    _bounded_integer(config.progress_interval_seconds, 1, 3600)
    _bounded_integer(config.max_redirects, 1, 20)
    _bounded_integer(config.fingerprint_hex_chars, 8, 64)

    if not isinstance(config.allow_order_id_mismatch, bool):
        raise AcquisitionFailure("config_invalid")

    if (
        not isinstance(config.output_dir, Path)
        or not config.output_dir.is_absolute()
        or config.output_dir.name not in _ALLOWED_OUTPUT_NAMES
        or config.output_dir.is_symlink()
        or (config.output_dir.exists() and not config.output_dir.is_dir())
    ):
        raise AcquisitionFailure("config_invalid")


def validate_inventory_policy(config: InventoryRunConfig) -> None:
    """The one semantic contract for the read-only whole-Inbox inventory.

    Mirrors ``validate_acquisition_policy``: every check here runs before
    any Graph adapter is constructed or any report directory is created, so
    a directly constructed ``InventoryRunConfig`` cannot bypass a rule the
    TOML loader would have enforced.
    """

    _strict_email(config.mailbox)
    if config.folder != "Inbox":
        raise AcquisitionFailure("config_invalid")

    if not isinstance(config.allowed_senders, tuple) or not config.allowed_senders:
        raise AcquisitionFailure("config_invalid")
    for sender in config.allowed_senders:
        _strict_email(sender)
    if len({sender.casefold() for sender in config.allowed_senders}) != len(
        config.allowed_senders
    ):
        raise AcquisitionFailure("config_invalid")

    if (
        not isinstance(config.required_authentication_results, tuple)
        or not config.required_authentication_results
    ):
        raise AcquisitionFailure("config_invalid")
    for method in config.required_authentication_results:
        if (
            not isinstance(method, str)
            or method != method.casefold()
            or method not in _AUTH_METHODS
        ):
            raise AcquisitionFailure("config_invalid")
    if "dkim" not in config.required_authentication_results:
        raise AcquisitionFailure("config_invalid")
    if len(set(config.required_authentication_results)) != len(
        config.required_authentication_results
    ):
        raise AcquisitionFailure("config_invalid")
    _validate_trusted_authserv_ids(config.trusted_authserv_ids)
    _validate_download_targets(config.allowed_hosts, config.allowed_url_prefixes)

    if not isinstance(config.allow_order_id_mismatch, bool):
        raise AcquisitionFailure("config_invalid")

    _bounded_integer(config.fingerprint_hex_chars, 8, 64)
    _bounded_integer(config.expiry_margin_seconds, 0, 604800)
    # D-107: a retention no longer than the margin would make nothing ever
    # downloadable, so it is a configuration error rather than a quiet state.
    retention_days = _bounded_integer(
        config.link_retention_days, *_LINK_RETENTION_DAYS_BOUNDS
    )
    if retention_days * 86400 <= config.expiry_margin_seconds:
        raise AcquisitionFailure("config_invalid")

    if (
        not isinstance(config.report_root, Path)
        or not config.report_root.is_absolute()
        or config.report_root.name not in _ALLOWED_REPORT_DIR_NAMES
        or config.report_root.is_symlink()
        or (config.report_root.exists() and not config.report_root.is_dir())
    ):
        raise AcquisitionFailure("config_invalid")


def load_config(path: Path) -> AcquisitionConfig:
    """Load non-secret policy shape from TOML, then apply the shared contract.

    This body performs only TOML shape work -- key-set equality, type
    extraction, ``Path`` construction, and output-root resolution. Every
    semantic check (format, closed sets, duplicates, bounds) is delegated to
    ``validate_acquisition_policy`` so there is exactly one place those rules
    exist. The complete five-section key set -- ``mailbox``, ``download``,
    ``extraction``, ``discovery``, ``database`` -- must be present so one
    ``vicmap.toml`` is the project's whole non-secret policy; a file missing
    the Phase 2 or Phase 3 sections fails closed rather than half-loading.
    Three optional sections are tolerated here but never read by this
    function: ``inventory``, read only by ``load_inventory_config`` (D-99),
    ``operator_zips``, read only by ``load_operator_zip_config`` (D-152), and
    ``batch``, read only by ``load_batch_config`` (D-165). A fourth,
    ``scheduled``, is read only by ``load_scheduled_config`` (D-211), and a
    fifth, ``notify``, only by ``load_notify_config`` (D-236).
    """

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        if set(raw) - _OPTIONAL_SECTIONS != {
            "mailbox",
            "download",
            "extraction",
            "discovery",
            "database",
        }:
            raise AcquisitionFailure("config_invalid")
        mailbox = raw["mailbox"]
        download = raw["download"]
        if not isinstance(mailbox, dict) or not (
            _MAILBOX_KEYS <= set(mailbox) <= _MAILBOX_KEYS | _MAILBOX_OPTIONAL_KEYS
        ):
            raise AcquisitionFailure("config_invalid")
        if not isinstance(download, dict) or set(download) != _DOWNLOAD_KEYS:
            raise AcquisitionFailure("config_invalid")

        address = _strict_string(mailbox["address"])
        folder = _strict_string(mailbox["folder"])
        senders = _string_list(mailbox["allowed_senders"])
        order_ids = _string_list(mailbox["allowed_order_ids"])
        required_authentication_results = _string_list(
            mailbox["required_authentication_results"]
        )
        trusted_authserv_ids = (
            _string_list(mailbox["trusted_authserv_ids"])
            if "trusted_authserv_ids" in mailbox
            else DEFAULT_TRUSTED_AUTHSERV_IDS
        )
        hosts = _string_list(download["allowed_hosts"])
        allowed_url_prefixes = _string_list(download["allowed_url_prefixes"])

        output_value = _strict_string(download["output_dir"])
        configured_output = Path(output_value)
        if configured_output.is_absolute() or any(
            part in {"", ".", ".."} for part in configured_output.parts
        ):
            raise AcquisitionFailure("config_invalid")
        config_root = path.parent.resolve()
        output_dir = (config_root / configured_output).resolve()
        if output_dir != config_root and config_root not in output_dir.parents:
            raise AcquisitionFailure("config_invalid")

        config = AcquisitionConfig(
            mailbox=address,
            folder=folder,
            allowed_senders=senders,
            allowed_order_ids=order_ids,
            allowed_hosts=hosts,
            lookback_days=_bounded_integer(mailbox["lookback_days"], 1, 3660),
            max_bytes=_bounded_integer(download["max_bytes"], 1, 10 * 1024**4),
            connect_timeout_seconds=_bounded_integer(
                download["connect_timeout_seconds"], 1, 3600
            ),
            read_timeout_seconds=_bounded_integer(
                download["read_timeout_seconds"], 1, 3600
            ),
            progress_interval_seconds=_bounded_integer(
                download["progress_interval_seconds"], 1, 3600
            ),
            max_redirects=_bounded_integer(download["max_redirects"], 1, 20),
            fingerprint_hex_chars=_bounded_integer(
                download["fingerprint_hex_chars"], 8, 64
            ),
            allow_order_id_mismatch=mailbox["allow_order_id_mismatch"],
            output_dir=output_dir,
            required_authentication_results=required_authentication_results,
            allowed_url_prefixes=allowed_url_prefixes,
            trusted_authserv_ids=trusted_authserv_ids,
        )
        validate_acquisition_policy(config)
        return config
    except AcquisitionFailure:
        raise
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        raise AcquisitionFailure("config_invalid") from None


def load_inventory_config(path: Path) -> InventoryRunConfig:
    """Load the ``[inventory]`` section, then apply its own semantic contract.

    Calls ``load_config`` first so the shared mailbox/download rules still
    apply (including the widened optional-``inventory`` key-set check), then
    performs only TOML shape work for ``[inventory]`` -- key-set equality,
    type extraction, and report-root resolution against the config file's
    parent, mirroring ``output_dir``'s own relative/no-``.``/``..``/
    containment checks in ``load_config`` -- before delegating every semantic
    check to ``validate_inventory_policy``, exactly as ``load_config``
    delegates to ``validate_acquisition_policy``. ``mailbox``, ``folder``,
    ``allowed_senders``, ``required_authentication_results``,
    ``allow_order_id_mismatch`` and ``fingerprint_hex_chars`` are taken from
    the already-loaded ``AcquisitionConfig``, never re-parsed.
    """

    acquisition_config = load_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        inventory = raw["inventory"]
        if not isinstance(inventory, dict) or set(inventory) != _INVENTORY_KEYS:
            raise AcquisitionFailure("config_invalid")

        report_dir_value = _strict_string(inventory["report_dir"])
        configured_report_dir = Path(report_dir_value)
        # Inspect the raw string: Path.parts silently drops "." components
        # and collapses empty ones, which would let "./reports" through.
        if configured_report_dir.is_absolute() or any(
            part in {"", ".", ".."} for part in report_dir_value.split("/")
        ):
            raise AcquisitionFailure("config_invalid")
        config_root = path.parent.resolve()
        report_root = (config_root / configured_report_dir).resolve()
        if report_root != config_root and config_root not in report_root.parents:
            raise AcquisitionFailure("config_invalid")

        config = InventoryRunConfig(
            mailbox=acquisition_config.mailbox,
            folder=acquisition_config.folder,
            allowed_senders=acquisition_config.allowed_senders,
            required_authentication_results=(
                acquisition_config.required_authentication_results
            ),
            allow_order_id_mismatch=acquisition_config.allow_order_id_mismatch,
            fingerprint_hex_chars=acquisition_config.fingerprint_hex_chars,
            expiry_margin_seconds=_bounded_integer(
                inventory["expiry_margin_seconds"], 0, 604800
            ),
            report_root=report_root,
            link_retention_days=_bounded_integer(
                inventory["link_retention_days"], *_LINK_RETENTION_DAYS_BOUNDS
            ),
            allowed_hosts=acquisition_config.allowed_hosts,
            allowed_url_prefixes=acquisition_config.allowed_url_prefixes,
            trusted_authserv_ids=acquisition_config.trusted_authserv_ids,
        )
        validate_inventory_policy(config)
        return config
    except AcquisitionFailure:
        raise
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        raise AcquisitionFailure("config_invalid") from None


@dataclass(frozen=True)
class OperatorZipConfig:
    """D-135: the operator's drop folder, an absolute path anywhere."""

    drop_dir: Path


def _overlaps(first: Path, second: Path) -> bool:
    """True when two resolved paths are equal or one contains the other."""

    return first == second or first in second.parents or second in first.parents


def validate_operator_zip_policy(
    config: OperatorZipConfig,
    *,
    artifacts_dir: Path,
    run_root: Path,
    report_root: Path,
) -> None:
    """D-135/D-152: the one semantic contract for ``[operator_zips]``.

    ``drop_dir`` must be an absolute ``Path`` that is not a symlink, is a
    directory if it exists, and, once resolved, is neither equal to, inside
    nor containing the artifact directory, the run root or the report
    directory. Files ingested from the drop folder are deleted after their
    verified move (D-136), so an overlap would delete the pipeline's own
    output (RESEARCH Pitfall 2). There is deliberately no containment rule
    against the config file's directory: D-135 allows any absolute location.
    The three directories come from the caller, because this module must not
    import ``read_mailbox``, where the run root is resolved.
    """

    drop_dir = config.drop_dir
    try:
        if (
            not isinstance(drop_dir, Path)
            or not drop_dir.is_absolute()
            or drop_dir.is_symlink()
            or (drop_dir.exists() and not drop_dir.is_dir())
        ):
            raise AcquisitionFailure("config_invalid")
        resolved = drop_dir.resolve()
        protected = [
            Path(directory).resolve()
            for directory in (artifacts_dir, run_root, report_root)
        ]
    except AcquisitionFailure:
        raise
    except (OSError, RuntimeError, ValueError, TypeError):
        raise AcquisitionFailure("config_invalid") from None
    if any(_overlaps(resolved, directory) for directory in protected):
        raise AcquisitionFailure("config_invalid")


def load_operator_zip_config(
    path: Path,
    *,
    artifacts_dir: Path,
    run_root: Path,
    report_root: Path,
) -> OperatorZipConfig:
    """Load the optional ``[operator_zips]`` section for ``--drop-folder``.

    Calls ``load_config`` first so the shared contract still applies. A file
    without the section refuses with ``zip_drop_dir_not_configured``: the
    tracked ``vicmap.toml`` ships no drop folder (D-152). Otherwise only TOML
    shape work happens here -- the exact key set, a strict string, and the
    raw-string shape -- before every semantic check is delegated to
    ``validate_operator_zip_policy``. The raw string is inspected rather than
    ``Path.parts``, which drops ``.`` and collapses empty segments: it must
    start with ``/`` and have no empty, ``.`` or ``..`` segment, which also
    rejects ``//``, a trailing slash and ``/`` itself (RESEARCH Pitfall 3).
    """

    load_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        if "operator_zips" not in raw:
            raise AcquisitionFailure(ReasonCode.ZIP_DROP_DIR_NOT_CONFIGURED)
        section = raw["operator_zips"]
        if not isinstance(section, dict) or set(section) != _OPERATOR_ZIP_KEYS:
            raise AcquisitionFailure("config_invalid")

        drop_dir_value = _strict_string(section["drop_dir"])
        if not drop_dir_value.startswith("/") or any(
            part in {"", ".", ".."} for part in drop_dir_value.split("/")[1:]
        ):
            raise AcquisitionFailure("config_invalid")

        config = OperatorZipConfig(drop_dir=Path(drop_dir_value))
        validate_operator_zip_policy(
            config,
            artifacts_dir=artifacts_dir,
            run_root=run_root,
            report_root=report_root,
        )
        return config
    except AcquisitionFailure:
        raise
    except (
        OSError,
        UnicodeError,
        tomllib.TOMLDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ):
        raise AcquisitionFailure("config_invalid") from None


@dataclass(frozen=True)
class BatchConfig:
    """D-165: the batch's own settings.

    ``free_space_check_paths`` and ``min_free_bytes`` (review WR-02) are the
    optional extra free-space checks: before each download and each unpack,
    the filesystem holding every listed directory must have at least
    ``min_free_bytes`` free. Empty and ``None`` when not configured.
    """

    free_space_multiple: int
    free_space_check_paths: tuple[Path, ...] = ()
    min_free_bytes: int | None = None


def _free_space_check_paths(value: object) -> tuple[Path, ...]:
    """Distinct absolute paths of existing directories, each measured as
    given: there is no nearest-ancestor fallback, so a typo can never
    silently measure ``/``. They are only measured, never written, so they
    may lie outside the config root (``/mnt/c`` under WSL)."""

    paths: list[Path] = []
    for item in _string_list(value):
        if not item.startswith("/") or any(
            part in {"", ".", ".."} for part in item.split("/")[1:]
        ):
            raise AcquisitionFailure("config_invalid")
        path = Path(item)
        if path in paths or not path.is_dir():
            raise AcquisitionFailure("config_invalid")
        paths.append(path)
    return tuple(paths)


def load_batch_config(path: Path) -> BatchConfig:
    """Load the ``[batch]`` section the batch run reads (D-165, D-166).

    Calls ``load_config`` first so the shared contract still applies. The
    section is required here, with ``free_space_multiple``: a bounded
    integer (1 to 100) that the unpack check multiplies by the zip's real
    size. Two optional keys come together or not at all (review WR-02):
    ``free_space_check_paths``, a non-empty list of distinct absolute paths
    of existing directories, and ``min_free_bytes``, a bounded positive
    integer. No other key is accepted. Every shape fault is
    ``config_invalid``.
    """

    load_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        section = raw["batch"]
        if not isinstance(section, dict):
            raise AcquisitionFailure("config_invalid")
        keys = set(section)
        if not _BATCH_REQUIRED_KEYS <= keys <= _BATCH_REQUIRED_KEYS | _BATCH_OPTIONAL_KEYS:
            raise AcquisitionFailure("config_invalid")
        multiple = _bounded_integer(
            section["free_space_multiple"], *_FREE_SPACE_MULTIPLE_BOUNDS
        )
        free_space_keys = keys & _BATCH_FREE_SPACE_KEYS
        if not free_space_keys:
            return BatchConfig(free_space_multiple=multiple)
        if free_space_keys != _BATCH_FREE_SPACE_KEYS:
            raise AcquisitionFailure("config_invalid")
        return BatchConfig(
            free_space_multiple=multiple,
            free_space_check_paths=_free_space_check_paths(
                section["free_space_check_paths"]
            ),
            min_free_bytes=_bounded_integer(
                section["min_free_bytes"], *_MIN_FREE_BYTES_BOUNDS
            ),
        )
    except AcquisitionFailure:
        raise
    except (
        OSError,
        UnicodeError,
        tomllib.TOMLDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ):
        raise AcquisitionFailure("config_invalid") from None


@dataclass(frozen=True)
class DatabaseDiskConfig:
    """D-259: the database disk gate's settings, one mode at a time.

    ``mode`` is ``off`` (no gate), ``local``, ``system_stats`` or ``budget``.
    ``paths`` is set only for ``local``; ``mount_point`` (a mount on the
    remote server, as a string) only for ``system_stats`` (D-262);
    ``multiple`` for every mode but ``off``; ``min_free_bytes`` for ``local``
    and ``system_stats``; ``max_database_bytes`` only for ``budget`` (D-261).
    """

    mode: str
    paths: tuple[Path, ...] = ()
    multiple: int | None = None
    min_free_bytes: int | None = None
    mount_point: str | None = None
    max_database_bytes: int | None = None


def _database_disk_path_text(item: str) -> str:
    """One absolute, clean path string, checked by shape only (D-259, D-260).

    Nothing here touches the filesystem: a path that is missing or unreadable
    at run time must become a per-order ``database_free_space_unmeasurable``
    skip, not a refusal to load, and a development or test host has no
    ``/var/lib/postgresql``. The root path alone is allowed; any other
    trailing slash, empty, ``.`` or ``..`` component is not.
    """

    if not item.startswith("/") or (
        item != "/" and any(part in {"", ".", ".."} for part in item.split("/")[1:])
    ):
        raise AcquisitionFailure("config_invalid")
    return item


def _database_disk_paths(value: object) -> tuple[Path, ...]:
    """A non-empty list of distinct absolute paths, checked by shape only."""

    paths: list[Path] = []
    for item in _string_list(value):
        path = Path(_database_disk_path_text(item))
        if path in paths:
            raise AcquisitionFailure("config_invalid")
        paths.append(path)
    return tuple(paths)


def _database_disk_mount_point(value: object) -> str:
    """D-262: one absolute clean path naming a mount on the remote server.

    The same shape rules as one entry of ``paths`` and no existence check. It
    stays a ``str``, not a ``Path``: it is matched exactly against the
    ``mount_point`` column of ``pg_sys_disk_info()`` and means nothing on
    this host.
    """

    return _database_disk_path_text(_strict_string(value))


def load_database_disk_config(path: Path) -> DatabaseDiskConfig:
    """Load the optional ``[database_disk]`` section (D-259, D-260).

    Calls ``load_config`` first so the shared contract still applies. No
    section is mode ``off``. Otherwise ``mode`` must name a known mode and the
    section must hold exactly that mode's keys, no more and no fewer: ``off``
    holds only ``mode``; ``local`` holds ``paths`` (distinct absolute paths,
    shape only, never checked for existence), ``multiple`` (1 to 100) and
    ``min_free_bytes`` (1 byte to 1 PiB); ``budget`` holds ``multiple`` and
    ``max_database_bytes`` (1 byte to 1 PiB, D-261); ``system_stats`` holds
    ``mount_point`` (one absolute clean path, shape only, D-262), ``multiple``
    and ``min_free_bytes``. Every fault is ``config_invalid``.
    """

    load_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        if "database_disk" not in raw:
            return DatabaseDiskConfig(mode="off")
        section = raw["database_disk"]
        if not isinstance(section, dict):
            raise AcquisitionFailure("config_invalid")
        mode = section.get("mode")
        if not isinstance(mode, str) or mode not in _DATABASE_DISK_KEYS:
            raise AcquisitionFailure("config_invalid")
        if set(section) != _DATABASE_DISK_KEYS[mode]:
            raise AcquisitionFailure("config_invalid")
        if mode == "off":
            return DatabaseDiskConfig(mode="off")
        if mode == "system_stats":
            return DatabaseDiskConfig(
                mode="system_stats",
                mount_point=_database_disk_mount_point(section["mount_point"]),
                multiple=_bounded_integer(
                    section["multiple"], *_FREE_SPACE_MULTIPLE_BOUNDS
                ),
                min_free_bytes=_bounded_integer(
                    section["min_free_bytes"], *_MIN_FREE_BYTES_BOUNDS
                ),
            )
        if mode == "budget":
            return DatabaseDiskConfig(
                mode="budget",
                multiple=_bounded_integer(
                    section["multiple"], *_FREE_SPACE_MULTIPLE_BOUNDS
                ),
                max_database_bytes=_bounded_integer(
                    section["max_database_bytes"], *_MAX_DATABASE_BYTES_BOUNDS
                ),
            )
        return DatabaseDiskConfig(
            mode="local",
            paths=_database_disk_paths(section["paths"]),
            multiple=_bounded_integer(section["multiple"], *_FREE_SPACE_MULTIPLE_BOUNDS),
            min_free_bytes=_bounded_integer(
                section["min_free_bytes"], *_MIN_FREE_BYTES_BOUNDS
            ),
        )
    except AcquisitionFailure:
        raise
    except (
        OSError,
        UnicodeError,
        tomllib.TOMLDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ):
        raise AcquisitionFailure("config_invalid") from None


@dataclass(frozen=True)
class ScheduledConfig:
    """D-211: the scheduled run's own settings, all five required."""

    keep_superseded: int
    report_retention_days: int
    staging_retention_days: int
    run_retention_days: int
    standing_escalation_days: int


def load_scheduled_config(path: Path) -> ScheduledConfig:
    """Load the ``[scheduled]`` section ``run_scheduled.py`` reads (D-211).

    Calls ``load_config`` first so the shared contract still applies. The
    section is required here and its key set must equal the five D-211 keys
    exactly: there are no optional keys and no code defaults, so the shipped
    ``vicmap.toml`` is the one place a default lives. Every value is a
    bounded integer. Every shape fault is ``config_invalid``.
    """

    load_config(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        section = raw["scheduled"]
        if not isinstance(section, dict) or set(section) != _SCHEDULED_KEYS:
            raise AcquisitionFailure("config_invalid")
        return ScheduledConfig(
            keep_superseded=_bounded_integer(
                section["keep_superseded"], *_KEEP_SUPERSEDED_BOUNDS
            ),
            report_retention_days=_bounded_integer(
                section["report_retention_days"], *_RETENTION_DAYS_BOUNDS
            ),
            staging_retention_days=_bounded_integer(
                section["staging_retention_days"], *_RETENTION_DAYS_BOUNDS
            ),
            run_retention_days=_bounded_integer(
                section["run_retention_days"], *_RETENTION_DAYS_BOUNDS
            ),
            standing_escalation_days=_bounded_integer(
                section["standing_escalation_days"], *_STANDING_ESCALATION_DAYS_BOUNDS
            ),
        )
    except AcquisitionFailure:
        raise
    except (
        OSError,
        UnicodeError,
        tomllib.TOMLDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ):
        raise AcquisitionFailure("config_invalid") from None


@dataclass(frozen=True)
class NotifyConfig:
    """D-236, D-239, D-247: the failure notifier's settings.

    ``mailbox`` is the ``[mailbox]`` address the notifier sends as; it is not a
    ``[notify]`` key, so there is one sending mailbox and one place it is set
    (CRED-02 scopes a single registration to it).
    """

    recipients: tuple[str, ...]
    label: str
    renotify_days: int
    mailbox: str


def _notify_recipients(value: object, mailbox: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or len(value) > _MAX_NOTIFY_RECIPIENTS
    ):
        raise AcquisitionFailure("config_invalid")
    recipients = tuple(_strict_string(item) for item in value)
    folded = [item.casefold() for item in recipients]
    for item in recipients:
        if (
            len(item) > _MAX_NOTIFY_RECIPIENT_LENGTH
            or _NOTIFY_RECIPIENT.fullmatch(item) is None
            or len(item.partition("@")[0]) > _MAX_NOTIFY_RECIPIENT_LOCAL_LENGTH
        ):
            raise AcquisitionFailure("config_invalid")
    # Distinct, and never the sending mailbox itself: NOTIF-02, no mail loop.
    if len(set(folded)) != len(folded) or mailbox.casefold() in folded:
        raise AcquisitionFailure("config_invalid")
    return recipients


def load_notify_config(path: Path) -> NotifyConfig:
    """Load the ``[notify]`` section ``notify_failure.py`` reads (D-236).

    Reads only what the notifier needs: the sending ``[mailbox]`` address and
    the ``[notify]`` table. It deliberately does NOT call ``load_config``
    (WR-02): a fault in an unrelated section (download hosts, authentication
    result lists, the output directory) is the most likely cause of a scheduled
    run failing just after a settings change, and the notifier must still be
    able to say so. The address gets the same ``_strict_email`` check the full
    contract applies. The ``[notify]`` section is required here and its key set
    must equal ``recipients``, ``label`` and ``renotify_days`` exactly.
    Recipients are one to ten distinct plain addresses, none of them the
    mailbox (any case); the label is ``[a-z0-9-]{1,32}``; ``renotify_days`` is
    1..365. Every fault is ``config_invalid``.
    """

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        mailbox_table = raw["mailbox"]
        if not isinstance(mailbox_table, dict):
            raise AcquisitionFailure("config_invalid")
        mailbox = _strict_email(mailbox_table["address"])
        section = raw["notify"]
        if not isinstance(section, dict) or set(section) != _NOTIFY_KEYS:
            raise AcquisitionFailure("config_invalid")
        label = _strict_string(section["label"])
        if _NOTIFY_LABEL.fullmatch(label) is None:
            raise AcquisitionFailure("config_invalid")
        return NotifyConfig(
            recipients=_notify_recipients(section["recipients"], mailbox),
            label=label,
            renotify_days=_bounded_integer(
                section["renotify_days"], *_RENOTIFY_DAYS_BOUNDS
            ),
            mailbox=mailbox,
        )
    except AcquisitionFailure:
        raise
    except (
        OSError,
        UnicodeError,
        tomllib.TOMLDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ):
        raise AcquisitionFailure("config_invalid") from None
