#!/usr/bin/env python3
"""
Monitor OCI Compute Host Capacity (Always Free `VM.Standard.A1.Flex` across
multiple target sizes `2x12,2x8,1x6,1x4` plus `VM.Standard.E2.1.Micro`) and send
grouped Telegram notifications when capacity becomes `AVAILABLE`.

Designed to run periodically on the Zerodha OCI VM via `systemd` timer
(`zerodha-capacity-monitor.timer`) using Instance Principal authentication and
RAM-loaded OCI Vault secrets (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`), or
locally via `~/.oci/config` and `.env`.

Important:
    Sends notifications strictly via Telegram Bot API `sendMessage` and NEVER
    calls `getUpdates`, so it never interferes with `zerodha-agent.service`
    remote command polling (`/login`, `/kill`, `/status`, `/portfolio`, `/capacity`, `/log`).

Usage Examples:
    # Run once on OCI VM checking default Flex size ladder (2x12,2x8,1x6,1x4) + E2.1.Micro
    python scripts/monitor_oci_capacity.py --auth instance_principal

    # Check custom comma-separated Flex sizes (OCPUxRAM_GB) in one batched OCI call
    python scripts/monitor_oci_capacity.py --sizes 2x12,2x8,1x6,1x4 --dry-run

    # Check a single explicit OCPU/RAM size locally without sending alerts or saving state
    python scripts/monitor_oci_capacity.py --auth config --ocpus 1 --memory-gb 6 --dry-run

    # Send a one-shot verification Telegram alert without waiting for capacity
    python scripts/monitor_oci_capacity.py --test-alert

Flags:
    --auth MODE                 OCI auth mode: auto (default), instance_principal, config
    --profile NAME              OCI config profile when --auth config (default: DEFAULT)
    --compartment-id OCID       Target compartment/tenancy OCID (env: OCI_CAPACITY_COMPARTMENT_ID)
    --availability-domain AD    Target Availability Domain (repeatable or comma-separated;
                                auto-discovers all ADs in compartment if omitted)
    --shape NAME                OCI compute shape (default/env OCI_CAPACITY_SHAPE: VM.Standard.A1.Flex)
    --sizes SPEC                Comma-separated Flex sizes as `<ocpus>x<ram_gb>`
                                (default/env OCI_CAPACITY_SIZES: 2x12,2x8,1x6,1x4)
    --ocpus FLOAT               Single-size OCPU override (disables multi-size ladder unless --sizes set)
    --memory-gb FLOAT           Single-size RAM GB override (paired with --ocpus)
    --no-micro                  Disable probing VM.Standard.E2.1.Micro alongside Flex sizes
                                (env OCI_CAPACITY_INCLUDE_MICRO=false)
    --state-file PATH           JSON state file path for transition deduplication
                                (default: data/oci_capacity_monitor_state.json)
    --renotify-minutes INT      Re-send Telegram alert every N minutes while still AVAILABLE
                                (0 = notify only on state transition; default: 60)
    --no-unavailable-alert      Do not send a Telegram notice when AVAILABLE drops back to unavailable
    --dry-run                   Check capacity and print results without sending Telegram or saving state
    --test-alert                Send a test Telegram message verifying bot token/chat ID and exit
    --json                      Print structured JSON summary to stdout
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_STATE_FILE = _REPO_ROOT / "data" / "oci_capacity_monitor_state.json"
_IMDS_INSTANCE_URL = "http://169.254.169.254/opc/v2/instance/"
_IST = ZoneInfo("Asia/Kolkata")
MICRO_SHAPE = "VM.Standard.E2.1.Micro"
DEFAULT_FLEX_SIZES: tuple[tuple[float, float], ...] = (
    (2.0, 12.0),
    (2.0, 8.0),
    (1.0, 6.0),
    (1.0, 4.0),
)
DEFAULT_FLEX_SIZES_SPEC = "2x12,2x8,1x6,1x4"


def parse_sizes_spec(spec: str) -> list[tuple[float, float]]:
    """
    Parse a comma-separated Flex sizing spec like `"2x12,2x8,1x6,1x4"` (also accepts
    `:` or `/` separators) into deduplicated `(ocpus, memory_gb)` pairs.
    """
    parsed: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    for raw_token in (spec or "").split(","):
        token = raw_token.strip().lower()
        if not token:
            continue
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[x:/]\s*(\d+(?:\.\d+)?)", token)
        if not match:
            raise ValueError(
                f"Invalid size spec {raw_token!r}. Expected '<ocpus>x<memory_gb>' (e.g. '1x6')."
            )
        ocpus = float(match.group(1))
        memory_gb = float(match.group(2))
        if ocpus <= 0 or memory_gb <= 0:
            raise ValueError(f"Size {raw_token!r} must have positive OCPUs and memory.")
        pair = (ocpus, memory_gb)
        if pair not in seen:
            seen.add(pair)
            parsed.append(pair)
    if not parsed:
        raise ValueError("At least one Flex size (e.g. '2x12,1x6') is required.")
    return parsed


def resolve_target_sizes(
    shape: str,
    *,
    sizes: list[tuple[float, float]] | None = None,
    sizes_spec: str | None = None,
    ocpus: float | None = None,
    memory_gb: float | None = None,
) -> list[tuple[float, float]]:
    """Resolve the ordered list of `(ocpus, memory_gb)` configurations to check."""
    if "flex" not in shape.lower():
        return [(1.0, 1.0)]
    if sizes:
        deduped: list[tuple[float, float]] = []
        seen: set[tuple[float, float]] = set()
        for c, m in sizes:
            pair = (float(c), float(m))
            if pair[0] <= 0 or pair[1] <= 0:
                raise ValueError("OCPUs and memory_gb must both be positive.")
            if pair not in seen:
                seen.add(pair)
                deduped.append(pair)
        return deduped
    if sizes_spec and sizes_spec.strip():
        return parse_sizes_spec(sizes_spec)
    if ocpus is not None or memory_gb is not None:
        resolved_c = float(
            ocpus if ocpus is not None else os.environ.get("OCI_CAPACITY_OCPUS", "2")
        )
        resolved_m = float(
            memory_gb if memory_gb is not None else os.environ.get("OCI_CAPACITY_MEMORY_GB", "12")
        )
        if resolved_c <= 0 or resolved_m <= 0:
            raise ValueError("OCPUs and memory_gb must both be positive.")
        return [(resolved_c, resolved_m)]
    env_sizes = os.environ.get("OCI_CAPACITY_SIZES", "").strip()
    if env_sizes:
        return parse_sizes_spec(env_sizes)
    return list(DEFAULT_FLEX_SIZES)


def resolve_include_micro(
    shape: str,
    *,
    include_micro: bool | None = None,
    ocpus: float | None = None,
    memory_gb: float | None = None,
) -> bool:
    """Decide whether `VM.Standard.E2.1.Micro` should be probed alongside Flex sizes."""
    if include_micro is not None:
        return bool(include_micro) and shape != MICRO_SHAPE
    if shape != "VM.Standard.A1.Flex" or ocpus is not None or memory_gb is not None:
        return False
    env_flag = os.environ.get("OCI_CAPACITY_INCLUDE_MICRO", "true").strip().lower()
    return env_flag not in {"0", "false", "no", "off"}


@dataclass
class ShapeCheckResult:
    """Capacity check result for a single Availability Domain and shape configuration."""

    availability_domain: str
    shape: str
    ocpus: float
    memory_gb: float
    availability_status: str
    available_count: int | None = None
    region: str = ""
    error: str | None = None

    @property
    def is_available(self) -> bool:
        """Return True when OCI reports the requested shape capacity as AVAILABLE."""
        return self.availability_status.upper() == "AVAILABLE" and self.error is None


@dataclass
class MonitorRunSummary:
    """Structured summary of one capacity monitor execution."""

    checked_at: str
    compartment_id: str
    region: str
    results: list[ShapeCheckResult]
    notifications_sent: list[dict[str, str]]
    dry_run: bool


def _now_ist() -> datetime:
    """Return the current timezone-aware IST timestamp."""
    return datetime.now(_IST)


def _load_dotenv_if_needed() -> None:
    """Load local `.env` only when Telegram variables are not already in the environment."""
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        return
    env_path = _REPO_ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except ImportError:
        pass


def fetch_imds_metadata(timeout: float = 2.0) -> dict[str, Any]:
    """Query OCI Instance Metadata Service (IMDS v2) when running on an OCI VM."""
    try:
        resp = requests.get(
            _IMDS_INSTANCE_URL,
            headers={"Authorization": "Bearer Oracle"},
            timeout=timeout,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def build_oci_clients(
    auth_mode: str = "auto",
    profile: str = "DEFAULT",
) -> tuple[Any, Any, dict[str, Any]]:
    """
    Create `(compute_client, identity_client, context_meta)` using OCI SDK.

    Supports `instance_principal`, `config`, or `auto` (tries Instance Principal
    when IMDS responds, otherwise falls back to `~/.oci/config`).
    """
    try:
        import oci  # pyright: ignore[reportMissingImports]
    except ImportError as exc:
        raise RuntimeError(
            "The `oci` Python package is required. Install it via `pip install oci`."
        ) from exc

    mode = auth_mode.strip().lower()
    if mode not in {"auto", "instance_principal", "config"}:
        raise ValueError(f"Unsupported --auth mode: {auth_mode!r}")

    imds = fetch_imds_metadata() if mode in {"auto", "instance_principal"} else {}
    use_instance_principal = mode == "instance_principal" or (mode == "auto" and bool(imds))

    if use_instance_principal:
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        compute_client = oci.core.ComputeClient(config={}, signer=signer)
        identity_client = oci.identity.IdentityClient(config={}, signer=signer)
        region = str(imds.get("region") or getattr(signer, "region", "") or "")
        meta = {
            "auth_mode": "instance_principal",
            "compartment_id": str(imds.get("compartmentId") or ""),
            "availability_domain": str(imds.get("availabilityDomain") or ""),
            "region": region,
        }
        return compute_client, identity_client, meta

    cfg = oci.config.from_file(profile_name=profile)
    compute_client = oci.core.ComputeClient(cfg)
    identity_client = oci.identity.IdentityClient(cfg)
    meta = {
        "auth_mode": "config",
        "compartment_id": str(cfg.get("tenancy") or ""),
        "availability_domain": "",
        "region": str(cfg.get("region") or ""),
    }
    return compute_client, identity_client, meta


def resolve_availability_domains(
    identity_client: Any,
    compartment_id: str,
    explicit_ads: list[str],
    imds_ad: str = "",
) -> list[str]:
    """
    Resolve target Availability Domains from CLI/env, OCI Identity API, or IMDS fallback.
    """
    cleaned = [ad.strip() for item in explicit_ads for ad in item.split(",") if ad.strip()]
    if cleaned:
        return list(dict.fromkeys(cleaned))

    try:
        resp = identity_client.list_availability_domains(compartment_id=compartment_id)
        ads = [
            str(ad.name).strip()
            for ad in (getattr(resp, "data", None) or [])
            if getattr(ad, "name", None)
        ]
        if ads:
            return ads
    except Exception as exc:
        if imds_ad.strip():
            print(
                f"[Capacity Monitor Warning] Failed to list Availability Domains ({exc}); "
                f"falling back to IMDS AD {imds_ad}.",
                file=sys.stderr,
            )
            return [imds_ad.strip()]
        raise RuntimeError(
            f"Could not discover Availability Domains for compartment {compartment_id}: {exc}. "
            "Pass --availability-domain explicitly or ensure IAM allows inspecting compartments."
        ) from exc

    if imds_ad.strip():
        return [imds_ad.strip()]
    raise RuntimeError(f"No Availability Domains returned for compartment {compartment_id}.")


def check_ad_capacities(
    compute_client: Any,
    compartment_id: str,
    availability_domain: str,
    shape: str,
    sizes: list[tuple[float, float]],
    region: str = "",
    *,
    include_micro: bool = False,
) -> list[ShapeCheckResult]:
    """
    Query OCI `create_compute_capacity_report` in one batched request for all
    `(ocpus, memory_gb)` Flex configurations (and optionally `VM.Standard.E2.1.Micro`)
    in a single Availability Domain.
    """
    try:
        import oci.core.models as core_models  # pyright: ignore[reportMissingImports]
    except ImportError as exc:
        raise RuntimeError(
            "The `oci` Python package is required. Install it via `pip install oci`."
        ) from exc

    is_primary_flex = "flex" in shape.lower()
    requested_items: list[tuple[str, float, float, bool]] = [
        (shape, c, m, True) if is_primary_flex else (shape, 1.0, 1.0, False)
        for c, m in (sizes if is_primary_flex else [(1.0, 1.0)])
    ]
    if include_micro and shape != MICRO_SHAPE:
        requested_items.append((MICRO_SHAPE, 1.0, 1.0, False))

    shape_availabilities = [
        core_models.CreateCapacityReportShapeAvailabilityDetails(
            instance_shape=req_shape,
            instance_shape_config=(
                core_models.CapacityReportInstanceShapeConfig(
                    ocpus=float(c),
                    memory_in_gbs=float(m),
                )
                if is_flex_item
                else None
            ),
        )
        for req_shape, c, m, is_flex_item in requested_items
    ]
    report_details = core_models.CreateComputeCapacityReportDetails(
        compartment_id=compartment_id,
        availability_domain=availability_domain,
        shape_availabilities=shape_availabilities,
    )

    try:
        response = compute_client.create_compute_capacity_report(
            create_compute_capacity_report_details=report_details
        )
        availabilities = getattr(response.data, "shape_availabilities", None) or []
        if not availabilities:
            return [
                ShapeCheckResult(
                    availability_domain=availability_domain,
                    shape=req_shape,
                    ocpus=c,
                    memory_gb=m,
                    availability_status="UNKNOWN",
                    region=region,
                    error="OCI returned an empty shape_availabilities list.",
                )
                for req_shape, c, m, _ in requested_items
            ]

        by_key: dict[tuple[str, float | None, float | None], Any] = {}
        for entry in availabilities:
            entry_shape = str(getattr(entry, "instance_shape", None) or shape)
            sc = getattr(entry, "instance_shape_config", None)
            if (
                sc is not None
                and getattr(sc, "ocpus", None) is not None
                and getattr(sc, "memory_in_gbs", None) is not None
            ):
                by_key[(entry_shape, float(sc.ocpus), float(sc.memory_in_gbs))] = entry
            else:
                by_key[(entry_shape, None, None)] = entry

        results: list[ShapeCheckResult] = []
        for idx, (req_shape, c, m, is_flex_item) in enumerate(requested_items):
            lookup_key = (req_shape, c, m) if is_flex_item else (req_shape, None, None)
            entry = by_key.get(lookup_key)
            if entry is None and idx < len(availabilities):
                entry = availabilities[idx]
            if entry is None:
                results.append(
                    ShapeCheckResult(
                        availability_domain=availability_domain,
                        shape=req_shape,
                        ocpus=c,
                        memory_gb=m,
                        availability_status="UNKNOWN",
                        region=region,
                        error="Configuration missing from OCI shape_availabilities response.",
                    )
                )
                continue
            raw_status = str(getattr(entry, "availability_status", "UNKNOWN") or "UNKNOWN")
            raw_count = getattr(entry, "available_count", None)
            avail_count = int(raw_count) if raw_count is not None else None
            results.append(
                ShapeCheckResult(
                    availability_domain=availability_domain,
                    shape=req_shape,
                    ocpus=c,
                    memory_gb=m,
                    availability_status=raw_status,
                    available_count=avail_count,
                    region=region,
                )
            )
        return results
    except Exception as exc:
        return [
            ShapeCheckResult(
                availability_domain=availability_domain,
                shape=req_shape,
                ocpus=c,
                memory_gb=m,
                availability_status="ERROR",
                region=region,
                error=str(exc),
            )
            for req_shape, c, m, _ in requested_items
        ]


def check_ad_capacity(
    compute_client: Any,
    compartment_id: str,
    availability_domain: str,
    shape: str,
    ocpus: float,
    memory_gb: float,
    region: str = "",
) -> ShapeCheckResult:
    """Query OCI `create_compute_capacity_report` for a single AD and size."""
    return check_ad_capacities(
        compute_client=compute_client,
        compartment_id=compartment_id,
        availability_domain=availability_domain,
        shape=shape,
        sizes=[(ocpus, memory_gb)],
        region=region,
    )[0]


def load_monitor_state(state_file: Path) -> dict[str, Any]:
    """Load persisted capacity monitor state JSON, returning empty structure if absent."""
    if not state_file.is_file():
        return {"entries": {}}
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
            return raw
    except Exception as exc:
        print(
            f"[Capacity Monitor Warning] Corrupt state file {state_file} ({exc}); starting fresh.",
            file=sys.stderr,
        )
    return {"entries": {}}


def save_monitor_state(state_file: Path, state: dict[str, Any]) -> None:
    """Persist capacity monitor state atomically via temp file + `os.replace`."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_file.with_suffix(state_file.suffix + ".tmp")
    tmp_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, state_file)


