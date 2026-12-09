"""
Unit tests for `scripts/setup_oci_tfstate_backend.py`.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from tests._isolation import IsolatedTestCase

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "setup_oci_tfstate_backend.py"


def _load_setup_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("setup_oci_tfstate_backend", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["setup_oci_tfstate_backend"] = module
    spec.loader.exec_module(module)
    return module


class TestSetupOciTfstateBackend(IsolatedTestCase):
    """Verify dry-run, bucket provisioning, backend.hcl rendering, and safe local state cleanup."""

    def test_dry_run_validates_without_running_cli_or_writing_files(self) -> None:
        mod = _load_setup_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tf_dir = tmp / "tf"
            tf_dir.mkdir()
            tfvars = tf_dir / "terraform.tfvars"
            tfvars.write_text(
                'compartment_ocid = "ocid1.tenancy.oc1..test"\nregion = "ap-mumbai-1"\n',
                encoding="utf-8",
            )
            backend_file = tf_dir / "backend.hcl"

            stdout_buf = io.StringIO()
            with patch("sys.stdout", stdout_buf), patch("subprocess.run") as run_mock:
                rc = mod.main(
                    [
                        "--tfvars",
                        str(tfvars),
                        "--tf-dir",
                        str(tf_dir),
                        "--backend-file",
                        str(backend_file),
                        "--oci-bin",
                        "oci",
                        "--terraform-bin",
                        "terraform",
                        "--dry-run",
                    ]
                )

            self.assertEqual(rc, 0)
            run_mock.assert_not_called()
            self.assertFalse(backend_file.exists())
            self.assertIn("zerodha-agent-tfstate", stdout_buf.getvalue())

    def test_creates_bucket_writes_backend_hcl_migrates_and_cleans_local_state(self) -> None:
        mod = _load_setup_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tf_dir = tmp / "tf"
            tf_dir.mkdir()
            tfvars = tf_dir / "terraform.tfvars"
            tfvars.write_text(
                'compartment_ocid = "ocid1.tenancy.oc1..test"\nregion = "ap-mumbai-1"\n',
                encoding="utf-8",
            )
            local_state = tf_dir / "terraform.tfstate"
            local_backup = tf_dir / "terraform.tfstate.backup"
            local_state.write_text('{"version": 4}', encoding="utf-8")
            local_backup.write_text('{"version": 4}', encoding="utf-8")
            backend_file = tf_dir / "backend.hcl"

            def _fake_run(cmd, capture_output=True, text=True, check=False):
                if cmd[:4] == ["oci", "os", "ns", "get"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"data": "bm_test_ns"}), stderr=""
                    )
                if cmd[:4] == ["oci", "os", "bucket", "get"]:
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="ServiceError: BucketNotFound (404)"
                    )
                if cmd[:4] == ["oci", "os", "bucket", "create"]:
                    self.assertIn("NoPublicAccess", cmd)
                    self.assertIn("Enabled", cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
                if cmd[0] == "terraform" and "init" in cmd:
                    self.assertIn("-migrate-state", cmd)
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="Successfully configured", stderr=""
                    )
                if cmd[0] == "terraform" and cmd[-2:] == ["state", "pull"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"version": 4, "serial": 3}), stderr=""
                    )
                raise AssertionError(f"Unexpected command: {cmd}")

            with patch("subprocess.run", side_effect=_fake_run):
                rc = mod.main(
                    [
                        "--tfvars",
                        str(tfvars),
                        "--tf-dir",
                        str(tf_dir),
                        "--backend-file",
                        str(backend_file),
                        "--oci-bin",
                        "oci",
                        "--terraform-bin",
                        "terraform",
                        "--cleanup-local-state",
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertTrue(backend_file.is_file())
            hcl = backend_file.read_text(encoding="utf-8")
            self.assertIn('bucket              = "zerodha-agent-tfstate"', hcl)
            self.assertIn('namespace           = "bm_test_ns"', hcl)
            self.assertFalse(local_state.exists())
            self.assertFalse(local_backup.exists())

    def test_refuses_to_delete_local_state_when_remote_pull_empty(self) -> None:
        mod = _load_setup_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tf_dir = tmp / "tf"
            tf_dir.mkdir()
            tfvars = tf_dir / "terraform.tfvars"
            tfvars.write_text('compartment_ocid = "ocid1.tenancy.oc1..test"\n', encoding="utf-8")
            local_state = tf_dir / "terraform.tfstate"
            local_state.write_text('{"version": 4}', encoding="utf-8")
            backend_file = tf_dir / "backend.hcl"

            def _fake_run(cmd, capture_output=True, text=True, check=False):
                if cmd[:4] == ["oci", "os", "ns", "get"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"data": "bm_test_ns"}), stderr=""
                    )
                if cmd[:4] == ["oci", "os", "bucket", "get"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps({"data": {"versioning": "Enabled"}}), stderr=""
                    )
                if cmd[0] == "terraform" and "init" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
                if cmd[0] == "terraform" and cmd[-2:] == ["state", "pull"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
                raise AssertionError(f"Unexpected command: {cmd}")

            with patch("subprocess.run", side_effect=_fake_run):
                rc = mod.main(
                    [
                        "--tfvars",
                        str(tfvars),
                        "--tf-dir",
                        str(tf_dir),
                        "--backend-file",
                        str(backend_file),
                        "--oci-bin",
                        "oci",
                        "--terraform-bin",
                        "terraform",
                        "--cleanup-local-state",
                    ]
                )

            self.assertEqual(rc, 1)
            self.assertTrue(local_state.is_file())
