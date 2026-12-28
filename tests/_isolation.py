"""
Test isolation framework for Zerodha Trading Agent.
Ensures unit tests never modify, create, or delete files in the real data/ directory.
Patches all DATA_DIR references across the codebase to an isolated TemporaryDirectory for every test.
"""

import hashlib
import shutil
import tempfile
import unittest
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

REAL_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def take_data_snapshot() -> dict[str, tuple[int, int, str]]:
    """Captures a snapshot of all files, sizes, mtimes, and SHA256 digests in real data/."""
    snapshot: dict[str, tuple[int, int, str]] = {}
    if not REAL_DATA_DIR.exists():
        return snapshot
    for p in REAL_DATA_DIR.rglob("*"):
        if p.is_file():
            rel = str(p.relative_to(REAL_DATA_DIR))
            stat = p.stat()
            with open(p, "rb") as f:
                h = hashlib.sha256(f.read()).hexdigest()
            snapshot[rel] = (stat.st_size, stat.st_mtime_ns, h)
    return snapshot


# Take snapshot at import time before test execution starts
INITIAL_DATA_SNAPSHOT = take_data_snapshot()


def populate_isolated_dir(temp_path: Path) -> None:
    """Populates read-only seed data (historical candles and cache) into isolated temp directory."""
    temp_path.mkdir(parents=True, exist_ok=True)

    # Copy historical candles if present
    real_hist = REAL_DATA_DIR / "historical"
    if real_hist.exists():
        shutil.copytree(real_hist, temp_path / "historical", dirs_exist_ok=True)
    else:
        (temp_path / "historical").mkdir(parents=True, exist_ok=True)

    # Copy instruments and flow caches if present
    real_inst = REAL_DATA_DIR / "instruments_cache.json"
    if real_inst.exists():
        shutil.copy2(real_inst, temp_path / "instruments_cache.json")

    real_flows = REAL_DATA_DIR / "fii_dii_flows_cache.json"
    if real_flows.exists():
        shutil.copy2(real_flows, temp_path / "fii_dii_flows_cache.json")

    # Ensure backtest subdirectories exist
    (temp_path / "backtest" / "swing").mkdir(parents=True, exist_ok=True)


PATCH_TARGETS = [
    ("src.common.order_manager.DATA_DIR", lambda p: p),
    ("src.common.events.DATA_DIR", lambda p: p),
    ("src.common.market_regime.DATA_DIR", lambda p: p),
    ("src.common.market_regime.FII_DII_CACHE_FILE", lambda p: p / "fii_dii_flows_cache.json"),
    ("src.common.gtt_registry.DATA_DIR", lambda p: p),
    ("src.common.data_loader.DATA_DIR", lambda p: p),
    ("src.common.data_loader.CACHE_DIR", lambda p: p / "historical"),
    ("src.common.data_loader.INSTRUMENTS_CACHE_FILE", lambda p: p / "instruments_cache.json"),
    ("src.intraday.agent.DATA_DIR", lambda p: p),
    ("src.intraday.events.DATA_DIR", lambda p: p),
    ("src.intraday.risk_manager.DATA_DIR", lambda p: p),
    ("src.intraday.portfolio_backtester.DATA_DIR", lambda p: p / "backtest"),
    ("src.swing.portfolio_manager.DATA_DIR", lambda p: p),
    ("src.swing.backtester.DATA_DIR", lambda p: p / "backtest" / "swing"),
    ("src.swing.run_backtest.DATA_DIR", lambda p: p / "backtest" / "swing"),
    ("src.common.config.TOKEN_FILE_PATH", lambda p: p / "access_token.txt"),
    ("src.common.agent_logger.LOGS_DIR", lambda p: p / "logs"),
    ("src.common.alerts.remote_commands.DATA_DIR", lambda p: p),
]


def _blocked_network(*args, **kwargs):
    raise RuntimeError(
        "Real network/API calls are forbidden inside the unit test suite. Mock the client instead."
    )


def _blocked_auth(*args, **kwargs):
    raise RuntimeError("auth must be mocked in tests")


NETWORK_PATCH_TARGETS = [
    "requests.Session.request",
    "urllib.request.urlopen",
    "yfinance.Ticker.history",
    "src.common.data_loader._get_kite",
    "src.common.kite_cli_client.subprocess.run",
]

AUTH_PATCH_TARGETS = [
    "src.common.auth.get_kite_client",
    "src.common.order_manager.get_kite_client",
    "src.common.market_regime.get_kite_client",
    "src.common.data_loader.get_kite_client",
    "src.intraday.agent.get_kite_client",
    "webbrowser.open",
    "builtins.input",
]


@contextmanager
def isolated_test_context() -> Generator[Path, None, None]:
    """Context manager providing a fresh isolated temporary directory with all DATA_DIR, auth, and network targets patched."""
    with tempfile.TemporaryDirectory() as td:
        temp_path = Path(td)
        populate_isolated_dir(temp_path)

        patchers = [patch(target, transform(temp_path)) for target, transform in PATCH_TARGETS]
        patchers.extend(
            patch(target, side_effect=_blocked_network) for target in NETWORK_PATCH_TARGETS
        )
        patchers.extend(patch(target, side_effect=_blocked_auth) for target in AUTH_PATCH_TARGETS)
        patchers.append(patch("src.common.auth._cached_kite_client", None))
        for p in patchers:
            p.start()
        try:
            yield temp_path
        finally:
            try:
                from src.common.agent_logger import close_agent_logger

                close_agent_logger()
            except Exception:
                pass
            for p in reversed(patchers):
                try:
                    p.stop()
                except Exception:
                    pass


class IsolatedTestCase(unittest.TestCase):
    """Base test case providing automatic per-test data directory isolation."""

    def run(self, result: unittest.TestResult | None = None) -> unittest.TestResult | None:
        if self.__class__.__name__ == "TestZZDataUnchanged":
            return super().run(result)
        with isolated_test_context():
            return super().run(result)


# Apply automatic isolation to all unittest.TestCase instances across the test suite
_original_test_case_run = unittest.TestCase.run


def _isolated_run(
    self: unittest.TestCase, result: unittest.TestResult | None = None
) -> unittest.TestResult | None:
    if self.__class__.__name__ == "TestZZDataUnchanged":
        return _original_test_case_run(self, result)
    with isolated_test_context():
        return _original_test_case_run(self, result)


unittest.TestCase.run = _isolated_run  # type: ignore[assignment]
