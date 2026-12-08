#!/usr/bin/env python3
"""
Push a Tailscale Auth Key to the OCI Vault secret (`tailscale-auth-key`).

Reads `tailscale_auth_key_secret_ocid` automatically from
`terraform/oci/terraform.tfvars` (or `OCI_TAILSCALE_SECRET_OCID` / `--secret-id`),
reads the auth key securely from `--key-file`, `--stdin`, `TAILSCALE_AUTH_KEY`,
or an interactive masked prompt (so keys never enter shell command history),
strips trailing whitespace, and pushes a new `CURRENT` version via
`oci vault secret update-base64`.

Usage Examples:
    # Interactive masked prompt + upload to OCI Vault
    python scripts/push_tailscale_secret.py

    # Read from a file and dry-run validate without uploading
    python scripts/push_tailscale_secret.py --key-file tailscale.key --dry-run

    # Read from stdin pipe (PowerShell / Bash) without echoing
    $key | python scripts/push_tailscale_secret.py --stdin

    # Push new key and re-run join-tailscale.sh on the live VM over SSH
    python scripts/push_tailscale_secret.py --rejoin-vm

Flags:
    --key-file PATH    Read Tailscale auth key from file instead of prompt/stdin
    --stdin            Read Tailscale auth key from stdin
    --allow-any-key    Allow keys that do not begin with `tskey-auth-`
    --tfvars PATH      Path to Terraform tfvars containing
                       `tailscale_auth_key_secret_ocid`
                       (default: terraform/oci/terraform.tfvars)
    --secret-id OCID   Explicit OCI Vault Secret OCID (overrides tfvars & env)
    --stage STAGE      Vault secret stage: CURRENT (default) or PENDING
    --oci-bin PATH     Path to `oci` CLI executable (default: PATH lookup)
    --rejoin-vm        Run `ssh <ssh-host> "sudo /usr/local/bin/join-tailscale.sh"`
                       after updating Vault
    --ssh-host HOST    SSH target for `--rejoin-vm` (default: ubuntu@zerodha-agent)
    --dry-run          Validate key, secret OCID, and `oci` CLI without uploading
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from dataclasses import dataclass
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from oci_vault_common import (  # noqa: E402
    mask_ocid,
    resolve_oci_binary,
    resolve_secret_ocid,
    run_vm_ssh_command,
    upload_vault_secret_bytes,
)

_REPO_ROOT = _SCRIPT_DIR.parent
_DEFAULT_TFVARS = _REPO_ROOT / "terraform" / "oci" / "terraform.tfvars"


@dataclass
class TailscalePushSummary:
    """Structured result returned by `push_tailscale_secret()`."""

    secret_ocid: str
    stage: str
    key_length: int
    dry_run: bool
    version_number: int | None = None
    lifecycle_state: str | None = None
    vm_rejoined: bool = False


def read_tailscale_auth_key(
    *,
    key_file: Path | None = None,
    use_stdin: bool = False,
    allow_any_key: bool = False,
) -> str:
    """Load and validate a Tailscale auth key without exposing it in CLI args."""
    if key_file is not None and use_stdin:
        raise ValueError("Pass either `--key-file` or `--stdin`, not both.")

    if key_file is not None:
        if not key_file.is_file():
            raise FileNotFoundError(f"Key file not found: {key_file}")
        raw_key = key_file.read_text(encoding="utf-8")
    elif use_stdin:
        raw_key = sys.stdin.read()
    elif "TAILSCALE_AUTH_KEY" in os.environ:
        raw_key = os.environ["TAILSCALE_AUTH_KEY"]
    elif sys.stdin.isatty():
        try:
            raw_key = getpass.getpass("Tailscale Auth Key (hidden): ")
        except EOFError as exc:
            raise ValueError("Tailscale auth key input is empty or aborted.") from exc
    else:
        raise ValueError(
            "No Tailscale auth key provided. Use `--key-file`, `--stdin`, "
            "`TAILSCALE_AUTH_KEY`, or run interactively."
        )

    cleaned = raw_key.strip()
    if not cleaned:
        raise ValueError("Tailscale auth key cannot be empty or whitespace-only.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("Tailscale auth key cannot contain whitespace characters.")
    if not allow_any_key:
        if not cleaned.startswith("tskey-auth-") or len(cleaned) <= len("tskey-auth-"):
            raise ValueError(
                "Tailscale auth key must start with `tskey-auth-` and include the token "
                "value. Pass `--allow-any-key` if using another key format."
            )
    return cleaned


def push_tailscale_secret(
    tfvars_path: Path,
    *,
    key_file: Path | None = None,
    use_stdin: bool = False,
    allow_any_key: bool = False,
    secret_id: str | None = None,
    stage: str = "CURRENT",
    oci_bin: str | None = None,
    dry_run: bool = False,
    rejoin_vm: bool = False,
    ssh_host: str = "ubuntu@zerodha-agent",
) -> TailscalePushSummary:
    """Validate, encode, and push a Tailscale auth key to OCI Vault."""
    auth_key = read_tailscale_auth_key(
        key_file=key_file,
        use_stdin=use_stdin,
        allow_any_key=allow_any_key,
    )
    target_ocid = resolve_secret_ocid(
        secret_id,
        "OCI_TAILSCALE_SECRET_OCID",
        tfvars_path,
        "tailscale_auth_key_secret_ocid",
    )
    resolved_oci = resolve_oci_binary(oci_bin)

    summary = TailscalePushSummary(
        secret_ocid=mask_ocid(target_ocid),
        stage=stage,
        key_length=len(auth_key),
        dry_run=dry_run,
    )
    if dry_run:
        return summary

    upload = upload_vault_secret_bytes(
        auth_key.encode("utf-8"),
        target_ocid,
        resolved_oci,
        stage=stage,
    )
    summary.version_number = upload.version_number
    summary.lifecycle_state = upload.lifecycle_state

    if rejoin_vm:
        run_vm_ssh_command(ssh_host, "sudo /usr/local/bin/join-tailscale.sh")
        summary.vm_rejoined = True

    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for `push_tailscale_secret.py`."""
    parser = argparse.ArgumentParser(
        description=(
            "Base64-encode a Tailscale auth key and push a new version to OCI Vault "
            "(`tailscale-auth-key`)."
        )
    )
    parser.add_argument(
        "--key-file",
        type=Path,
        default=None,
        help="Read Tailscale auth key from file instead of interactive prompt",
    )
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read Tailscale auth key from standard input",
    )
    parser.add_argument(
        "--allow-any-key",
        action="store_true",
        help="Accept keys that do not begin with `tskey-auth-`",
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
        help=(
            "Override `tailscale_auth_key_secret_ocid` from terraform.tfvars / "
            "OCI_TAILSCALE_SECRET_OCID"
        ),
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
        "--rejoin-vm",
        action="store_true",
        help="Run `sudo /usr/local/bin/join-tailscale.sh` over SSH after uploading",
    )
    parser.add_argument(
        "--ssh-host",
        default="ubuntu@zerodha-agent",
        help="SSH host target used with `--rejoin-vm` (default: ubuntu@zerodha-agent)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for uploading a Tailscale auth key to OCI Vault."""
    args = build_arg_parser().parse_args(argv)
    try:
        result = push_tailscale_secret(
            tfvars_path=args.tfvars,
            key_file=args.key_file,
            use_stdin=args.stdin,
            allow_any_key=args.allow_any_key,
            secret_id=args.secret_id,
            stage=args.stage,
            oci_bin=args.oci_bin,
            dry_run=args.dry_run,
            rejoin_vm=args.rejoin_vm,
            ssh_host=args.ssh_host,
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    action = "Dry-run validated" if result.dry_run else "Updated Tailscale Vault secret"
    print(
        f"[OK] {action}: {result.secret_ocid} | stage={result.stage} | "
        f"key_length={result.key_length}"
    )
    if result.version_number is not None:
        print(f"     version={result.version_number} state={result.lifecycle_state}")
    if result.vm_rejoined:
        print(f"     re-ran join-tailscale.sh on {args.ssh_host}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
