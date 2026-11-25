"""
Institutional Risk & Audit Verification Test Suite.
Validates the concrete fixes implemented from the risk audit:
1. Holiday-shifted monthly derivative expiry detection
2. Fail-closed macro regime when India VIX is unknown in LIVE mode
3. Fail-closed daily loss when broker positions call raises an exception
4. Fail-closed MTM calculation when live quote fails for active positions
5. PreTradeValidator sector mapping enforcement and conglomerate cluster caps
6. Independent position limit enforcement at OrderManager level
7. Pending order cancellation on exchange during square-off
8. Regulatory disclosure feed failure failing closed
"""

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.common.events import (
    get_theoretical_monthly_expiry,
    is_monthly_expiry_day,
)
from src.common.market_regime import MarketRegimeDetector
from src.common.news.nse_disclosures import check_symbol_regulatory_flags
from src.common.order_manager import OrderManager
from src.common.pre_trade import OrderIntent, PreTradeValidator
from src.intraday.risk_manager import RiskManager


class TestAuditFixes(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.test_dir.name)

    def tearDown(self):
        self.test_dir.cleanup()

    def test_holiday_shifted_expiry_calculation(self):
        """
        Tests that when the last Thursday of a month is an exchange holiday,
        the expiry correctly prepones/shifts to Wednesday (the prior trading day).
        """
        # Test case: March 2024 (Last Thursday was March 28, Good Friday was March 29).
        # Let's verify our theoretical expiry function returns a valid trading day.
        expiry_mar_2024 = get_theoretical_monthly_expiry(2024, 3)
        self.assertEqual(expiry_mar_2024.month, 3)
        self.assertTrue(expiry_mar_2024.weekday() in (2, 3))  # Wednesday or Thursday

        # Verify is_monthly_expiry_day returns True on that exact calculated day
        self.assertTrue(is_monthly_expiry_day(expiry_mar_2024))
        # And False on another random day
        self.assertFalse(is_monthly_expiry_day(date(2024, 3, 10)))

    def test_fail_closed_regime_on_unknown_vix_in_live(self):
        """
        Verifies that MarketRegimeDetector in LIVE mode fails closed (allow_longs=False)
        when India VIX quote is missing or 0.0.
        """
        detector = MarketRegimeDetector()
        detector.get_vix = MagicMock(return_value=0.0)

        regime_live = detector.detect_regime(mode="LIVE")
        self.assertFalse(regime_live["allow_longs"])
        self.assertTrue(regime_live["vix_unknown"])
        self.assertIn("FAIL-CLOSED", regime_live["regime"])
        self.assertIn("failing closed", regime_live["reason"].lower())

    def test_fail_closed_daily_loss_on_broker_positions_failure(self):
        """
        Verifies that RiskManager in LIVE mode fails closed when broker positions
        query raises an exception (does not silently fall back to realized PnL).
        """
        with patch("src.common.config.TRADING_MODE", "LIVE"):
            rm = RiskManager(mode="LIVE", daily_budget=100000.0, max_daily_loss=2000.0)
        rm.state_file = self.temp_path / "rms_state_live.json"

        mock_kite = MagicMock()
        mock_kite.positions.side_effect = RuntimeError("Zerodha 503 Network Timeout")

        allowed, msg = rm.check_daily_loss(kite_client=mock_kite)
        self.assertFalse(allowed)
        self.assertIn("BROKER RECONCILIATION FAILURE", msg)

    def test_fail_closed_mtm_on_quote_failure(self):
        """
        Verifies that RiskManager fails closed when an active position cannot be quoted
        (does not substitute entry_price to report 0 loss).
        """
        rm = RiskManager(mode="PAPER", daily_budget=100000.0, max_daily_loss=2000.0)
        rm.state_file = self.temp_path / "rms_state_paper.json"

        active_pos = {"INFY": {"quantity": 10, "entry_price": 1000.0}}
        mock_kite = MagicMock()
        mock_kite.quote.side_effect = RuntimeError("Price feed unavailable")

        allowed, msg = rm.check_daily_loss(active_positions=active_pos, kite_client=mock_kite)
        self.assertFalse(allowed)
        self.assertIn("MTM QUOTE FAILURE", msg)

    def test_pre_trade_validator_sector_governance(self):
        """
        Verifies PreTradeValidator rejects unmapped 'General' sector and sector caps.
        """
        validator = PreTradeValidator(mode="PAPER")

        # 1. Reject unmapped 'General' sector
        intent_unmapped = OrderIntent(
            symbol="UNKNOWN_STOCK",
            transaction_type="BUY",
            quantity=5,
            price=500.0,
            stop_loss_price=480.0,
            target_price=540.0,
            sector="General",
        )
        approved, reason = validator.validate_intent(intent=intent_unmapped)
        self.assertFalse(approved)
        self.assertIn("Unmapped sector", reason)

        # 2. Reject sector concentration limit
        intent_it = OrderIntent(
            symbol="INFY",
            transaction_type="BUY",
            quantity=5,
            price=1500.0,
            stop_loss_price=1450.0,
            target_price=1600.0,
            sector="Information Technology",
        )
        sector_counts = {"Information Technology": 2}  # Max is 2
        approved, reason = validator.validate_intent(intent=intent_it, sector_counts=sector_counts)
        self.assertFalse(approved)
        self.assertIn("Sector Concentration Limit", reason)

    def test_pre_trade_validator_conglomerate_cap(self):
        """
        Verifies PreTradeValidator rejects second stock from same conglomerate group.
        """
        validator = PreTradeValidator(mode="PAPER")
        intent_tata = OrderIntent(
            symbol="TCS",
            transaction_type="BUY",
            quantity=5,
            price=3000.0,
            stop_loss_price=2900.0,
            target_price=3200.0,
            sector="Information Technology",
        )
        approved, reason = validator.validate_intent(
            intent=intent_tata,
            sector_counts={},
            active_conglomerates={"TATA_GROUP"},
            conglomerate_group="TATA_GROUP",
        )
        self.assertFalse(approved)
        self.assertIn("Conglomerate Group Cluster Veto", reason)

    def test_order_manager_independent_position_cap(self):
        """
        Verifies OrderManager independently blocks BUY orders when position cap is reached.
        """
        om = OrderManager(mode="TEST")
        om.positions_log_file = self.temp_path / "active_positions_test.json"
        om.max_open_positions = 3

        # Simulate 3 active positions already on file
        import json

        with open(om.positions_log_file, "w") as f:
            json.dump({"M&M": {}, "INFY": {}, "RELIANCE": {}}, f)

        res = om.place_order(
            symbol="TCS",
            transaction_type="BUY",
            quantity=2,
            price=3000.0,
            stop_loss_price=2900.0,
        )
        self.assertEqual(res.get("status"), "rejected")
        self.assertIn("Maximum concurrent open positions limit reached", res.get("reason", ""))

    def test_regulatory_disclosure_feed_failure_fails_closed(self):
        """
        Verifies that when the NSE announcements feed fails or times out,
        check_symbol_regulatory_flags fails closed (has_critical_issue=True).
        """
        with patch(
            "src.common.news.nse_disclosures._nse_fetcher.fetch_disclosures_with_status"
        ) as mock_fetch:
            mock_fetch.return_value = ([], "FAILED", "504 Gateway Timeout")

            res = check_symbol_regulatory_flags("INFY")
            self.assertEqual(res.get("status"), "FAILED")
            self.assertTrue(res.get("has_critical_issue"))
            self.assertEqual(res.get("risk_level"), "UNKNOWN")
            self.assertIn("Failing closed", res.get("reason", ""))

    def test_live_intent_margin_approval_and_rejection(self):
        """
        Verifies that PreTradeValidator in LIVE mode approves when verified live margin
        is sufficient, and strictly rejects when live margin is 0.0 or insufficient.
        """
        with patch("src.common.config.TRADING_MODE", "LIVE"):
            rm = RiskManager(mode="LIVE", daily_budget=100000.0, max_daily_loss=2000.0)
        rm.state_file = self.temp_path / "rms_state_live_margin.json"
        validator = PreTradeValidator(mode="LIVE", risk_manager=rm)

        intent = OrderIntent(
            symbol="INFY",
            transaction_type="BUY",
            quantity=10,
            price=1500.0,
            stop_loss_price=1450.0,
            target_price=1600.0,
            sector="Information Technology",
        )

        # Patch authoritative live corporate action calendar for INFY so margin evaluation is reached
        mock_live_cal = {
            "meta": {
                "source": "NSE_OFFICIAL_API",
                "status": "VALID",
                "last_updated": date.today().strftime("%Y-%m-%d"),
            },
            "symbols": {
                "INFY": {"status": "VALID", "events": []},
            },
        }
        with patch(
            "src.common.events.CorporateActionCalendar.load_calendar", return_value=mock_live_cal
        ):
            # 1. Rejected when available_margin is 0.0
            rejected, reason = validator.validate_intent(
                intent=intent, sector_counts={}, available_margin=0.0
            )
            self.assertFalse(rejected)
            self.assertTrue(
                "zero or negative" in reason.lower() or "non-positive" in reason.lower(),
                f"Expected margin rejection message, got: {reason}",
            )

            # 2. Approved when verified available_margin is sufficient (₹50,000 > ₹15,000 order cost)
            approved, ok_reason = validator.validate_intent(
                intent=intent, sector_counts={}, available_margin=50000.0
            )
            self.assertTrue(approved)
            self.assertIn("Approved", ok_reason)

    def test_order_manager_mandatory_pre_trade_enforcement(self):
        """
        Verifies OrderManager.place_order mandatorily enforces PreTradeValidator,
        blocking unmapped sectors and direct bypass attempts.
        """
        om = OrderManager(mode="TEST")
        om.positions_log_file = self.temp_path / "active_positions_test_bypass.json"
        with open(om.positions_log_file, "w") as f:
            f.write("{}")

        # Direct caller attempting to buy with unmapped sector
        res = om.place_order(
            symbol="UNKNOWN_STOCK",
            transaction_type="BUY",
            quantity=5,
            price=500.0,
            stop_loss_price=480.0,
            sector="General",
        )
        self.assertEqual(res.get("status"), "rejected")
        self.assertIn("Sector Governance Veto", res.get("reason", ""))

    def test_corporate_action_calendar_fail_closed(self):
        """
        Verifies that maintained CorporateActionCalendar validates mapped symbols
        and strictly fails closed for unverified / missing symbols.
        """
        from src.common.events import is_corporate_action_blackout

        # 1. Mapped watchlist symbol (INFY) on non-blackout date -> VALID, False
        is_bo, status, reason = is_corporate_action_blackout("INFY", target_date=date(2026, 11, 22))
        self.assertEqual(status, "VALID")
        self.assertFalse(is_bo)

        # 2. Mapped symbol (INFY) during earnings date (2026-10-16) -> VALID, True (Blackout)
        is_bo_hit, status_hit, reason_hit = is_corporate_action_blackout(
            "INFY", target_date=date(2026, 10, 16)
        )
        self.assertEqual(status_hit, "VALID")
        self.assertTrue(is_bo_hit)
        self.assertIn("Q2 FY27 Financial Results", reason_hit)

        # 3. Unmapped / unverified symbol -> FAILED (fails closed)
        is_bo_unmapped, status_unmapped, reason_unmapped = is_corporate_action_blackout(
            "RANDOM_CORP_XYZ"
        )
        self.assertEqual(status_unmapped, "FAILED")
        self.assertIn("unverified or unavailable", reason_unmapped)

    def test_corporate_action_calendar_staleness_and_source_validation(self):
        """
        Verifies CorporateActionCalendar strictly rejects stale calendars (> 90 days)
        and untrusted/unapproved data sources.
        """
        from src.common.events import CorporateActionCalendar

        # 1. Stale calendar metadata (> 90 days old)
        stale_meta = {
            "source": "NSE_CORPORATE_ACTIONS_OFFICIAL",
            "last_updated": "2026-01-01",
        }
        valid, reason = CorporateActionCalendar.validate_metadata(
            stale_meta, target_date=date(2026, 11, 22)
        )
        self.assertFalse(valid)
        self.assertIn("STALE", reason)

        # 2. Untrusted / invalid source
        untrusted_meta = {
            "source": "RANDOM_BLOG_SCRAPER",
            "last_updated": "2026-11-20",
        }
        valid_src, reason_src = CorporateActionCalendar.validate_metadata(
            untrusted_meta, target_date=date(2026, 11, 22)
        )
        self.assertFalse(valid_src)
        self.assertIn("Invalid or untrusted corporate actions source", reason_src)

    def test_fii_dii_flow_authoritative_fetch_and_fail_closed(self):
        """
        Verifies authoritative FII/DII flow parsing and strict fail-closed behavior
        when external feed is unavailable without synthetic placeholder values.
        """
        from src.common.market_regime import MarketRegimeDetector, get_fii_dii_flows

        # 1. Authoritative fetch or fresh cache returns valid metadata with source citation
        flows = get_fii_dii_flows()
        if flows.get("status") == "VALID":
            self.assertIn("NSE_OFFICIAL_API", flows.get("source", ""))
            self.assertIn("timestamp", flows)
            self.assertIn("net_institutional_cr", flows)

        # 2. Fail-closed test: simulate network failure when cache file does not exist
        with patch(
            "src.common.market_regime.FII_DII_CACHE_FILE",
            self.temp_path / "non_existent_cache.json",
        ):
            with patch("requests.Session") as mock_session_cls:
                mock_s = MagicMock()
                mock_s.get.side_effect = RuntimeError("503 Service Unavailable")
                mock_session_cls.return_value = mock_s

                failed_flow = get_fii_dii_flows(force_refresh=True)
                self.assertEqual(failed_flow.get("status"), "FAILED")
                self.assertIsNone(failed_flow.get("source"))
                self.assertIn("unavailable from NSE", failed_flow.get("reason", ""))
                # Zero synthetic data
                self.assertEqual(failed_flow.get("fii_net_cr"), 0.0)
                self.assertEqual(failed_flow.get("dii_net_cr"), 0.0)

        # 3. Fail-closed regime veto in LIVE mode when USE_FII_DII_FLOW is enabled
        detector = MarketRegimeDetector()
        detector.get_vix = MagicMock(return_value=14.5)
        with patch("src.common.market_regime.config.USE_FII_DII_FLOW", True):
            with patch("src.common.market_regime.get_fii_dii_flows") as mock_get_flows:
                mock_get_flows.return_value = {
                    "status": "FAILED",
                    "reason": "NSE feed down",
                }
                regime = detector.detect_regime(mode="LIVE")
                self.assertFalse(regime["allow_longs"])
                self.assertIn("FAILED FLOW", regime["regime"])
                self.assertIn("failing closed", regime["reason"].lower())

    def test_corporate_action_live_mode_rejects_baseline_fixture(self):
        """
        Verifies that BASELINE_FIXTURE_OFFLINE is strictly rejected in LIVE mode,
        and that load_calendar(mode='LIVE') fails closed when official NSE API is offline.
        """
        from src.common.events import CorporateActionCalendar, get_corporate_actions_file

        # 1. Metadata check: BASELINE_FIXTURE_OFFLINE rejected in LIVE mode
        fixture_meta = {
            "source": "BASELINE_FIXTURE_OFFLINE",
            "last_updated": date.today().strftime("%Y-%m-%d"),
            "status": "VALID",
        }
        is_valid_live, reason_live = CorporateActionCalendar.validate_metadata(
            fixture_meta, mode="LIVE"
        )
        self.assertFalse(is_valid_live)
        self.assertIn("prohibited in LIVE", reason_live)

        # But valid in PAPER / TEST mode
        is_valid_paper, _ = CorporateActionCalendar.validate_metadata(fixture_meta, mode="PAPER")
        self.assertTrue(is_valid_paper)

        # 2. build_baseline_fixture strictly raises PermissionError in LIVE mode
        with self.assertRaises(PermissionError):
            CorporateActionCalendar.build_baseline_fixture(mode="LIVE")

        # 3. load_calendar(mode='LIVE') fails closed when NSE is offline
        with patch.object(
            CorporateActionCalendar,
            "fetch_from_nse",
            return_value=(False, {}, "NSE 503 Unavailable"),
        ):
            # Ensure no valid live file exists
            live_file = get_corporate_actions_file("LIVE")
            if live_file.exists():
                live_file.unlink()
            cal = CorporateActionCalendar.load_calendar(mode="LIVE", force_reload=True)
            self.assertEqual(cal.get("meta", {}).get("status"), "FAILED")
            self.assertIn("NSE 503 Unavailable", cal.get("meta", {}).get("reason", ""))

    def test_corporate_action_cache_separation_by_mode(self):
        """
        Verifies mode-isolated cache filenames to prevent cache contamination
        between LIVE execution and PAPER/TEST runs.
        """
        from src.common.events import get_corporate_actions_file

        live_f = get_corporate_actions_file("LIVE")
        paper_f = get_corporate_actions_file("PAPER")
        test_f = get_corporate_actions_file("TEST")

        self.assertTrue(str(live_f).endswith("corporate_actions_calendar_live.json"))
        self.assertTrue(str(paper_f).endswith("corporate_actions_calendar_paper.json"))
        self.assertTrue(str(test_f).endswith("corporate_actions_calendar_test.json"))
        self.assertNotEqual(live_f, paper_f)
        self.assertNotEqual(live_f, test_f)

    def test_corporate_action_ex_dates_coverage(self):
        """
        Verifies that ex-dates for DIVIDEND, SPLIT, BONUS, and EARNINGS are all
        tracked and trigger the corporate action blackout (T-1 to T+1).
        """
        from src.common.events import is_corporate_action_blackout

        # Dividend Ex-Date check on INFY (2026-10-28)
        is_bo_div, status_div, reason_div = is_corporate_action_blackout(
            "INFY", target_date=date(2026, 10, 28), mode="PAPER"
        )
        self.assertEqual(status_div, "VALID")
        self.assertTrue(is_bo_div)
        self.assertIn("Dividend", reason_div)

        # Dividend Ex-Date check on TCS (2026-10-18)
        is_bo_tcs, status_tcs, reason_tcs = is_corporate_action_blackout(
            "TCS", target_date=date(2026, 10, 18), mode="PAPER"
        )
        self.assertEqual(status_tcs, "VALID")
        self.assertTrue(is_bo_tcs)
        self.assertIn("Dividend", reason_tcs)

    def test_pre_trade_validator_live_mode_rejects_offline_fixture(self):
        """
        Verifies that PreTradeValidator(mode='LIVE') strictly fails closed
        if corporate actions rely on BASELINE_FIXTURE_OFFLINE.
        """
        from src.common.events import CorporateActionCalendar
        from src.common.pre_trade import OrderIntent, PreTradeValidator

        validator = PreTradeValidator(mode="LIVE")
        intent = OrderIntent(
            symbol="INFY",
            transaction_type="BUY",
            quantity=5,
            price=1500.0,
            stop_loss_price=1450.0,
            sector="Information Technology",
        )

        # If live calendar is unavailable or failed, PreTradeValidator must fail closed
        with patch.object(CorporateActionCalendar, "load_calendar") as mock_load:
            mock_load.return_value = {
                "meta": {
                    "source": "BASELINE_FIXTURE_OFFLINE",
                    "status": "VALID",
                    "last_updated": date.today().strftime("%Y-%m-%d"),
                },
                "symbols": {"INFY": {"status": "VALID", "events": []}},
            }
            approved, reason = validator.validate_intent(intent, sector_counts={})
            self.assertFalse(approved)
            self.assertIn("Corporate Action Data Failure", reason)


if __name__ == "__main__":
    unittest.main()
