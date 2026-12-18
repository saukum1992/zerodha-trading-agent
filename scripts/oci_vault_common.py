"""
Shared helpers for pushing OCI Vault secrets (`zerodha-agent-env`, `tailscale-auth-key`)
and running post-update commands on the OCI VM over SSH.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9._@-]+$")
_DEFAULT_WINDOWS_OCI = Path(r"C:\Program Files (x86)\Oracle\oci_cli\oci.exe")


@dataclass
class SecretUploadResult:
    """Metadata returned after updating an OCI Vault secret version."""

    secret_ocid: str
    stage: str
    version_number: int | None = None
    lifecycle_state: str | None = None


def extract_tfvars_var(tfvars_path: Path, var_name: str) -> str:
    """Extract a quoted string variable from a Terraform `.tfvars` file if present."""
    if not tfvars_path.is_file():
        return ""
    pattern = re.compile(rf'^\s*{re.escape(var_name)}\s*=\s*"([^"]+)"\s*(?:#.*)?$')
    for line in tfvars_path.read_text(encoding="utf-8").splitlines():
        match = pattern.match(line)
        if match:
            return match.group(1).strip()
    return ""


_TFVARS_TO_STATE_RESOURCE = {
    "tailscale_auth_key_secret_ocid": "oci_vault_secret.tailscale_auth_key[0]",
    "vault_secret_ocid": "oci_vault_secret.app_env[0]",
}


def extract_secret_ocid_from_tfstate(tfvars_path: Path, tfvars_var: str) -> str:
    """Fallback: read `ocid1.vaultsecret.*` from Terraform state if tfvars is empty."""
    resource = _TFVARS_TO_STATE_RESOURCE.get(tfvars_var)
    if not resource:
        return ""
    tf_dir = tfvars_path.parent
    tf_bin = shutil.which("terraform") or shutil.which("terraform.exe")
    if not tf_bin or not tf_dir.is_dir():
        return ""
    try:
        res = subprocess.run(
            [tf_bin, f"-chdir={tf_dir}", "state", "show", "-no-color", resource],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except OSError:
        return ""
    if res.returncode != 0:
        return ""
    match = re.search(r'^\s*id\s*=\s*"(ocid1\.vaultsecret\.[^"]+)"', res.stdout, re.MULTILINE)
    return match.group(1).strip() if match else ""


def resolve_secret_ocid(
    explicit_secret_id: str | None,
    env_var: str,
    tfvars_path: Path,
    tfvars_var: str,
) -> str:
    """Resolve target `ocid1.vaultsecret.*` from CLI flag, env var, `terraform.tfvars`, or Terraform state."""
    candidates = [
        (explicit_secret_id or "").strip(),
        os.environ.get(env_var, "").strip(),
        extract_tfvars_var(tfvars_path, tfvars_var),
        extract_secret_ocid_from_tfstate(tfvars_path, tfvars_var),
    ]
    for candidate in candidates:
        if candidate and candidate.startswith("ocid1.vaultsecret."):
            return candidate
    raise ValueError(
        f"No valid `ocid1.vaultsecret.*` OCID found. Pass `--secret-id`, set "
        f"`{env_var}`, or define `{tfvars_var}` in `{tfvars_path}`."
    )


def resolve_oci_binary(explicit_bin: str | None = None) -> str:
    """Locate the `oci` CLI binary via explicit path, PATH, or standard install path."""
    if explicit_bin:
        return explicit_bin
    found = shutil.which("oci")
    if found:
        return found
    if _DEFAULT_WINDOWS_OCI.is_file():
        return str(_DEFAULT_WINDOWS_OCI)
    raise FileNotFoundError(
        "Could not find `oci` CLI on PATH. Install OCI CLI or pass `--oci-bin`."
    )


def mask_ocid(ocid: str) -> str:
    """Return a shortened OCID representation suitable for status logs."""
    if len(ocid) <= 28:
        return ocid
    return f"{ocid[:20]}...{ocid[-6:]}"


def build_oci_update_command(
    oci_bin: str,
    secret_ocid: str,
    content_b64: str,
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
        content_b64,
        "--secret-content-stage",
        stage,
        "--force",
    ]


def upload_vault_secret_bytes(
    raw_bytes: bytes,
    secret_ocid: str,
    oci_bin: str,
    stage: str = "CURRENT",
) -> SecretUploadResult:
    """Base64-encode raw bytes and create a new OCI Vault secret version."""
    if not raw_bytes or not raw_bytes.strip():
        raise ValueError("Vault secret payload cannot be empty or whitespace-only.")
    content_b64 = base64.b64encode(raw_bytes).decode("ascii")
    cmd = build_oci_update_command(oci_bin, secret_ocid, content_b64, stage=stage)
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
    raw_state = data.get("lifecycle-state")
    return SecretUploadResult(
        secret_ocid=mask_ocid(secret_ocid),
        stage=stage,
        version_number=raw_ver if isinstance(raw_ver, int) else None,
        lifecycle_state=raw_state if isinstance(raw_state, str) else None,
    )


def run_vm_ssh_command(ssh_host: str, remote_command: str) -> None:
    """Execute an operational command on the OCI VM over SSH."""
    if not _SSH_HOST_RE.fullmatch(ssh_host):
        raise ValueError(f"Invalid SSH host format: {ssh_host!r}")
    proc = subprocess.run(
        ["ssh", ssh_host, remote_command],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Unknown SSH error").strip()
        raise RuntimeError(f"VM SSH command failed: {err}")
