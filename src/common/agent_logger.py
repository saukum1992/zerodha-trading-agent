"""
Persistent Daily Agent Logger
=============================
Writes structured, secret-redacted daily logs to logs/agent_YYYY-MM-DD.log
with IST ISO-8601 timestamps, PID, and execution mode (PAPER/LIVE).
Logging errors are strictly non-fatal.
"""

from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import sys
import traceback
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

import pytz

from src.common import config

IST = pytz.timezone("Asia/Kolkata")
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
LOGS_DIR = ROOT_DIR / "logs"

_current_mode: str = str(getattr(config, "TRADING_MODE", "PAPER")).upper()
_warned_log_failure: bool = False
_configured_logger: logging.Logger | None = None
_original_excepthook = sys.excepthook

_KV_SECRET_RE = re.compile(
    r"(?i)\b(access_token|request_token|api_key|api_secret|bot_token|token|secret|password|authorization)\b(\s*[:=]\s*[\"']?)([^\s\"',;&]+)"
)
_URL_PARAM_SECRET_RE = re.compile(
    r"(?i)(request_token|access_token|api_key|api_secret|token|secret)=([^\s&\"']+)"
)
_TELEGRAM_BOT_RE = re.compile(r"https://api\.telegram\.org/bot[^/\s]+")


def get_git_commit() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT_DIR, text=True
            ).strip()
        )
    except Exception:
        return "unknown"


def set_log_mode(mode: str) -> None:
    global _current_mode
    _current_mode = str(mode).upper()


def redact_secrets(text: str) -> str:
    """Masks tokens, secrets, API keys, and request_token= URLs from log strings."""
    if not text:
        return text
    masked = _TELEGRAM_BOT_RE.sub("https://api.telegram.org/bot[REDACTED]", text)
    masked = _URL_PARAM_SECRET_RE.sub(r"\1=[REDACTED]", masked)
    masked = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", masked)
    for literal in (
        getattr(config, "API_KEY", ""),
        getattr(config, "API_SECRET", ""),
        os.getenv("TELEGRAM_BOT_TOKEN", ""),
    ):
        if literal and len(literal) >= 4:
            masked = masked.replace(literal, "[REDACTED]")
    return masked


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            record.msg = redact_secrets(msg)
            record.args = ()
        except Exception:
            pass
        return True


class ModeContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "mode"):
            record.mode = _current_mode
        return True


class ISTFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=IST)
        return dt.isoformat(timespec="seconds")