def make_state_key(result: ShapeCheckResult) -> str:
    """Build a deterministic state key for an AD + shape + sizing tuple."""
    return (
        f"{result.region or 'default'}|{result.availability_domain}|"
        f"{result.shape}|{result.ocpus:g}|{result.memory_gb:g}"
    )


def evaluate_notification_action(
    prev_entry: dict[str, Any] | None,
    result: ShapeCheckResult,
    now: datetime,
    *,
    renotify_minutes: int = 60,
    notify_unavailable: bool = True,
) -> str | None:
    """
    Decide whether to send a Telegram alert for `result`.

    Returns:
        - `"AVAILABLE_NEW"` on first transition into `AVAILABLE`.
        - `"AVAILABLE_REMINDER"` if still `AVAILABLE` and `renotify_minutes` elapsed.
        - `"BECAME_UNAVAILABLE"` if previously notified as `AVAILABLE` and now lost capacity.
        - `None` when no alert should be sent.
    """
    if result.error is not None:
        return None

    prev_notified_status = str((prev_entry or {}).get("last_notified_status") or "").upper()
    last_notified_raw = (prev_entry or {}).get("last_notified_at")

    if result.is_available:
        if prev_notified_status != "AVAILABLE":
            return "AVAILABLE_NEW"
        if renotify_minutes > 0 and isinstance(last_notified_raw, str) and last_notified_raw:
            try:
                last_notified_dt = datetime.fromisoformat(last_notified_raw)
                elapsed_minutes = (now - last_notified_dt).total_seconds() / 60.0
                if elapsed_minutes >= renotify_minutes:
                    return "AVAILABLE_REMINDER"
            except ValueError:
                return "AVAILABLE_REMINDER"
        return None

    if notify_unavailable and prev_notified_status == "AVAILABLE":
        return "BECAME_UNAVAILABLE"

    return None


