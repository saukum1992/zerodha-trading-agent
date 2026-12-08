"""
Unit tests for `scripts/push_tailscale_secret.py`.
"""

import base64
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

from tests._isolation import IsolatedTestCase

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "push_tailscale_secret.py"


def _load_push_tailscale_secret() -> ModuleType:
    spec = importlib.util.spec_from_file_location("push_tailscale_secret", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["push_tailscale_secret"] = module
    spec.loader.exec_module(module)
    return module


class TestPushTailscaleSecret(IsolatedTestCase):
    """Verify key validation, redaction, base64 upload, and optional VM rejoin."""

    def test_dry_run_from_key_file_redacts_secret_value(self) -> None:
        mod = _load_push_tailscale_secret()
        secret_key = "tskey-auth-kTestSecretKey-1234567890"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            key_path = tmp / "ts.key"
            key_path.write_text(f"{secret_key}\n", encoding="utf-8")
            tfvars_path = tmp / "terraform.tfvars"
            tfvars_path.write_text(
                'tailscale_auth_key_secret_ocid = "ocid1.vaultsecret.oc1.ap-mumbai-1.ts123456"\n',
                encoding="utf-8",
            )

            stdout_buf = io.StringIO()
            with patch("sys.stdout", stdout_buf), patch("subprocess.run") as run_mock:
                exit_code = mod.main(
                    [
                        "--key-file",
                        str(key_path),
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
        self.assertIn(f"key_length={len(secret_key)}", out)
        self.assertNotIn(secret_key, out)

    def test_push_stdin_strips_newline_updates_vault_and_rejoins_vm(self) -> None:
        mod = _load_push_tailscale_secret()
        secret_key = "tskey-auth-kRotateKey-abcdef987654"
        secret_ocid = "ocid1.vaultsecret.oc1.ap-mumbai-1.amaaaaaatestskey"

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tfvars_path = tmp / "terraform.tfvars"
            tfvars_path.write_text(
                f'tailscale_auth_key_secret_ocid = "{secret_ocid}"\n',
                encoding="utf-8",
            )

            oci_resp = MagicMock(
                returncode=0,
                stdout=json.dumps(
                    {"data": {"current-version-number": 3, "lifecycle-state": "ACTIVE"}}
                ),
                stderr="",
            )
            ssh_resp = MagicMock(returncode=0, stdout="", stderr="")
            stdout_buf = io.StringIO()

            with (
                patch("sys.stdin", io.StringIO(f"  {secret_key}\n")),
                patch("sys.stdout", stdout_buf),
                patch("subprocess.run", side_effect=[oci_resp, ssh_resp]) as run_mock,
            ):
                exit_code = mod.main(
                    [
                        "--stdin",
                        "--tfvars",
                        str(tfvars_path),
                        "--oci-bin",
                        "oci",
                        "--rejoin-vm",
                    ]
                )

        self.assertEqual(exit_code, 0)
        self.assertEqual(run_mock.call_count, 2)

        first_cmd = run_mock.call_args_list[0].args[0]
        expected_b64 = base64.b64encode(secret_key.encode("utf-8")).decode("ascii")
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
            ["ssh", "ubuntu@zerodha-agent", "sudo /usr/local/bin/join-tailscale.sh"],
        )

        out = stdout_buf.getvalue()
        self.assertIn("version=3 state=ACTIVE", out)
        self.assertIn("re-ran join-tailscale.sh on ubuntu@zerodha-agent", out)
        self.assertNotIn(secret_key, out)

    def test_rejects_non_tskey_prefix_by_default(self) -> None:
        mod = _load_push_tailscale_secret()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tfvars_path = tmp / "terraform.tfvars"
            tfvars_path.write_text(
                'tailscale_auth_key_secret_ocid = "ocid1.vaultsecret.oc1.ap-mumbai-1.ts123456"\n',
                encoding="utf-8",
            )
            stderr_buf = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO("not-a-tskey")),
                patch("sys.stderr", stderr_buf),
            ):
                exit_code = mod.main(
                    [
                        "--stdin",
                        "--tfvars",
                        str(tfvars_path),
                        "--oci-bin",
                        "oci",
                        "--dry-run",
                    ]
                )

        self.assertEqual(exit_code, 1)
        self.assertIn("tskey-auth-", stderr_buf.getvalue())

    def test_rejects_empty_stdin_file_env_and_interactive_prompt(self) -> None:
        mod = _load_push_tailscale_secret()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            tfvars_path = tmp / "terraform.tfvars"
            tfvars_path.write_text(
                'tailscale_auth_key_secret_ocid = "ocid1.vaultsecret.oc1.ap-mumbai-1.ts123456"\n',
                encoding="utf-8",
            )
            empty_file = tmp / "empty.key"
            empty_file.write_text("   \n\t", encoding="utf-8")

            # 1. Empty / whitespace stdin
            for bad_stdin in ("", "   \n"):
                stderr_buf = io.StringIO()
                with (
                    patch("sys.stdin", io.StringIO(bad_stdin)),
                    patch("sys.stderr", stderr_buf),
                    patch("subprocess.run") as run_mock,
                ):
                    code = mod.main(
                        [
                            "--stdin",
                            "--allow-any-key",
                            "--tfvars",
                            str(tfvars_path),
                            "--oci-bin",
                            "oci",
                        ]
                    )
                self.assertEqual(code, 1)
                self.assertIn("cannot be empty", stderr_buf.getvalue())
                run_mock.assert_not_called()

            # 2. Empty / whitespace key file
            stderr_buf = io.StringIO()
            with patch("sys.stderr", stderr_buf), patch("subprocess.run") as run_mock:
                code = mod.main(
                    [
                        "--key-file",
                        str(empty_file),
                        "--allow-any-key",
                        "--tfvars",
                        str(tfvars_path),
                        "--oci-bin",
                        "oci",
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("cannot be empty", stderr_buf.getvalue())
            run_mock.assert_not_called()

            # 3. Empty TAILSCALE_AUTH_KEY environment variable
            stderr_buf = io.StringIO()
            fake_stdin = MagicMock()
            fake_stdin.isatty.return_value = False
            with (
                patch.dict(os.environ, {"TAILSCALE_AUTH_KEY": "   "}, clear=False),
                patch("sys.stdin", fake_stdin),
                patch("sys.stderr", stderr_buf),
                patch("subprocess.run") as run_mock,
            ):
                code = mod.main(
                    [
                        "--allow-any-key",
                        "--tfvars",
                        str(tfvars_path),
                        "--oci-bin",
                        "oci",
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("cannot be empty", stderr_buf.getvalue())
            run_mock.assert_not_called()

            # 4. Empty interactive prompt (Enter without typing or EOF)
            tty_stdin = MagicMock()
            tty_stdin.isatty.return_value = True
            for prompt_side_effect in ([""], EOFError()):
                stderr_buf = io.StringIO()
                with (
                    patch.dict(os.environ, {}, clear=False),
                    patch("sys.stdin", tty_stdin),
                    patch("getpass.getpass", side_effect=prompt_side_effect),
                    patch("sys.stderr", stderr_buf),
                    patch("subprocess.run") as run_mock,
                ):
                    os.environ.pop("TAILSCALE_AUTH_KEY", None)
                    code = mod.main(
                        [
                            "--tfvars",
                            str(tfvars_path),
                            "--oci-bin",
                            "oci",
                        ]
                    )
                self.assertEqual(code, 1)
                self.assertIn("empty", stderr_buf.getvalue())
                run_mock.assert_not_called()

            # 5. Bare prefix without token body & embedded whitespace
            for bad_key in ("tskey-auth-", "tskey-auth-part1 part2"):
                stderr_buf = io.StringIO()
                with (
                    patch("sys.stdin", io.StringIO(bad_key)),
                    patch("sys.stderr", stderr_buf),
                    patch("subprocess.run") as run_mock,
                ):
                    code = mod.main(
                        [
                            "--stdin",
                            "--tfvars",
                            str(tfvars_path),
                            "--oci-bin",
                            "oci",
                        ]
                    )
                self.assertEqual(code, 1)
                run_mock.assert_not_called()

    def test_upload_vault_secret_bytes_rejects_empty_payload(self) -> None:
        mod = _load_push_tailscale_secret()
        with patch("subprocess.run") as run_mock:
            with self.assertRaises(ValueError):
                mod.upload_vault_secret_bytes(
                    b"   \n",
                    "ocid1.vaultsecret.oc1.ap-mumbai-1.ts123456",
                    "oci",
                )
        run_mock.assert_not_called()
