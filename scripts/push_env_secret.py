#!/usr/bin/env python3
"""
Push local `.env` contents to the OCI Vault secret (`zerodha-agent-env`).

Reads `vault_secret_ocid` automatically from `terraform/oci/terraform.tfvars`
(or `OCI_SECRET_OCID` / `--secret-id`), base64-encodes `.env` in memory, and
creates a new `CURRENT` secret version via `oci vault secret update-base64`
without echoing any secret values to stdout/stderr.

Usage Examples:
    # Preview parsed `.env` keys and target Secret OCID without uploading
    python scripts/push_env_secret.py --dry-run

    # Push local `.env` as the new CURRENT OCI Vault secret version
    python scripts/push_env_secret.py

    # Push local `.env` and restart `zerodha-agent.service` over Tailscale SSH
    python scripts/push_env_secret.py --restart-vm

    # Override `.env`, `terraform.tfvars`, secret OCID, or rotation stage
    python scripts/push_env_secret.py \\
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
import sys
from dataclasses import dataclass
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from oci_vault_common import (  # noqa: E402
    extract_tfvars_var,
    mask_ocid,
    resolve_oci_binary,
    run_vm_ssh_command,
    upload_vault_secret_bytes,
)
from oci_vault_common import (  # noqa: E402
    resolve_secret_ocid as _resolve_vault_secret_ocid,
)

_REPO_ROOT = _SCRIPT_DIR.parent
_DEFAULT_ENV_FILE = _REPO_ROOT / ".env"
_DEFAULT_TFVARS = _REPO_ROOT / "terraform" / "oci" / "terraform.tfvars"


def extract_secret_ocid_from_tfvars(tfvars_path: Path) -> str:
    """Extract `vault_secret_ocid` from a Terraform `.tfvars` file if present."""
    return extract_tfvars_var(tfvars_path, "vault_secret_ocid")


def resolve_secret_ocid(
    explicit_secret_id: str | None,
    tfvars_path: Path,
) -> str:
    """Resolve target OCI Vault secret OCID from CLI flag, env var, or tfvars."""
    return _resolve_vault_secret_ocid(
        explicit_secret_id,
        "OCI_SECRET_OCID",
        tfvars_path,
        "vault_secret_ocid",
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

    upload = upload_vault_secret_bytes(raw_bytes, target_ocid, resolved_oci, stage=stage)
    summary.version_number = upload.version_number
    summary.lifecycle_state = upload.lifecycle_state

    if restart_vm:
        run_vm_ssh_command(ssh_host, "sudo systemctl restart zerodha-agent")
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