def format_capacity_alert(action: str, result: ShapeCheckResult, checked_at: datetime) -> str:
    """Format an HTML Telegram notification for a single OCI capacity state change."""
    return format_ad_capacity_alert(action, [result], checked_at)


def format_ad_capacity_alert(
    action: str,
    ad_results: list[ShapeCheckResult],
    checked_at: datetime,
) -> str:
    """Format one grouped HTML Telegram alert across all checked sizes/shapes in an AD."""
    first = ad_results[0]
    ts = checked_at.strftime("%Y-%m-%d %H:%M:%S IST")
    distinct_shapes = list(dict.fromkeys(r.shape for r in ad_results))
    multi_shape = len(distinct_shapes) > 1
    safe_shapes = html.escape(", ".join(distinct_shapes))
    safe_ad = html.escape(first.availability_domain)
    safe_region = html.escape(first.region or "OCI Home Region")

    available_results = [r for r in ad_results if r.is_available]
    best_avail = (
        max(
            available_results,
            key=lambda r: (1 if "flex" in r.shape.lower() else 0, r.ocpus, r.memory_gb),
        )
        if available_results
        else None
    )
    flex_avail = any("flex" in r.shape.lower() for r in available_results)
    only_micro_avail = bool(available_results) and not flex_avail

    if action == "AVAILABLE_NEW":
        header = (
            "🚀 <b>[OCI MICRO CAPACITY AVAILABLE]</b>"
            if only_micro_avail
            else "🚀 <b>[OCI FLEX CAPACITY AVAILABLE]</b>"
        )
        footer = "Run <code>terraform apply</code> now before the Always Free pool fills up."
    elif action == "AVAILABLE_REMINDER":
        header = (
            "⏰ <b>[OCI MICRO CAPACITY STILL AVAILABLE]</b>"
            if only_micro_avail
            else "⏰ <b>[OCI FLEX CAPACITY STILL AVAILABLE]</b>"
        )
        footer = "Capacity window is still open."
    else:
        header = (
            "⚠️ <b>[OCI CAPACITY CLOSED]</b>"
            if multi_shape
            else "⚠️ <b>[OCI FLEX CAPACITY CLOSED]</b>"
        )
        footer = "Capacity returned to unavailable; monitor will alert again when it reopens."

    shape_label = "Shapes" if multi_shape else "Shape"
    lines = [
        header,
        f"• <b>Time</b>: <code>{ts}</code>",
        f"• <b>Region</b>: <code>{safe_region}</code>",
        f"• <b>AD</b>: <code>{safe_ad}</code>",
        f"• <b>{shape_label}</b>: <code>{safe_shapes}</code>",
    ]
    if best_avail is not None:
        best_prefix = f"{html.escape(best_avail.shape)} — " if multi_shape else ""
        lines.append(
            f"• <b>Best Available</b>: <code>{best_prefix}{best_avail.ocpus:g} OCPUs / {best_avail.memory_gb:g} GB RAM</code>"
        )

    if len(ad_results) == 1:
        r = ad_results[0]
        if "flex" in r.shape.lower() and best_avail is None:
            lines.append(
                f"• <b>Config</b>: <code>{r.ocpus:g} OCPUs / {r.memory_gb:g} GB RAM</code>"
            )
        lines.append(f"• <b>Status</b>: <code>{html.escape(r.availability_status)}</code>")
        if r.available_count is not None:
            lines.append(f"• <b>Available Count</b>: <code>{r.available_count}</code>")
    else:
        lines.append("• <b>Checked Configurations</b>:")
        for r in ad_results:
            icon = "🟢" if r.is_available else ("⚠️" if r.error else "🔴")
            count_note = f" (count={r.available_count})" if r.available_count is not None else ""
            if multi_shape:
                short_shape = (
                    "A1.Flex"
                    if r.shape == "VM.Standard.A1.Flex"
                    else ("E2.1.Micro" if r.shape == MICRO_SHAPE else r.shape)
                )
                label = f"{short_shape} {r.ocpus:g}c / {r.memory_gb:g} GB"
            else:
                label = f"{r.ocpus:g}c / {r.memory_gb:g} GB"
            lines.append(
                f"  {icon} <code>{html.escape(label)}</code>: "
                f"<code>{html.escape(r.availability_status)}</code>{count_note}"
            )

    lines.append(footer)
    return "\n".join(lines)


