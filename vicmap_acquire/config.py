"""Shared ``vicmap.toml`` loading and policy validation, with no network code.

Holds the ``[mailbox]``/``[download]`` contract (``load_config``,
``validate_acquisition_policy``) and the ``[inventory]`` contract
(``load_inventory_config``, ``validate_inventory_policy``) that
``read_mailbox`` re-exports. Review WR-07: ``run_baseline.py
--inventory-only`` imports its configuration from here rather than from
``read_mailbox``, which imports ``download`` and ``requests`` at module
level, so the inventory process never loads the downloader (INV-06). This
module must not import ``read_mailbox``, ``download``, ``requests`` or any
database driver; ``tests/test_run_baseline.py`` checks that transitively.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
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
# D-107: link_retention_days is bounded 1..90. The upper bound is a typo guard,
# not a claim about the vendor's real retention (measured in Phase 9).
_LINK_RETENTION_DAYS_BOUNDS = (1, 90)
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
    An optional sixth ``inventory`` section is tolerated here but never read
    by this function -- it is read only by ``load_inventory_config`` (D-99).
    """

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        if set(raw) - {"inventory"} != {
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
