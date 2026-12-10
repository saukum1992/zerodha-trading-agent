"""
Unit tests for `scripts/monitor_oci_capacity.py`.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from tests._isolation import IsolatedTestCase

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "monitor_oci_capacity.py"
_IST = ZoneInfo("Asia/Kolkata")


def _load_monitor_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("monitor_oci_capacity", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["monitor_oci_capacity"] = module
    spec.loader.exec_module(module)
    return module


def _install_fake_oci(monkey_status_by_ad: dict[str, str], ads: list[str] | None = None):
    """Build lightweight mock `oci` package modules so tests run without oci SDK."""
    fake_core_models = SimpleNamespace(
        CapacityReportInstanceShapeConfig=lambda **kw: SimpleNamespace(**kw),
        CreateCapacityReportShapeAvailabilityDetails=lambda **kw: SimpleNamespace(**kw),
        CreateComputeCapacityReportDetails=lambda **kw: SimpleNamespace(**kw),
    )

    class _FakeComputeClient:
        def __init__(self, config=None, signer=None):
            self.calls = []

        def create_compute_capacity_report(self, create_compute_capacity_report_details):
            self.calls.append(create_compute_capacity_report_details)
            ad = create_compute_capacity_report_details.availability_domain
            spec = monkey_status_by_ad[ad]
            if spec == "RAISE":
                raise RuntimeError("ServiceError: NotAuthorizedOrNotFound")
            entries = []
            for req in create_compute_capacity_report_details.shape_availabilities:
                sc = getattr(req, "instance_shape_config", None)
                req_shape = getattr(req, "instance_shape", "VM.Standard.A1.Flex")
                if isinstance(spec, dict):
                    if (
                        sc is not None
                        and (req_shape, float(sc.ocpus), float(sc.memory_in_gbs)) in spec
                    ):
                        status = spec[(req_shape, float(sc.ocpus), float(sc.memory_in_gbs))]
                    elif sc is not None and (float(sc.ocpus), float(sc.memory_in_gbs)) in spec:
                        status = spec[(float(sc.ocpus), float(sc.memory_in_gbs))]
                    else:
                        status = spec[req_shape]
                else:
                    status = spec
                entries.append(
                    SimpleNamespace(
                        instance_shape=req_shape,
                        availability_status=status,
                        available_count=None,
                        instance_shape_config=sc,
                    )
                )
            return SimpleNamespace(data=SimpleNamespace(shape_availabilities=entries))

    class _FakeIdentityClient:
        def __init__(self, config=None, signer=None):
            pass

        def list_availability_domains(self, compartment_id):
            ad_names = ads if ads is not None else list(monkey_status_by_ad.keys())
            return SimpleNamespace(data=[SimpleNamespace(name=name) for name in ad_names])

    fake_oci = ModuleType("oci")
    fake_oci.auth = SimpleNamespace(
        signers=SimpleNamespace(
            InstancePrincipalsSecurityTokenSigner=lambda: SimpleNamespace(region="ap-mumbai-1")
        )
    )
    fake_oci.core = SimpleNamespace(ComputeClient=_FakeComputeClient, models=fake_core_models)
    fake_oci.identity = SimpleNamespace(IdentityClient=_FakeIdentityClient)
    fake_oci.config = SimpleNamespace(
        from_file=lambda profile_name="DEFAULT": {
            "tenancy": "ocid1.tenancy.oc1..testtenancy",
            "region": "ap-mumbai-1",
        }
    )
    return {
        "oci": fake_oci,
        "oci.core": fake_oci.core,
        "oci.core.models": fake_core_models,
        "oci.identity": fake_oci.identity,
        "oci.auth": fake_oci.auth,
        "oci.config": fake_oci.config,
    }


class TestMonitorOciFlexCapacity(IsolatedTestCase):
    """Verify OCI Flex capacity transitions, anti-spam deduplication, and Telegram alerts."""

    def test_state_transitions_and_antispam(self) -> None:
        mod = _load_monitor_module()
        ad = "GnqI:AP-MUMBAI-1-AD-1"
        statuses = {ad: "OUT_OF_HOST_CAPACITY"}
        fake_modules = _install_fake_oci(statuses)

        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = Path(tmpdir) / "capacity_state.json"
            t0 = datetime(2026, 12, 9, 23, 0, 0, tzinfo=_IST)
            tg_resp = MagicMock(status_code=200)

            with (
                patch.dict(sys.modules, fake_modules),
                patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "123:token", "TELEGRAM_CHAT_ID": "99999"},
                    clear=False,
                ),
                patch.object(
                    mod,
                    "fetch_imds_metadata",
                    return_value={
                        "compartmentId": "ocid1.compartment.oc1..test",
                        "availabilityDomain": ad,
                        "region": "ap-mumbai-1",
                    },
                ),
                patch("requests.post", return_value=tg_resp) as post_mock,
            ):
                # 1. Initially OUT_OF_HOST_CAPACITY -> silent, state recorded
                with patch.object(mod, "_now_ist", return_value=t0):
                    s1 = mod.run_capacity_check(
                        auth_mode="instance_principal", state_file=state_file
                    )
                self.assertEqual(s1.notifications_sent, [])
                post_mock.assert_not_called()

                # 2. Transitions to AVAILABLE -> sends AVAILABLE_NEW
                statuses[ad] = "AVAILABLE"
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=5)):
                    s2 = mod.run_capacity_check(
                        auth_mode="instance_principal",
                        state_file=state_file,
                        renotify_minutes=60,
                    )
                self.assertEqual(
                    s2.notifications_sent, [{"ad": ad, "action": "AVAILABLE_NEW", "status": "SENT"}]
                )
                self.assertEqual(post_mock.call_count, 1)
                sent_url = post_mock.call_args.args[0]
                self.assertTrue(sent_url.endswith("/sendMessage"))
                sent_text = post_mock.call_args.kwargs["json"]["text"]
                self.assertIn("OCI FLEX CAPACITY AVAILABLE", sent_text)
                self.assertIn("2 OCPUs / 12 GB RAM", sent_text)

                # 3. Still AVAILABLE 15 minutes later (< 60 min) -> deduplicated (no spam)
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=20)):
                    s3 = mod.run_capacity_check(
                        auth_mode="instance_principal",
                        state_file=state_file,
                        renotify_minutes=60,
                    )
                self.assertEqual(s3.notifications_sent, [])
                self.assertEqual(post_mock.call_count, 1)

                # 4. Still AVAILABLE 65 minutes after initial notify -> sends AVAILABLE_REMINDER
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=70)):
                    s4 = mod.run_capacity_check(
                        auth_mode="instance_principal",
                        state_file=state_file,
                        renotify_minutes=60,
                    )
                self.assertEqual(
                    s4.notifications_sent,
                    [{"ad": ad, "action": "AVAILABLE_REMINDER", "status": "SENT"}],
                )
                self.assertEqual(post_mock.call_count, 2)

                # 5. Drops back to OUT_OF_HOST_CAPACITY -> sends BECAME_UNAVAILABLE once
                statuses[ad] = "OUT_OF_HOST_CAPACITY"
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=75)):
                    s5 = mod.run_capacity_check(
                        auth_mode="instance_principal",
                        state_file=state_file,
                        renotify_minutes=60,
                    )
                self.assertEqual(
                    s5.notifications_sent,
                    [{"ad": ad, "action": "BECAME_UNAVAILABLE", "status": "SENT"}],
                )
                self.assertEqual(post_mock.call_count, 3)

                # 6. Stays OUT_OF_HOST_CAPACITY -> silent again
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=80)):
                    s6 = mod.run_capacity_check(
                        auth_mode="instance_principal",
                        state_file=state_file,
                        renotify_minutes=60,
                    )
                self.assertEqual(s6.notifications_sent, [])
                self.assertEqual(post_mock.call_count, 3)

            persisted = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertIn("entries", persisted)

    def test_dry_run_does_not_send_or_persist(self) -> None:
        mod = _load_monitor_module()
        ad = "GnqI:AP-MUMBAI-1-AD-1"
        fake_modules = _install_fake_oci({ad: "AVAILABLE"})

        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = Path(tmpdir) / "capacity_state.json"
            with (
                patch.dict(sys.modules, fake_modules),
                patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "123:token", "TELEGRAM_CHAT_ID": "99999"},
                    clear=False,
                ),
                patch("requests.post") as post_mock,
            ):
                stdout_buf = io.StringIO()
                with patch("sys.stdout", stdout_buf):
                    rc = mod.main(
                        [
                            "--auth",
                            "config",
                            "--state-file",
                            str(state_file),
                            "--dry-run",
                        ]
                    )

            self.assertEqual(rc, 0)
            post_mock.assert_not_called()
            self.assertFalse(state_file.exists())
            self.assertIn("AVAILABLE", stdout_buf.getvalue())

    def test_test_alert_sends_only_sendmessage(self) -> None:
        mod = _load_monitor_module()
        tg_resp = MagicMock(status_code=200)
        with (
            patch.dict(
                "os.environ",
                {"TELEGRAM_BOT_TOKEN": "123:token", "TELEGRAM_CHAT_ID": "99999"},
                clear=False,
            ),
            patch("requests.post", return_value=tg_resp) as post_mock,
            patch("requests.get") as get_mock,
        ):
            rc = mod.main(
                [
                    "--test-alert",
                    "--shape",
                    "VM.Standard.A1.Flex",
                    "--ocpus",
                    "2",
                    "--memory-gb",
                    "12",
                ]
            )

        self.assertEqual(rc, 0)
        get_mock.assert_not_called()
        post_mock.assert_called_once()
        self.assertIn("TEST", post_mock.call_args.kwargs["json"]["text"])

    def test_error_does_not_clear_available_or_notify_closed(self) -> None:
        mod = _load_monitor_module()
        ad = "GnqI:AP-MUMBAI-1-AD-1"
        statuses = {ad: "RAISE"}
        fake_modules = _install_fake_oci(statuses)

        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = Path(tmpdir) / "capacity_state.json"
            now = datetime(2026, 12, 9, 23, 30, 0, tzinfo=_IST)
            # Pre-populate state as previously AVAILABLE
            key = f"ap-mumbai-1|{ad}|VM.Standard.A1.Flex|2|12"
            state_file.write_text(
                json.dumps(
                    {
                        "entries": {
                            key: {
                                "last_status": "AVAILABLE",
                                "last_notified_status": "AVAILABLE",
                                "last_notified_at": now.isoformat(),
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            with (
                patch.dict(sys.modules, fake_modules),
                patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "123:token", "TELEGRAM_CHAT_ID": "99999"},
                    clear=False,
                ),
                patch("requests.post") as post_mock,
            ):
                rc = mod.main(["--auth", "config", "--state-file", str(state_file)])

            self.assertEqual(rc, 1)
            post_mock.assert_not_called()

    def test_multi_size_batched_check_alerts_once_when_smaller_vm_available(self) -> None:
        mod = _load_monitor_module()
        ad = "GnqI:AP-MUMBAI-1-AD-1"
        statuses = {
            ad: {
                (2.0, 12.0): "OUT_OF_HOST_CAPACITY",
                (2.0, 8.0): "OUT_OF_HOST_CAPACITY",
                (1.0, 6.0): "OUT_OF_HOST_CAPACITY",
                (1.0, 4.0): "OUT_OF_HOST_CAPACITY",
                "VM.Standard.E2.1.Micro": "OUT_OF_HOST_CAPACITY",
            }
        }
        fake_modules = _install_fake_oci(statuses)

        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = Path(tmpdir) / "capacity_state.json"
            t0 = datetime(2026, 12, 10, 22, 50, 0, tzinfo=_IST)
            tg_resp = MagicMock(status_code=200)

            with (
                patch.dict(sys.modules, fake_modules),
                patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "123:token", "TELEGRAM_CHAT_ID": "99999"},
                    clear=False,
                ),
                patch.object(
                    mod,
                    "fetch_imds_metadata",
                    return_value={
                        "compartmentId": "ocid1.compartment.oc1..test",
                        "availabilityDomain": ad,
                        "region": "ap-mumbai-1",
                    },
                ),
                patch("requests.post", return_value=tg_resp) as post_mock,
            ):
                # 1. All 4 Flex sizes + E2.1.Micro unavailable -> 0 alerts
                with patch.object(mod, "_now_ist", return_value=t0):
                    s1 = mod.run_capacity_check(
                        auth_mode="instance_principal", state_file=state_file
                    )
                self.assertEqual(len(s1.results), 5)
                self.assertEqual(s1.notifications_sent, [])

                # 2. Smaller sizes (1c/6GB and 1c/4GB) become AVAILABLE -> ONE grouped alert
                statuses[ad][(1.0, 6.0)] = "AVAILABLE"
                statuses[ad][(1.0, 4.0)] = "AVAILABLE"
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=5)):
                    s2 = mod.run_capacity_check(
                        auth_mode="instance_principal", state_file=state_file
                    )
                self.assertEqual(
                    s2.notifications_sent, [{"ad": ad, "action": "AVAILABLE_NEW", "status": "SENT"}]
                )
                self.assertEqual(post_mock.call_count, 1)
                msg = post_mock.call_args.kwargs["json"]["text"]
                self.assertIn("Best Available", msg)
                self.assertIn("1 OCPUs / 6 GB RAM", msg)
                self.assertIn("2c / 12 GB", msg)
                self.assertIn("1c / 6 GB", msg)
                self.assertIn("E2.1.Micro", msg)

                # 3. 15 mins later with no change -> deduplicated (still 1 call)
                with patch.object(mod, "_now_ist", return_value=t0 + timedelta(minutes=20)):
                    s3 = mod.run_capacity_check(
                        auth_mode="instance_principal", state_file=state_file
                    )
                self.assertEqual(s3.notifications_sent, [])
                self.assertEqual(post_mock.call_count, 1)

    def test_micro_only_available_triggers_micro_alert(self) -> None:
        mod = _load_monitor_module()
        ad = "GnqI:AP-MUMBAI-1-AD-1"
        statuses = {
            ad: {
                (2.0, 12.0): "OUT_OF_HOST_CAPACITY",
                (2.0, 8.0): "OUT_OF_HOST_CAPACITY",
                (1.0, 6.0): "OUT_OF_HOST_CAPACITY",
                (1.0, 4.0): "OUT_OF_HOST_CAPACITY",
                "VM.Standard.E2.1.Micro": "AVAILABLE",
            }
        }
        fake_modules = _install_fake_oci(statuses)

        with tempfile.TemporaryDirectory() as tmpdir:
            state_file = Path(tmpdir) / "capacity_state.json"
            t0 = datetime(2026, 12, 10, 23, 5, 0, tzinfo=_IST)
            tg_resp = MagicMock(status_code=200)

            with (
                patch.dict(sys.modules, fake_modules),
                patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "123:token", "TELEGRAM_CHAT_ID": "99999"},
                    clear=False,
                ),
                patch.object(
                    mod,
                    "fetch_imds_metadata",
                    return_value={
                        "compartmentId": "ocid1.compartment.oc1..test",
                        "availabilityDomain": ad,
                        "region": "ap-mumbai-1",
                    },
                ),
                patch("requests.post", return_value=tg_resp) as post_mock,
                patch.object(mod, "_now_ist", return_value=t0),
            ):
                summary = mod.run_capacity_check(
                    auth_mode="instance_principal", state_file=state_file
                )

            self.assertEqual(
                summary.notifications_sent,
                [{"ad": ad, "action": "AVAILABLE_NEW", "status": "SENT"}],
            )
            post_mock.assert_called_once()
            msg = post_mock.call_args.kwargs["json"]["text"]
            self.assertIn("OCI MICRO CAPACITY AVAILABLE", msg)
            self.assertIn("VM.Standard.E2.1.Micro", msg)
            self.assertIn("E2.1.Micro 1c / 1 GB", msg)

    def test_html_fallback_to_plain_text(self) -> None:
        mod = _load_monitor_module()
        bad_html_resp = MagicMock(status_code=400)
        bad_html_resp.json.return_value = {"description": "Bad Request: can't parse entities"}
        ok_resp = MagicMock(status_code=200)

        with patch("requests.post", side_effect=[bad_html_resp, ok_resp]) as post_mock:
            ok = mod.send_telegram_message(
                "<b>Test</b>",
                bot_token="123:token",
                chat_id="99999",
            )

        self.assertTrue(ok)
        self.assertEqual(post_mock.call_count, 2)
        self.assertEqual(post_mock.call_args_list[1].kwargs["json"]["text"], "Test")