def send_telegram_message(
    message: str,
    *,
    bot_token: str | None = None,
    chat_id: str | None = None,
    timeout: float = 8.0,
) -> bool:
    """
    Send an HTML-formatted message via Telegram `sendMessage` (never touches `getUpdates`).
    Includes plain-text retry fallback if Telegram rejects HTML entities.
    """
    token = (
        bot_token if bot_token is not None else os.environ.get("TELEGRAM_BOT_TOKEN", "")
    ).strip()
    target_chat = (
        chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")
    ).strip()
    if not token or not target_chat or target_chat == "ZeroTradeStockBot":
        print(
            "[Capacity Monitor Warning] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not configured.",
            file=sys.stderr,
        )
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": target_chat, "text": message, "parse_mode": "HTML"},
            timeout=timeout,
        )
        if resp.status_code == 200:
            return True
        try:
            err_desc = str(resp.json().get("description", "Unknown error"))
        except Exception:
            err_desc = resp.text or f"HTTP {resp.status_code}"

        if "can't parse entities" in err_desc.lower():
            plain_text = re.sub(r"<[^>]*>", "", message)
            fallback_resp = requests.post(
                url,
                json={"chat_id": target_chat, "text": plain_text},
                timeout=timeout,
            )
            if fallback_resp.status_code == 200:
                return True

        print(
            f"[Capacity Monitor Warning] Telegram API error ({resp.status_code}): {err_desc}",
            file=sys.stderr,
        )
        return False
    except Exception as exc:
        print(f"[Capacity Monitor Error] Failed to send Telegram message: {exc}", file=sys.stderr)
        return False


