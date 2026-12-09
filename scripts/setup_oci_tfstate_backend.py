#!/usr/bin/env python3
"""
Bootstrap a private, versioned OCI Object Storage bucket for Terraform remote state
and migrate local `terraform/oci/terraform.tfstate` into it via Terraform's native
`backend "oci"` (Terraform >= 1.12, with built-in locking via `If-None-Match: *`).

Keeping Terraform state in a dedicated `<name_prefix>-tfstate` bucket (separate from
`<name_prefix>-state-backups`) ensures the OCI VM's Instance Principal Dynamic Group
has ZERO read/write permissions on `terraform.tfstate` and protects state with
Object Versioning at $0 within OCI's 20 GB Always Free Object Storage pool.

Usage Examples:
    # Preview bucket, backend.hcl path, and migration commands without making changes
    python scripts/setup_oci_tfstate_backend.py --dry-run

    # Create private versioned bucket, write terraform/oci/backend.hcl, and migrate state
    python scripts/setup_oci_tfstate_backend.py

    # Migrate and remove local terraform.tfstate* copies after verifying remote pull
    python scripts/setup_oci_tfstate_backend.py --cleanup-local-state

Flags:
    --tfvars PATH             Path to terraform.tfvars (default: terraform/oci/terraform.tfvars)
    --tf-dir PATH             Terraform module directory (default: terraform/oci)
    --backend-file PATH       Output backend config file (default: terraform/oci/backend.hcl)
    --compartment-id OCID     Compartment OCID for bucket creation (defaults to tfvars/env)
    --region REGION           OCI home region (defaults to tfvars or ap-mumbai-1)
    --name-prefix PREFIX      Resource prefix (defaults to tfvars or zerodha-agent)
    --bucket NAME             Object Storage bucket name (default: <name_prefix>-tfstate)
    --namespace NS            Object Storage namespace (auto-discovered via `oci os ns get`)
    --key PATH                State object key inside bucket (default: <name_prefix>/terraform.tfstate)
    --profile NAME            OCI CLI config profile (default: DEFAULT)
    --kms-key-id OCID         Optional OCI Vault KMS key OCID to include in backend.hcl
    --oci-bin PATH            Path to `oci` CLI executable (default: PATH lookup)
    --terraform-bin PATH      Path to `terraform` binary (default: PATH lookup)
    --no-migrate              Write backend.hcl and create bucket without running terraform init
    --cleanup-local-state     Remove local terraform.tfstate* files after verifying remote state pull
    --dry-run                 Validate inputs and print planned actions without executing commands
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from oci_vault_common import extract_tfvars_var, mask_ocid, resolve_oci_binary  # noqa: E402

_REPO_ROOT = _SCRIPT_DIR.parent
_DEFAULT_TF_DIR = _REPO_ROOT / "terraform" / "oci"
_DEFAULT_TFVARS = _DEFAULT_TF_DIR / "terraform.tfvars"


@dataclass
class BackendSetupSummary:
    """Structured result returned by `setup_oci_tfstate_backend()`."""

    bucket: str
    namespace: str
    key: str
    region: str
    backend_file: str
    bucket_created: bool = False
    migrated: bool = False
    local_state_removed: list[str] | None = None
    dry_run: bool = False


def resolve_terraform_binary(explicit_bin: str | None = None) -> str:
    """Locate the `terraform` executable via explicit path or PATH."""
    if explicit_bin:
        return explicit_bin
    found = shutil.which("terraform")
    if found:
        return found
    raise FileNotFoundError(
        "Could not find `terraform` on PATH. Install Terraform >= 1.12 or pass `--terraform-bin`."
    )


def fetch_oci_namespace(oci_bin: str, profile: str = "DEFAULT") -> str:
    """Query the tenancy's Object Storage namespace via `oci os ns get`."""
    proc = subprocess.run(
        [oci_bin, "os", "ns", "get", "--profile", profile],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Unknown OCI CLI error").strip()
        raise RuntimeError(f"Failed to resolve OCI Object Storage namespace: {err}")
    payload = json.loads(proc.stdout)
    ns = str(payload.get("data", "")).strip()
    if not ns:
        raise RuntimeError("`oci os ns get` returned an empty namespace.")
    return ns


def ensure_tfstate_bucket(
    oci_bin: str,
    *,
    compartment_id: str,
    namespace: str,
    bucket: str,
    profile: str = "DEFAULT",
) -> bool:
    """
    Ensure the private, versioned OCI Object Storage bucket exists.

    Returns True if a new bucket was created, False if it already existed.
    """
    get_proc = subprocess.run(
        [
            oci_bin,
            "os",
            "bucket",
            "get",
            "--bucket-name",
            bucket,
            "--namespace-name",
            namespace,
            "--profile",
            profile,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if get_proc.returncode == 0:
        try:
            data = json.loads(get_proc.stdout).get("data", {})
            versioning = str(data.get("versioning", ""))
            if versioning.lower() != "enabled":
                print(
                    f"[TFState Warning] Existing bucket '{bucket}' has versioning={versioning!r}; "
                    "recommend enabling Object Versioning in OCI Console/CLI."
                )
        except Exception:
            pass
        return False

    err_text = (get_proc.stderr or get_proc.stdout or "").strip()
    if "BucketNotFound" not in err_text and "404" not in err_text:
        raise RuntimeError(f"Failed to inspect bucket '{bucket}': {err_text}")

    if not compartment_id:
        raise ValueError(
            "Compartment OCID is required to create the bucket. Set `compartment_ocid` in "
            "`terraform/oci/terraform.tfvars` or pass `--compartment-id`."
        )

    create_proc = subprocess.run(
        [
            oci_bin,
            "os",
            "bucket",
            "create",
            "--compartment-id",
            compartment_id,
            "--namespace-name",
            namespace,
            "--name",
            bucket,
            "--public-access-type",
            "NoPublicAccess",
            "--versioning",
            "Enabled",
            "--profile",
            profile,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if create_proc.returncode != 0:
        create_err = (create_proc.stderr or create_proc.stdout or "Unknown error").strip()
        raise RuntimeError(f"Failed to create bucket '{bucket}': {create_err}")
    return True


def render_backend_hcl(
    *,
    bucket: str,
    namespace: str,
    key: str,
    region: str,
    profile: str = "DEFAULT",
    kms_key_id: str = "",
) -> str:
    """Render HCL content for Terraform's native `backend "oci"` configuration."""
    lines = [
        "# Generated by scripts/setup_oci_tfstate_backend.py (gitignored)",
        f'bucket              = "{bucket}"',
        f'namespace           = "{namespace}"',
        f'key                 = "{key}"',
        f'region              = "{region}"',
        'auth                = "ApiKey"',
        f'config_file_profile = "{profile}"',
    ]
    if kms_key_id.strip():
        lines.append(f'kms_key_id          = "{kms_key_id.strip()}"')
    return "\n".join(lines) + "\n"


def write_backend_hcl(backend_file: Path, content: str) -> None:
    """Atomically write `backend.hcl` with restrictive file permissions."""
    backend_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = backend_file.with_suffix(backend_file.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, backend_file)


def migrate_state_to_oci(terraform_bin: str, tf_dir: Path, backend_file: Path) -> None:
    """Initialize Terraform `backend \"oci\"` and migrate any local state into the bucket."""
    cmd = [
        terraform_bin,
        f"-chdir={tf_dir}",
        "init",
        "-migrate-state",
        "-force-copy",
        f"-backend-config={backend_file.resolve()}",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Unknown Terraform init error").strip()
        raise RuntimeError(f"Terraform state migration failed: {err}")


def cleanup_local_state_files(terraform_bin: str, tf_dir: Path) -> list[str]:
    """
    Verify remote state is readable via `terraform state pull`, then remove local
    `terraform.tfstate` and `terraform.tfstate.backup*` files.
    """
    pull_proc = subprocess.run(
        [terraform_bin, f"-chdir={tf_dir}", "state", "pull"],
        capture_output=True,
        text=True,
        check=False,
    )
    if pull_proc.returncode != 0:
        err = (pull_proc.stderr or pull_proc.stdout or "Unknown error").strip()
        raise RuntimeError(f"Refusing to delete local state; `terraform state pull` failed: {err}")
    try:
        state_json = json.loads(pull_proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "Refusing to delete local state; `terraform state pull` returned invalid JSON."
        ) from exc
    if not isinstance(state_json, dict) or "version" not in state_json:
        raise RuntimeError(
            "Refusing to delete local state; remote state JSON is missing expected `version` key."
        )

    removed: list[str] = []
    for candidate in sorted(tf_dir.glob("terraform.tfstate*")):
        if candidate.is_file():
            candidate.unlink()
            removed.append(candidate.name)
    return removed


def setup_oci_tfstate_backend(
    *,
    tfvars_path: Path = _DEFAULT_TFVARS,
    tf_dir: Path = _DEFAULT_TF_DIR,
    backend_file: Path | None = None,
    compartment_id: str | None = None,
    region: str | None = None,
    name_prefix: str | None = None,
    bucket: str | None = None,
    namespace: str | None = None,
    key: str | None = None,
    profile: str = "DEFAULT",
    kms_key_id: str = "",
    oci_bin: str | None = None,
    terraform_bin: str | None = None,
    migrate: bool = True,
    cleanup_local_state: bool = False,
    dry_run: bool = False,
) -> BackendSetupSummary:
    """Create private versioned OCI state bucket, write `backend.hcl`, and migrate state."""
    resolved_compartment = (
        (compartment_id or "").strip()
        or os.environ.get("OCI_COMPARTMENT_OCID", "").strip()
        or extract_tfvars_var(tfvars_path, "compartment_ocid")
    )
    resolved_region = (
        (region or "").strip() or extract_tfvars_var(tfvars_path, "region") or "ap-mumbai-1"
    )
    resolved_prefix = (
        (name_prefix or "").strip()
        or extract_tfvars_var(tfvars_path, "name_prefix")
        or "zerodha-agent"
    )
    resolved_bucket = (bucket or "").strip() or f"{resolved_prefix}-tfstate"
    resolved_key = (key or "").strip() or f"{resolved_prefix}/terraform.tfstate"
    target_backend_file = backend_file or (tf_dir / "backend.hcl")

    resolved_oci = resolve_oci_binary(oci_bin)
    resolved_tf = resolve_terraform_binary(terraform_bin) if migrate or cleanup_local_state else ""
    resolved_ns = (namespace or "").strip()

    if dry_run:
        return BackendSetupSummary(
            bucket=resolved_bucket,
            namespace=resolved_ns or "<auto-discovered via oci os ns get>",
            key=resolved_key,
            region=resolved_region,
            backend_file=str(target_backend_file),
            bucket_created=False,
            migrated=False,
            local_state_removed=[],
            dry_run=True,
        )

    if not resolved_ns:
        resolved_ns = fetch_oci_namespace(resolved_oci, profile=profile)

    bucket_created = ensure_tfstate_bucket(
        resolved_oci,
        compartment_id=resolved_compartment,
        namespace=resolved_ns,
        bucket=resolved_bucket,
        profile=profile,
    )

    hcl = render_backend_hcl(
        bucket=resolved_bucket,
        namespace=resolved_ns,
        key=resolved_key,
        region=resolved_region,
        profile=profile,
        kms_key_id=kms_key_id,
    )
    write_backend_hcl(target_backend_file, hcl)

    migrated = False
    if migrate:
        migrate_state_to_oci(resolved_tf, tf_dir, target_backend_file)
        migrated = True

    removed: list[str] = []
    if cleanup_local_state:
        removed = cleanup_local_state_files(resolved_tf, tf_dir)

    if resolved_compartment:
        print(f"[TFState] Compartment: {mask_ocid(resolved_compartment)}")

    return BackendSetupSummary(
        bucket=resolved_bucket,
        namespace=resolved_ns,
        key=resolved_key,
        region=resolved_region,
        backend_file=str(target_backend_file),
        bucket_created=bucket_created,
        migrated=migrated,
        local_state_removed=removed,
        dry_run=False,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Configure Terraform native `backend "oci"` on a private versioned OCI bucket.'
    )
    parser.add_argument("--tfvars", type=Path, default=_DEFAULT_TFVARS)
    parser.add_argument("--tf-dir", type=Path, default=_DEFAULT_TF_DIR)
    parser.add_argument("--backend-file", type=Path, default=None)
    parser.add_argument("--compartment-id", default=None)
    parser.add_argument("--region", default=None)
    parser.add_argument("--name-prefix", default=None)
    parser.add_argument("--bucket", default=None)
    parser.add_argument("--namespace", default=None)
    parser.add_argument("--key", default=None)
    parser.add_argument("--profile", default="DEFAULT")
    parser.add_argument("--kms-key-id", default="")
    parser.add_argument("--oci-bin", default=None)
    parser.add_argument("--terraform-bin", default=None)
    parser.add_argument("--no-migrate", action="store_true")
    parser.add_argument("--cleanup-local-state", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for OCI Terraform remote state setup and migration."""
    args = _build_parser().parse_args(argv)
    try:
        summary = setup_oci_tfstate_backend(
            tfvars_path=args.tfvars,
            tf_dir=args.tf_dir,
            backend_file=args.backend_file,
            compartment_id=args.compartment_id,
            region=args.region,
            name_prefix=args.name_prefix,
            bucket=args.bucket,
            namespace=args.namespace,
            key=args.key,
            profile=args.profile,
            kms_key_id=args.kms_key_id,
            oci_bin=args.oci_bin,
            terraform_bin=args.terraform_bin,
            migrate=not args.no_migrate,
            cleanup_local_state=args.cleanup_local_state,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"[TFState Error] {exc}", file=sys.stderr)
        return 1

    if summary.dry_run:
        print(
            f"[TFState] Dry-run validated: bucket={summary.bucket}, key={summary.key}, "
            f"region={summary.region}, namespace={summary.namespace}, "
            f"backend_file={summary.backend_file}"
        )
        return 0

    print(
        f"[TFState] Bucket '{summary.bucket}' (namespace={summary.namespace}) "
        f"{'created' if summary.bucket_created else 'verified'}."
    )
    print(f"[TFState] Wrote {summary.backend_file}")
    if summary.migrated:
        print(f"[TFState] Migrated state to oci://{summary.bucket}/{summary.key}")
    if summary.local_state_removed:
        print(f"[TFState] Removed local state file(s): {', '.join(summary.local_state_removed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
