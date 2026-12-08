#!/usr/bin/env python3
"""
Push local `.env` contents to the OCI Vault secret (`zerodha-agent-env`).

Reads `vault_secret_ocid` automatically from `terraform/oci/terraform.tfvars`
(or `OCI_SECRET_OCID` / `--secret-id`), base64-encodes `.env` in memory, and
creates a new `CURRENT` secret version via `oci vault secret update-base64`
without echoing any secret values to stdout/stderr.

Usage Examples:
    # Preview parsed `.env` keys and target Secret OCID without uploading
    python terraform/oci/push_env_secret.py --dry-run

    # Push local `.env` as the new CURRENT OCI Vault secret version
    python terraform/oci/push_env_secret.py

    # Push local `.env` and restart `zerodha-agent.service` over Tailscale SSH
    python terraform/oci/push_env_secret.py --restart-vm

    # Override `.env`, `terraform.tfvars`, secret OCID, or rotation stage
    python terraform/oci/push_env_secret.py \\
        --env-file .env \\
        --tfvars terraform/oci/terraform.tfvars \\
        --secret-id ocid1.vaultsecret... \\
        --stage CURRENT \\
        --ssh-host ubuntu@zerodha-agent \\
        --restart-vm

Flags:
    --env-file PATH    Path to local `.env` file (default: <repo>/.env)
    --tfvars PATH      Path to Terraform tfvars containing `vault_secret_ocid`
                       (default: terraform/oci/terraform.tfvars)
    --secret-id OCID   Explicit OCI Vault Secret OCID (overrides tfvars & env)
    --stage STAGE      Vault secret stage: CURRENT (default) or PENDING
    --oci-bin PATH     Path to `oci` CLI executable (default: PATH lookup)
    --restart-vm       Run `ssh <ssh-host> "sudo systemctl restart zerodha-agent"`
                       after the secret update succeeds
    --ssh-host HOST    SSH target for `--restart-vm` (default: ubuntu@zerodha-agent)
    --dry-run          Validate `.env`, secret OCID, and `oci` CLI without uploading
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ENV_FILE = _REPO_ROOT / ".env"
_DEFAULT_TFVARS = Path(__file__).resolve().parent / "terraform.tfvars"
_TFVARS_SECRET_RE = re.compile(r'^\s*vault_secret_ocid\s*=\s*"([^"]+)"\s*(?:#.*)?$')
_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9._@-]+$")


def extract_secret_ocid_from_tfvars(tfvars_path: Path) -> str:
    """Extract `vault_secret_ocid` from a Terraform `.tfvars` file if present."""
    if not tfvars_path.is_file():
        return ""
    for line in tfvars_path.read_text(encoding="utf-8").splitlines():
        match = _TFVARS_SECRET_RE.match(line)
        if match:
            return match.group(1).strip()
    return ""


def resolve_secret_ocid(
    explicit_secret_id: str | None,
    tfvars_path: Path,
) -> str:
    """Resolve target OCI Vault secret OCID from CLI flag, env var, or tfvars."""
    candidates = [
        (explicit_secret_id or "").strip(),
        os.environ.get("OCI_SECRET_OCID", "").strip(),
        extract_secret_ocid_from_tfvars(tfvars_path),
    ]
    for candidate in candidates:
        if candidate and candidate.startswith("ocid1.vaultsecret."):
            return candidate
    raise ValueError(
        "No valid `ocid1.vaultsecret.*` OCID found. Pass `--secret-id`, set "
        "`OCI_SECRET_OCID`, or define `vault_secret_ocid` in `terraform/oci/terraform.tfvars`."
    )


def parse_env_keys(env_text: str) -> list[str]:
    """Return declared variable names in `.env` without exposing their values."""
    keys: list[str] = []
    for raw_line in env_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        if key:
            keys.append(key)
    return keys


def build_oci_update_command(
    oci_bin: str,
    secret_ocid: str,
    env_b64: str,
    stage: str = "CURRENT",
) -> list[str]:
    """Build the `oci vault secret update-base64` argument vector."""
    return [
        oci_bin,
        "vault",
        "secret",
        "update-base64",
        "--secret-id",
        secret_ocid,
        "--secret-content-content",
        env_b64,
        "--secret-content-stage",
        stage,
        "--force",
    ]


def resolve_oci_binary(explicit_bin: str | None = None) -> str:
    """Locate the `oci` CLI binary via explicit path, PATH, or standard install path."""
    if explicit_bin:
        return explicit_bin
    found = shutil.which("oci")
    if found:
        return found
    windows_default = Path(r"C:\Program Files (x86)\Oracle\oci_cli\oci.exe")
    if windows_default.is_file():
        return str(windows_default)
    raise FileNotFoundError(
        "Could not find `oci` CLI on PATH. Install OCI CLI or pass `--oci-bin`."
    )


def mask_ocid(ocid: str) -> str:
    """Return a shortened OCID representation suitable for status logs."""
    if len(ocid) <= 28:
        return ocid
    return f"{ocid[:20]}...{ocid[-6:]}"


@dataclass
class PushSummary:
    """Structured result returned by `push_env_secret()`."""

    env_file: str
    secret_ocid: str
    stage: str
    key_count: int
    keys: list[str]
    dry_run: bool
    version_number: int | None = None
    lifecycle_state: str | None = None
    vm_restarted: bool = False


def push_env_secret(
    env_file: Path,
    tfvars_path: Path,
    *,
    secret_id: str | None = None,
    stage: str = "CURRENT",
    oci_bin: str | None = None,
    dry_run: bool = False,
    restart_vm: bool = False,
    ssh_host: str = "ubuntu@zerodha-agent",
) -> PushSummary:
    """Validate, encode, and push `.env` to OCI Vault (`zerodha-agent-env`)."""
    if not env_file.is_file():
        raise FileNotFoundError(f"`.env` file not found: {env_file}")

    raw_bytes = env_file.read_bytes()
    if not raw_bytes.strip():
        raise ValueError(f"`.env` file is empty: {env_file}")

    env_text = raw_bytes.decode("utf-8")
    keys = parse_env_keys(env_text)
    if not keys:
        raise ValueError(f"No KEY=VALUE entries found in {env_file}")

    target_ocid = resolve_secret_ocid(secret_id, tfvars_path)
    resolved_oci = resolve_oci_binary(oci_bin)

    summary = PushSummary(
        env_file=str(env_file),
        secret_ocid=mask_ocid(target_ocid),
        stage=stage,
        key_count=len(keys),
        keys=keys,
        dry_run=dry_run,
    )

    if dry_run:
        return summary

    env_b64 = base64.b64encode(raw_bytes).decode("ascii")
    cmd = build_oci_update_command(resolved_oci, target_ocid, env_b64, stage=stage)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Unknown OCI CLI error").strip()
        raise RuntimeError(f"OCI secret update failed: {err}")

    try:
        payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except json.JSONDecodeError:
        payload = {}

    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    raw_ver = data.get("current-version-number")
    summary.version_number = raw_ver if isinstance(raw_ver, int) else None
    raw_state = data.get("lifecycle-state")
    summary.lifecycle_state = raw_state if isinstance(raw_state, str) else None

    if restart_vm:
        if not _SSH_HOST_RE.fullmatch(ssh_host):
            raise ValueError(f"Invalid SSH host format: {ssh_host!r}")
        ssh_proc = subprocess.run(
            ["ssh", ssh_host, "sudo systemctl restart zerodha-agent"],
            capture_output=True,
            text=True,
            check=False,
        )
        if ssh_proc.returncode != 0:
            err = (ssh_proc.stderr or ssh_proc.stdout or "Unknown SSH error").strip()
            raise RuntimeError(f"VM service restart failed: {err}")
        summary.vm_restarted = True

    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for `push_env_secret.py`."""
    parser = argparse.ArgumentParser(
        description=(
            "Base64-encode local `.env` and push a new version to OCI Vault (`zerodha-agent-env`)."
        )
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=_DEFAULT_ENV_FILE,
        help=f"Path to `.env` file (default: {_DEFAULT_ENV_FILE})",
    )
    parser.add_argument(
        "--tfvars",
        type=Path,
        default=_DEFAULT_TFVARS,
        help=f"Path to terraform.tfvars (default: {_DEFAULT_TFVARS})",
    )
    parser.add_argument(
        "--secret-id",
        default=None,
        help="Override `vault_secret_ocid` from terraform.tfvars / OCI_SECRET_OCID",
    )
    parser.add_argument(
        "--stage",
        choices=("CURRENT", "PENDING"),
        default="CURRENT",
        help="Secret version stage (default: CURRENT)",
    )
    parser.add_argument(
        "--oci-bin",
        default=None,
        help="Path to `oci` CLI executable (default: PATH lookup)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs without calling OCI Vault",
    )
    parser.add_argument(
        "--restart-vm",
        action="store_true",
        help="Restart `zerodha-agent.service` over SSH after uploading the secret",
    )
    parser.add_argument(
        "--ssh-host",
        default="ubuntu@zerodha-agent",
        help="SSH host target used with `--restart-vm` (default: ubuntu@zerodha-agent)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for uploading `.env` to OCI Vault."""
    args = build_arg_parser().parse_args(argv)
    try:
        result = push_env_secret(
            env_file=args.env_file,
            tfvars_path=args.tfvars,
            secret_id=args.secret_id,
            stage=args.stage,
            oci_bin=args.oci_bin,
            dry_run=args.dry_run,
            restart_vm=args.restart_vm,
            ssh_host=args.ssh_host,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    action = "Dry-run validated" if result.dry_run else "Updated OCI Vault secret"
    keys_display = ", ".join(result.keys)
    print(
        f"[OK] {action}: {result.secret_ocid} | stage={result.stage} | "
        f"keys={result.key_count} ({keys_display})"
    )
    if result.version_number is not None:
        print(f"     version={result.version_number} state={result.lifecycle_state}")
    if result.vm_restarted:
        print(f"     restarted zerodha-agent on {args.ssh_host}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
