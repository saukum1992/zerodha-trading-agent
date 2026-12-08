"""
Unit tests for `terraform/oci/push_env_secret.py`.
"""

import base64
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

from tests._isolation import IsolatedTestCase

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "terraform" / "oci" / "push_env_secret.py"


def _load_push_env_secret() -> ModuleType:
    spec = importlib.util.spec_from_file_location("push_env_secret", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["push_env_secret"] = module
    spec.loader.exec_module(module)
    return module


class TestPushEnvSecret(IsolatedTestCase):
    """Verify tfvars OCID lookup, base64 encoding, dry-run, and VM restart."""

    def test_dry_run_reads_tfvars_and_redacts_secret_values(self) -> None:
        mod = _load_push_env_secret()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            env_path = tmp / ".env"
            env_path.write_text(
                "# comment\nKITE_API_KEY=secret_key_val\nREDIRECT_URL=https://zerodha-agent.tail3a57d0.ts.net\n",
                encoding="utf-8",
            )
            tfvars_path = tmp / "terraform.tfvars"
            tfvars_path.write_text(
                'vault_secret_ocid = "ocid1.vaultsecret.oc1.ap-mumbai-1.example123456"\n',
                encoding="utf-8",
            )

            stdout_buf = io.StringIO()
            with patch("sys.stdout", stdout_buf), patch("subprocess.run") as run_mock:
                exit_code = mod.main(
                    [
                        "--env-file",
                        str(env_path),
                        "--tfvars",
                        str(tfvars_path),
                        "--oci-bin",
                        "oci",
                        "--dry-run",
                    ]
                )

        self.assertEqual(exit_code, 0)
        run_mock.assert_not_called()
        out = stdout_buf.getvalue()
        self.assertIn("Dry-run validated", out)
        self.assertIn("KITE_API_KEY", out)
        self.assertIn("REDIRECT_URL", out)
        self.assertNotIn("secret_key_val", out)

    def test_push_updates_oci_vault_and_restarts_vm(self) -> None:
        mod = _load_push_env_secret()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            env_content = "KITE_API_KEY=abc\nREDIRECT_URL=https://zerodha-agent.tail3a57d0.ts.net\n"
            env_path = tmp / ".env"
            env_path.write_text(env_content, encoding="utf-8")
            expected_b64 = base64.b64encode(env_path.read_bytes()).decode("ascii")
            tfvars_path = tmp / "terraform.tfvars"
            secret_ocid = "ocid1.vaultsecret.oc1.ap-mumbai-1.amaaaaaatestsecret"
            tfvars_path.write_text(f'vault_secret_ocid = "{secret_ocid}"\n', encoding="utf-8")

            oci_resp = MagicMock(
                returncode=0,
                stdout=json.dumps(
                    {"data": {"current-version-number": 2, "lifecycle-state": "ACTIVE"}}
                ),
                stderr="",
            )
            ssh_resp = MagicMock(returncode=0, stdout="", stderr="")
            stdout_buf = io.StringIO()

            with (
                patch("sys.stdout", stdout_buf),
                patch("subprocess.run", side_effect=[oci_resp, ssh_resp]) as run_mock,
            ):
                exit_code = mod.main(
                    [
                        "--env-file",
                        str(env_path),
                        "--tfvars",
                        str(tfvars_path),
                        "--oci-bin",
                        "oci",
                        "--restart-vm",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertEqual(run_mock.call_count, 2)

        first_cmd = run_mock.call_args_list[0].args[0]
        self.assertEqual(
            first_cmd,
            [
                "oci",
                "vault",
                "secret",
                "update-base64",
                "--secret-id",
                secret_ocid,
                "--secret-content-content",
                expected_b64,
                "--secret-content-stage",
                "CURRENT",
                "--force",
            ],
        )

        second_cmd = run_mock.call_args_list[1].args[0]
        self.assertEqual(
            second_cmd,
            ["ssh", "ubuntu@zerodha-agent", "sudo systemctl restart zerodha-agent"],
        )

        out = stdout_buf.getvalue()
        self.assertIn("version=2 state=ACTIVE", out)
        self.assertIn("restarted zerodha-agent on ubuntu@zerodha-agent", out)