def run_capacity_check(
    *,
    auth_mode: str = "auto",
    profile: str = "DEFAULT",
    compartment_id: str | None = None,
    availability_domains: list[str] | None = None,
    shape: str = "VM.Standard.A1.Flex",
    ocpus: float | None = None,
    memory_gb: float | None = None,
    sizes: list[tuple[float, float]] | None = None,
    sizes_spec: str | None = None,
    include_micro: bool | None = None,
    state_file: Path = _DEFAULT_STATE_FILE,
    renotify_minutes: int = 60,
    notify_unavailable: bool = True,
    dry_run: bool = False,
) -> MonitorRunSummary:
    """Execute one full OCI capacity check across target ADs & sizes and dispatch grouped Telegram alerts."""
    _load_dotenv_if_needed()
    now = _now_ist()
    target_sizes = resolve_target_sizes(
        shape,
        sizes=sizes,
        sizes_spec=sizes_spec,
        ocpus=ocpus,
        memory_gb=memory_gb,
    )
    probe_micro = resolve_include_micro(
        shape,
        include_micro=include_micro,
        ocpus=ocpus,
        memory_gb=memory_gb,
    )
    compute_client, identity_client, meta = build_oci_clients(auth_mode=auth_mode, profile=profile)

    resolved_compartment = (
        (compartment_id or "").strip()
        or os.environ.get("OCI_CAPACITY_COMPARTMENT_ID", "").strip()
        or os.environ.get("OCI_COMPARTMENT_OCID", "").strip()
        or meta.get("compartment_id", "").strip()
    )
    if not resolved_compartment:
        raise RuntimeError(
            "Could not determine OCI compartment OCID. Pass --compartment-id or set "
            "OCI_CAPACITY_COMPARTMENT_ID."
        )

    region = meta.get("region", "")
    target_ads = resolve_availability_domains(
        identity_client=identity_client,
        compartment_id=resolved_compartment,
        explicit_ads=availability_domains or [],
        imds_ad=meta.get("availability_domain", ""),
    )

    state = load_monitor_state(state_file)
    entries: dict[str, Any] = state.setdefault("entries", {})
    results: list[ShapeCheckResult] = []
    notifications_sent: list[dict[str, str]] = []

    for ad in target_ads:
        ad_results = check_ad_capacities(
            compute_client=compute_client,
            compartment_id=resolved_compartment,
            availability_domain=ad,
            shape=shape,
            sizes=target_sizes,
            region=region,
            include_micro=probe_micro,
        )
        results.extend(ad_results)

        pending_actions: list[tuple[ShapeCheckResult, str, str, dict[str, Any]]] = []
        for result in ad_results:
            key = make_state_key(result)
            prev_entry = entries.get(key) if isinstance(entries.get(key), dict) else None
            action = evaluate_notification_action(
                prev_entry,
                result,
                now,
                renotify_minutes=renotify_minutes,
                notify_unavailable=notify_unavailable,
            )
            new_entry = dict(prev_entry or {})
            new_entry["last_checked_at"] = now.isoformat()
            new_entry["last_status"] = result.availability_status
            if result.error is not None:
                new_entry["last_error"] = result.error
            else:
                new_entry.pop("last_error", None)
            entries[key] = new_entry
            if action is not None:
                pending_actions.append((result, action, key, new_entry))

        if not pending_actions:
            continue

        # Collapse multiple size transitions in the same AD into one Telegram message.
        avail_actions = [
            p for p in pending_actions if p[1] in ("AVAILABLE_NEW", "AVAILABLE_REMINDER")
        ]
        if avail_actions:
            group_action = (
                "AVAILABLE_NEW"
                if any(p[1] == "AVAILABLE_NEW" for p in avail_actions)
                else "AVAILABLE_REMINDER"
            )
            msg = format_ad_capacity_alert(group_action, ad_results, now)
            if dry_run:
                notifications_sent.append({"ad": ad, "action": group_action, "status": "DRY_RUN"})
            elif send_telegram_message(msg):
                for result, _, _, new_entry in avail_actions:
                    new_entry["last_notified_at"] = now.isoformat()
                    new_entry["last_notified_status"] = result.availability_status
                notifications_sent.append({"ad": ad, "action": group_action, "status": "SENT"})
            else:
                notifications_sent.append({"ad": ad, "action": group_action, "status": "FAILED"})
            continue

        # All remaining actions are BECAME_UNAVAILABLE (none currently newly/reminded available).
        closed_actions = [p for p in pending_actions if p[1] == "BECAME_UNAVAILABLE"]
        if closed_actions:
            msg = format_ad_capacity_alert("BECAME_UNAVAILABLE", ad_results, now)
            if dry_run:
                notifications_sent.append(
                    {"ad": ad, "action": "BECAME_UNAVAILABLE", "status": "DRY_RUN"}
                )
            elif send_telegram_message(msg):
                for result, _, _, new_entry in closed_actions:
                    new_entry["last_notified_at"] = now.isoformat()
                    new_entry["last_notified_status"] = result.availability_status
                notifications_sent.append(
                    {"ad": ad, "action": "BECAME_UNAVAILABLE", "status": "SENT"}
                )
            else:
                notifications_sent.append(
                    {"ad": ad, "action": "BECAME_UNAVAILABLE", "status": "FAILED"}
                )

    if not dry_run:
        save_monitor_state(state_file, state)

    return MonitorRunSummary(
        checked_at=now.isoformat(),
        compartment_id=resolved_compartment,
        region=region,
        results=results,
        notifications_sent=notifications_sent,
        dry_run=dry_run,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Monitor OCI Flex VM capacity and alert on Telegram when AVAILABLE."
    )
    parser.add_argument(
        "--auth",
        default="auto",
        choices=["auto", "instance_principal", "config"],
        help="OCI authentication mode (default: auto).",
    )
    parser.add_argument(
        "--profile",
        default="DEFAULT",
        help="OCI config profile when --auth config is used (default: DEFAULT).",
    )
    parser.add_argument(
        "--compartment-id",
        default=None,
        help="OCI compartment/tenancy OCID (defaults to OCI_CAPACITY_COMPARTMENT_ID or IMDS).",
    )
    parser.add_argument(
        "--availability-domain",
        action="append",
        default=[],
        help="Availability Domain name (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--shape",
        default=os.environ.get("OCI_CAPACITY_SHAPE", "VM.Standard.A1.Flex"),
        help="Target OCI compute shape (default: VM.Standard.A1.Flex).",
    )
    parser.add_argument(
        "--sizes",
        default=None,
        help=(
            "Comma-separated Flex sizes '<ocpus>x<memory_gb>' "
            f"(default/env OCI_CAPACITY_SIZES: {DEFAULT_FLEX_SIZES_SPEC})."
        ),
    )
    parser.add_argument(
        "--ocpus",
        type=float,
        default=None,
        help="Single-size OCPU override (disables multi-size ladder unless --sizes is set).",
    )
    parser.add_argument(
        "--memory-gb",
        type=float,
        default=None,
        help="Single-size RAM GB override (paired with --ocpus).",
    )
    parser.add_argument(
        "--no-micro",
        action="store_true",
        help=f"Disable probing {MICRO_SHAPE} alongside Flex sizes.",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=_DEFAULT_STATE_FILE,
        help=f"JSON state file for alert deduplication (default: {_DEFAULT_STATE_FILE}).",
    )
    parser.add_argument(
        "--renotify-minutes",
        type=int,
        default=60,
        help="Reminder interval in minutes while still AVAILABLE (0 = transition only; default: 60).",
    )
    parser.add_argument(
        "--no-unavailable-alert",
        action="store_true",
        help="Suppress Telegram alert when AVAILABLE transitions back to unavailable.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Query OCI capacity without sending Telegram messages or saving state.",
    )
    parser.add_argument(
        "--test-alert",
        action="store_true",
        help="Send a verification Telegram alert and exit.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON summary to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for OCI Flex capacity monitoring."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.test_alert:
        _load_dotenv_if_needed()
        ts = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
        target_sizes = resolve_target_sizes(
            args.shape,
            sizes_spec=args.sizes,
            ocpus=args.ocpus,
            memory_gb=args.memory_gb,
        )
        size_labels = ", ".join(f"{c:g}c/{m:g}GB" for c, m in target_sizes)
        msg = (
            "🧪 <b>[OCI FLEX CAPACITY MONITOR TEST]</b>\n"
            f"• <b>Time</b>: <code>{ts}</code>\n"
            f"• <b>Target Shape</b>: <code>{html.escape(args.shape)}</code>\n"
            f"• <b>Target Sizes</b>: <code>{html.escape(size_labels)}</code>\n"
            "Telegram alert delivery is configured and working."
        )
        ok = send_telegram_message(msg)
        if not ok:
            return 1
        print("[Capacity Monitor] Test Telegram alert sent.")
        return 0

    env_ads = os.environ.get("OCI_CAPACITY_AD", "").strip()
    ads = list(args.availability_domain or [])
    if not ads and env_ads:
        ads = [env_ads]

    try:
        summary = run_capacity_check(
            auth_mode=args.auth,
            profile=args.profile,
            compartment_id=args.compartment_id,
            availability_domains=ads,
            shape=args.shape,
            ocpus=args.ocpus,
            memory_gb=args.memory_gb,
            sizes_spec=args.sizes,
            include_micro=False if args.no_micro else None,
            state_file=args.state_file,
            renotify_minutes=args.renotify_minutes,
            notify_unavailable=not args.no_unavailable_alert,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[Capacity Monitor Error] {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = {
            "checked_at": summary.checked_at,
            "compartment_id": summary.compartment_id,
            "region": summary.region,
            "dry_run": summary.dry_run,
            "results": [asdict(r) for r in summary.results],
            "notifications_sent": summary.notifications_sent,
        }
        print(json.dumps(payload, indent=2))
    else:
        for r in summary.results:
            if r.error:
                print(
                    f"[Capacity Monitor] {r.availability_domain} | {r.shape} "
                    f"({r.ocpus:g}c/{r.memory_gb:g}GB) -> ERROR: {r.error}"
                )
            else:
                count_str = f" (count={r.available_count})" if r.available_count is not None else ""
                print(
                    f"[Capacity Monitor] {r.availability_domain} | {r.shape} "
                    f"({r.ocpus:g}c/{r.memory_gb:g}GB) -> {r.availability_status}{count_str}"
                )
        for note in summary.notifications_sent:
            print(
                f"[Capacity Monitor] Notification {note['action']} for {note['ad']}: {note['status']}"
            )

    if summary.results and all(r.error is not None for r in summary.results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