class NonFatalTimedRotatingFileHandler(TimedRotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802
        global _warned_log_failure
        if not _warned_log_failure:
            _warned_log_failure = True
            print(f"[Logger Warning] Failed writing to agent log file: {self.baseFilename}")


def prune_old_logs(target_dir: Path, keep_days: int = 30) -> int:
    """
    Deletes ``agent_YYYY-MM-DD.log*`` files older than ``keep_days`` days.
    ``TimedRotatingFileHandler`` only rotates suffixed backups, not fresh daily
    filenames created across restarts, so this prevents unbounded disk growth.
    """
    if keep_days <= 0 or not target_dir.is_dir():
        return 0
    cutoff_epoch = datetime.now(IST).timestamp() - (keep_days * 86400)
    removed = 0
    for path in target_dir.glob("agent_*.log*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff_epoch:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            pass
    return removed


def get_agent_logger(mode: str | None = None, log_dir: Path | None = None) -> logging.Logger:
    """Returns the configured persistent daily agent logger (non-fatal on I/O errors)."""
    global _configured_logger, _warned_log_failure
    if mode is not None:
        set_log_mode(mode)

    target_dir = log_dir or LOGS_DIR
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    log_path = target_dir / f"agent_{today_str}.log"

    logger = logging.getLogger("zerodha_agent")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Reconfigure if log_dir/date changed or not yet configured
    existing_path = None
    for h in logger.handlers:
        if isinstance(h, TimedRotatingFileHandler):
            existing_path = Path(h.baseFilename)
            break

    if existing_path == log_path and _configured_logger is not None:
        return logger

    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        prune_old_logs(target_dir, keep_days=30)
        handler = NonFatalTimedRotatingFileHandler(
            filename=str(log_path),
            when="midnight",
            interval=1,
            backupCount=30,
            encoding="utf-8",
            utc=False,
        )
        handler.setFormatter(
            ISTFormatter("%(asctime)s pid=%(process)d mode=%(mode)s %(levelname)s %(message)s")
        )
        handler.addFilter(ModeContextFilter())
        handler.addFilter(RedactionFilter())
        logger.addHandler(handler)
    except Exception as e:
        if not _warned_log_failure:
            _warned_log_failure = True
            print(f"[Logger Warning] Could not initialize log file ({log_path}): {e}")

    _configured_logger = logger
    return logger


def close_agent_logger() -> None:
    """Closes and removes all handlers on the agent logger (for clean Windows temp cleanup)."""
    global _configured_logger
    logger = logging.getLogger("zerodha_agent")
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    _configured_logger = None


def log_event(message: str, level: int = logging.INFO, mode: str | None = None, **kwargs: Any) -> None:
    """Convenience helper to write a redacted log line non-fatally."""
    try:
        logger = get_agent_logger(mode=mode)
        logger.log(level, message, **kwargs)
    except Exception as e:
        global _warned_log_failure
        if not _warned_log_failure:
            _warned_log_failure = True
            print(f"[Logger Warning] Non-fatal logging error: {e}")


def install_crash_and_signal_handlers(mode: str | None = None) -> None:
    """Installs top-level exception and signal handlers so crashes always log a traceback."""
    if mode is not None:
        set_log_mode(mode)

    def _excepthook(exc_type, exc_value, exc_tb):
        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log_event(f"SHUTDOWN | reason=unhandled_exception\n{tb_str}", level=logging.CRITICAL)
        try:
            from src.common.alerts.telegram_notifier import send_telegram_alert

            send_telegram_alert(f"🚨 [Agent Crash] Unhandled exception: {exc_type.__name__}: {exc_value}")
        except Exception:
            pass
        _original_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _excepthook

    def _sig_handler(signum, _frame):
        sig_name = signal.Signals(signum).name
        log_event(f"SHUTDOWN | reason=signal:{sig_name}", level=logging.WARNING)
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _sig_handler)
        except Exception:
            pass


def guard_live_state_in_paper(component: str, requested_mode: str, state_file: Path | str) -> None:
    """
    Refuses LIVE-mode state initialization when config.TRADING_MODE is PAPER,
    unless ALLOW_LIVE_STATE_IN_PAPER=1 is explicitly set (with loud WARNING).
    Always logs STATE_INIT with process command line and git commit hash.
    """
    req_mode = str(requested_mode).upper()
    cfg_mode = str(getattr(config, "TRADING_MODE", "PAPER")).upper()
    commit_hash = get_git_commit()
    argv_str = " ".join(sys.argv)

    if req_mode == "LIVE" and cfg_mode == "PAPER":
        if os.getenv("ALLOW_LIVE_STATE_IN_PAPER") != "1":
            log_event(
                f"LIVE_STATE_BLOCKED | component={component} config_mode={cfg_mode} "
                f"requested_mode={req_mode} file={state_file} commit={commit_hash} argv={argv_str}",
                level=logging.CRITICAL,
                mode=req_mode,
            )
            raise PermissionError(
                f"Refusing to initialize {component} in LIVE mode while config TRADING_MODE is PAPER. "
                "Set ALLOW_LIVE_STATE_IN_PAPER=1 only for deliberate verification scripts."
            )
        warn_msg = (
            f"LIVE_STATE_OVERRIDE | ALLOW_LIVE_STATE_IN_PAPER=1 active for {component} in PAPER config | "
            f"file={state_file} commit={commit_hash} argv={argv_str}"
        )
        log_event(warn_msg, level=logging.WARNING, mode=req_mode)
        print(f"⚠️ [WARNING] {warn_msg}")

    log_event(
        f"STATE_INIT | component={component} mode={req_mode} file={state_file} "
        f"commit={commit_hash} argv={argv_str}",
        mode=req_mode,
    )
