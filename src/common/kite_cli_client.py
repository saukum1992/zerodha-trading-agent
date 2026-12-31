"""
Zerodha Kite CLI Subprocess Client for Zero-Fee Market Data.

Wraps the official ``kite`` binary (``zerodha/kite-cli``) with ``--json`` output
so the trading agent can fetch live NSE quotes (including OHLC, volume, and
upper/lower circuit limits) and historical candles on a free personal session
without paying for the Kite Connect Market Data / Historical API add-on.

Key guarantees:
  - Enforces Kite API rate limits across threads (<= 1 quote req/s, <= 3 historical req/s).
  - Fails loudly with typed ``KiteCliError`` flags for expired sessions,
    Cloudflare blocks (HTTP 403), and rate limits (HTTP 429).
  - Retries once on transient HTTP 429 responses since ``kite-cli`` does not retry.
  - Passes numeric ``--instrument-token`` directly for historical candles so the
    VM never has to download/parse ``kite-cli``'s ~90 MB instrument cache.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytz

IST = pytz.timezone("Asia/Kolkata")

_QUOTE_LOCK = threading.Lock()
_LAST_QUOTE_TIME = 0.0
_HIST_LOCK = threading.Lock()
_LAST_HIST_TIME = 0.0

MAX_QUOTE_BATCH_SIZE = 500
DEFAULT_TIMEOUT_SEC = 20.0

INTERVAL_MAP_KITE_CLI = {
    "1m": "minute",
    "minute": "minute",
    "3m": "3minute",
    "3minute": "3minute",
    "5m": "5minute",
    "5minute": "5minute",
    "10m": "10minute",
    "10minute": "10minute",
    "15m": "15minute",
    "15minute": "15minute",
    "30m": "30minute",
    "30minute": "30minute",
    "60m": "60minute",
    "1h": "60minute",
    "60minute": "60minute",
    "1d": "day",
    "d": "day",
    "day": "day",
}


class KiteCliError(RuntimeError):
    """Structured error raised when a ``kite --json`` command fails."""

    def __init__(
        self,
        message: str,
        error_type: str = "Error",
        returncode: int = 1,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.returncode = returncode

    @property
    def is_auth_error(self) -> bool:
        """Returns True if the CLI session is missing or expired."""
        msg_l = str(self).lower()
        return (
            self.error_type in ("MissingSession", "TokenException")
            or "not logged in" in msg_l
            or "session expired" in msg_l
            or "kite auth login" in msg_l
        )

    @property
    def is_cloudflare_blocked(self) -> bool:
        """Returns True if Cloudflare blocked the request before reaching Kite."""
        return self.error_type == "CloudflareBlocked" or "cloudflare" in str(self).lower()

    @property
    def is_rate_limit(self) -> bool:
        """Returns True if Kite returned HTTP 429 / TooManyRequests."""
        msg_l = str(self).lower()
        return "429" in msg_l or "too many requests" in msg_l


def resolve_kite_cli_binary() -> str:
    """
    Locates the ``kite`` CLI executable on PATH or standard install directories.
    Raises ``FileNotFoundError`` if the binary cannot be found.
    """
    found = shutil.which("kite")
    if found:
        return found

    candidates = [
        Path.home() / ".local" / "bin" / "kite",
        Path("/home/ubuntu/.local/bin/kite"),
        Path("/usr/local/bin/kite"),
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)

    raise FileNotFoundError(
        "kite CLI binary not found. Install via "
        "'curl -fsSL https://raw.githubusercontent.com/zerodha/kite-cli/main/scripts/install.sh | sh' "
        "and ensure ~/.local/bin is in PATH."
    )


def get_kite_cli_config_path() -> Path:
    """Returns the effective ``kite-cli`` ``config.json`` path."""
    override = os.environ.get("KITE_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "kite" / "config.json"
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "kite" / "config.json"
    return Path.home() / ".config" / "kite" / "config.json"


def is_kite_cli_session_valid(now_ist: datetime | None = None) -> bool:
    """
    Checks locally (without spawning a subprocess or network call) whether
    ``kite-cli`` has an ``access_token`` written after the most recent 06:00 IST cutoff.
    """
    if os.environ.get("KITE_ACCESS_TOKEN", "").strip():
        return True

    cfg_path = get_kite_cli_config_path()
    if not cfg_path.exists():
        return False

    try:
        mtime = datetime.fromtimestamp(os.path.getmtime(cfg_path), tz=IST)
        now = now_ist or datetime.now(IST)
        if now.tzinfo is None:
            now = IST.localize(now)
        else:
            now = now.astimezone(IST)
        today_6am = now.replace(hour=6, minute=0, second=0, microsecond=0)
        cutoff = today_6am if now >= today_6am else today_6am - timedelta(days=1)
        if mtime < cutoff:
            return False

        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return isinstance(data, dict) and bool(str(data.get("access_token") or "").strip())
    except Exception:
        return False


def _throttle_quote(min_interval: float = 1.05) -> None:
    """Enforces <= 1 quote request per second across all threads."""
    global _LAST_QUOTE_TIME
    with _QUOTE_LOCK:
        now = time.monotonic()
        elapsed = now - _LAST_QUOTE_TIME
        if _LAST_QUOTE_TIME > 0 and elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        _LAST_QUOTE_TIME = time.monotonic()


def _throttle_historical(min_interval: float = 0.35) -> None:
    """Enforces <= 3 historical candle requests per second across all threads."""
    global _LAST_HIST_TIME
    with _HIST_LOCK:
        now = time.monotonic()
        elapsed = now - _LAST_HIST_TIME
        if _LAST_HIST_TIME > 0 and elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        _LAST_HIST_TIME = time.monotonic()


def run_kite_cli_json(
    args: list[str],
    timeout: float = DEFAULT_TIMEOUT_SEC,
    retry_on_429: bool = True,
) -> Any:
    """
    Executes ``kite --json <args...>`` and returns the decoded JSON payload.

    Raises:
        KiteCliError: On non-zero exit status, malformed JSON, or error envelopes.
        FileNotFoundError: When the ``kite`` binary is not installed.
    """
    binary = resolve_kite_cli_binary()
    cmd = [binary, "--json", *args]

    attempts = 2 if retry_on_429 else 1
    last_err: KiteCliError | None = None

    for attempt in range(attempts):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KiteCliError(
                f"kite CLI timed out after {timeout:.0f}s: {' '.join(args)}",
                error_type="Timeout",
                returncode=1,
            ) from exc

        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        if proc.returncode == 0:
            if not stdout:
                return {}
            try:
                return json.loads(stdout)
            except json.JSONDecodeError as exc:
                raise KiteCliError(
                    f"kite CLI returned invalid JSON: {stdout[:200]}",
                    error_type="InvalidJSON",
                    returncode=0,
                ) from exc

        error_type = "Error"
        error_msg = stderr or stdout or f"kite CLI exited with code {proc.returncode}"
        if stdout:
            try:
                payload = json.loads(stdout)
                if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                    err_obj = payload["error"]
                    error_type = str(err_obj.get("type") or "Error")
                    error_msg = str(err_obj.get("message") or error_msg)
            except json.JSONDecodeError:
                pass

        last_err = KiteCliError(error_msg, error_type=error_type, returncode=proc.returncode)
        if retry_on_429 and attempt == 0 and last_err.is_rate_limit:
            time.sleep(1.1)
            continue
        raise last_err

    raise last_err or KiteCliError("kite CLI failed without error details")


def fetch_quotes(
    symbols: list[str], timeout: float = DEFAULT_TIMEOUT_SEC
) -> dict[str, dict[str, Any]]:
    """
    Fetches live quotes via ``kite --json market quote`` in batches of up to 500 symbols.

    Returns the same augmented dict shape as ``kiteconnect.KiteConnect.quote()``
    (keyed by both ``EXCHANGE:SYMBOL`` and bare ``SYMBOL``).
    """
    if not symbols:
        return {}

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in symbols:
        s = raw.strip().upper()
        if not s:
            continue
        qualified = s if ":" in s else f"NSE:{s}"
        if qualified not in seen:
            seen.add(qualified)
            normalized.append(qualified)

    if not normalized:
        return {}

    augmented: dict[str, dict[str, Any]] = {}
    for i in range(0, len(normalized), MAX_QUOTE_BATCH_SIZE):
        batch = normalized[i : i + MAX_QUOTE_BATCH_SIZE]
        _throttle_quote()
        data = run_kite_cli_json(["market", "quote", *batch], timeout=timeout)
        if isinstance(data, dict):
            for key, val in data.items():
                if not isinstance(val, dict):
                    continue
                augmented[key] = val
                if ":" in key:
                    stripped = key.split(":", 1)[1]
                    if stripped not in augmented:
                        augmented[stripped] = val

    return augmented


def fetch_historical_candles(
    instrument_token: int,
    interval: str,
    from_dt: datetime,
    to_dt: datetime,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> list[list[Any]]:
    """
    Fetches OHLCV candles via ``kite --json historical candles`` using a numeric
    ``--instrument-token`` (avoids loading ``kite-cli``'s ~90 MB instrument cache).

    Returns:
        List of ``[timestamp_iso, open, high, low, close, volume, ...]`` rows.
    """
    kite_interval = INTERVAL_MAP_KITE_CLI.get(interval.lower().strip(), "15minute")
    from_str = from_dt.strftime("%Y-%m-%d %H:%M:%S")
    to_str = to_dt.strftime("%Y-%m-%d %H:%M:%S")

    _throttle_historical()
    data = run_kite_cli_json(
        [
            "historical",
            "candles",
            "--instrument-token",
            str(int(instrument_token)),
            "--interval",
            kite_interval,
            "--from",
            from_str,
            "--to",
            to_str,
        ],
        timeout=timeout,
    )
    if isinstance(data, dict):
        candles = data.get("candles")
        if isinstance(candles, list):
            return candles
    return []


def evaluate_quote_microstructure(
    quote: dict[str, Any] | None,
    max_spread_pct: float = 0.005,
    circuit_buffer_pct: float = 0.005,
) -> tuple[bool, str]:
    """
    Validates 5-level order-book depth, bid-ask spread, and upper-circuit headroom
    from a ``kite market quote`` payload before entering a breakout trade.

    Returns:
        ``(ok, reason)``. Skips spread enforcement gracefully when depth bids/asks
        are zero (e.g. pre-market or after-hours snapshots).
    """
    if not isinstance(quote, dict) or not quote:
        return True, "no_quote_snapshot"

    ltp = float(quote.get("last_price") or 0.0)
    upper_circuit = float(quote.get("upper_circuit_limit") or 0.0)
    if upper_circuit > 0 and ltp > 0:
        if ltp >= upper_circuit * (1.0 - max(0.0, circuit_buffer_pct)):
            return (
                False,
                f"near_upper_circuit (LTP ₹{ltp:,.2f} vs UC ₹{upper_circuit:,.2f})",
            )

    depth = quote.get("depth")
    if isinstance(depth, dict):
        buys = depth.get("buy") or []
        sells = depth.get("sell") or []
        best_bid = float(buys[0].get("price") or 0.0) if buys and isinstance(buys[0], dict) else 0.0
        best_ask = (
            float(sells[0].get("price") or 0.0) if sells and isinstance(sells[0], dict) else 0.0
        )
        if best_bid > 0 and best_ask > 0 and best_ask >= best_bid:
            mid = (best_bid + best_ask) / 2.0
            spread_pct = (best_ask - best_bid) / mid
            if spread_pct > max_spread_pct:
                return (
                    False,
                    f"wide_spread ({spread_pct * 100:.2f}% > {max_spread_pct * 100:.2f}%, "
                    f"bid ₹{best_bid:,.2f} / ask ₹{best_ask:,.2f})",
                )

    return True, "ok"


def fetch_order_charges(
    tradingsymbol: str,
    transaction_type: str,
    quantity: int,
    price: float,
    exchange: str = "NSE",
    product: str = "CNC",
    order_type: str = "MARKET",
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any] | None:
    """
    Calculates exact Zerodha statutory charges via ``kite --json margins charges``
    (brokerage, STT/CTT, exchange turnover, GST, SEBI charges, stamp duty).
    Returns ``None`` on error so callers can degrade gracefully to local estimates.
    """
    if quantity <= 0 or price < 0:
        return None
    payload = [
        {
            "order_id": "preview-1",
            "exchange": exchange.upper(),
            "tradingsymbol": tradingsymbol.upper(),
            "transaction_type": transaction_type.upper(),
            "variety": "regular",
            "product": product.upper(),
            "order_type": order_type.upper(),
            "quantity": int(quantity),
            "average_price": float(price),
        }
    ]
    try:
        res = run_kite_cli_json(
            ["margins", "charges", "--input-json", json.dumps(payload)],
            timeout=timeout,
        )
    except Exception:
        return None

    if isinstance(res, list) and res and isinstance(res[0], dict):
        charges = res[0].get("charges")
        if isinstance(charges, dict):
            return {
                "total": round(float(charges.get("total") or 0.0), 2),
                "brokerage": round(float(charges.get("brokerage") or 0.0), 2),
                "stt": round(float(charges.get("transaction_tax") or 0.0), 2),
                "exchange_charges": round(float(charges.get("exchange_turnover_charge") or 0.0), 2),
                "sebi_charges": round(float(charges.get("sebi_turnover_charge") or 0.0), 2),
                "stamp_duty": round(float(charges.get("stamp_duty") or 0.0), 2),
                "gst": round(
                    float(
                        (charges.get("gst") or {}).get("total")
                        if isinstance(charges.get("gst"), dict)
                        else 0.0
                    ),
                    2,
                ),
            }
    return None


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")


def get_saved_kite_cli_user_id() -> str:
    """Reads the saved ``user_id`` from ``kite-cli``'s ``config.json``, if present."""
    cfg_path = get_kite_cli_config_path()
    if not cfg_path.exists():
        return ""
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return str(data.get("user_id") or "").strip()
    except Exception:
        pass
    return ""


class KiteCliPtyLogin:
    """
    Drives ``kite auth login`` inside a Unix pseudo-terminal (``pty``) so the user
    can complete the interactive login flow remotely via Telegram (``/login_cli``,
    ``/cli_pass``, ``/cli_method``, ``/otp``) without SSH.

    Security notes:
      - Never logs passwords, 2FA codes, or raw terminal transcripts.
      - Reads ``ZERODHA_USER_ID`` and ``ZERODHA_PASSWORD`` from environment (e.g.
        OCI Vault) when available so only the OTP needs to be sent on Telegram.
      - Gracefully cleans up the child process on timeout, completion, or cancel.
    """

    def __init__(self, timeout_sec: float = 180.0) -> None:
        self.timeout_sec = timeout_sec
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._master_fd: int | None = None
        self._state: str = "idle"
        self._pending_messages: list[str] = []
        self._auto_password: str = ""
        self._auto_password_sent: bool = False
        self._deadline: float = 0.0
        self._reader_thread: threading.Thread | None = None

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._state in (
                "starting",
                "awaiting_user_id",
                "awaiting_password",
                "awaiting_method",
                "awaiting_otp",
            )

    def _enqueue(self, msg: str) -> None:
        with self._lock:
            self._pending_messages.append(msg)

    def pop_messages(self) -> list[str]:
        """Returns and clears queued Telegram status/prompt messages."""
        with self._lock:
            msgs = list(self._pending_messages)
            self._pending_messages.clear()
            return msgs

    def _cleanup_unlocked(self, new_state: str) -> None:
        proc = self._proc
        fd = self._master_fd
        self._proc = None
        self._master_fd = None
        self._auto_password = ""
        self._auto_password_sent = False
        self._deadline = 0.0
        self._state = new_state

        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def cancel(self) -> bool:
        """Aborts any in-progress ``kite auth login`` PTY session."""
        with self._lock:
            was_active = self._proc is not None or self._state in (
                "starting",
                "awaiting_user_id",
                "awaiting_password",
                "awaiting_method",
                "awaiting_otp",
            )
            self._cleanup_unlocked("idle")
            return was_active

    def _write_line(self, value: str) -> bool:
        with self._lock:
            fd = self._master_fd
        if fd is None:
            return False
        try:
            # kite auth login uses raw-mode terminal input and expects CR (\r) for Enter
            os.write(fd, (value + "\r").encode("utf-8"))
            return True
        except OSError:
            return False

    def start(self, user_id: str | None = None, password: str | None = None) -> tuple[bool, str]:
        """
        Starts an interactive ``kite auth login`` session in a pseudo-terminal.

        Returns:
            ``(started, message)`` describing whether the session launched.
        """
        if os.name == "nt":
            return (
                False,
                "Interactive PTY login for kite-cli is supported on Linux/macOS VMs only.",
            )

        try:
            import fcntl
            import pty
            import termios
        except ImportError:
            return False, "Python pty/termios modules are unavailable in this environment."

        try:
            binary = resolve_kite_cli_binary()
        except FileNotFoundError as exc:
            return False, str(exc)

        uid = (
            (user_id or "").strip()
            or os.environ.get("ZERODHA_USER_ID", "").strip()
            or get_saved_kite_cli_user_id()
        )
        pwd = (password or "").strip() or os.environ.get("ZERODHA_PASSWORD", "").strip()

        cmd = [binary, "auth", "login"]
        if uid:
            cmd.append(uid)

        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                self._cleanup_unlocked("idle")

            master_fd, slave_fd = pty.openpty()

            def _attach_ctty() -> None:
                os.setsid()
                fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    close_fds=True,
                    preexec_fn=_attach_ctty,
                )
            except Exception as exc:
                os.close(master_fd)
                os.close(slave_fd)
                self._state = "failed"
                return False, f"Failed to start kite auth login: {exc}"
            finally:
                try:
                    os.close(slave_fd)
                except OSError:
                    pass

            self._proc = proc
            self._master_fd = master_fd
            self._auto_password = pwd
            self._auto_password_sent = False
            self._state = "starting"
            self._pending_messages.clear()
            self._deadline = time.monotonic() + self.timeout_sec

        thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader_thread = thread
        thread.start()
        return True, (
            f"Started kite-cli login for {uid or 'your account'}..."
            + (" (using stored password)" if pwd else "")
        )

    def submit_input(
        self, value: str, expected_states: tuple[str, ...] | None = None
    ) -> tuple[bool, str]:
        """Writes a user-supplied value (user ID, password, 2FA method, or OTP) into the PTY."""
        with self._lock:
            st = self._state
            if self._master_fd is None or self._proc is None:
                return False, "No active kite-cli login session. Send /login_cli first."
            if expected_states and st not in expected_states:
                return (
                    False,
                    f"kite-cli login is currently in state '{st}', not expecting that input.",
                )

        if not self._write_line(value):
            with self._lock:
                self._cleanup_unlocked("failed")
            return False, "kite-cli login process closed unexpectedly. Send /login_cli to retry."

        with self._lock:
            if self._state in (
                "awaiting_user_id",
                "awaiting_password",
                "awaiting_method",
                "awaiting_otp",
            ):
                self._state = "starting"
        return True, "Submitted."

    def _handle_chunk(self, text: str) -> None:
        cleaned = _ANSI_ESCAPE_RE.sub("", text)
        lower = cleaned.lower()

        if "logged in as" in lower:
            match = re.search(r"Logged in as[^\n]+", cleaned, flags=re.IGNORECASE)
            summary = match.group(0).strip() if match else "Logged in to kite-cli"
            with self._lock:
                self._cleanup_unlocked("succeeded")
            self._enqueue(f"✅ <b>[KITE CLI LOGIN SUCCEEDED]</b>\n<code>{summary}</code>")
            return

        if "user id:" in lower:
            with self._lock:
                self._state = "awaiting_user_id"
            self._enqueue(
                "🔐 <b>[KITE CLI LOGIN]</b>\nEnter your User ID via <code>/login_cli &lt;USER_ID&gt;</code> "
                "or reply <code>/cli_cancel</code>."
            )
            return

        if "password:" in lower:
            with self._lock:
                auto_pwd = self._auto_password
                already_sent = self._auto_password_sent
                if auto_pwd and not already_sent:
                    self._auto_password_sent = True
                    self._state = "starting"
                else:
                    self._state = "awaiting_password"
            if auto_pwd and not already_sent:
                self._write_line(auto_pwd)
                return
            self._enqueue(
                "🔑 <b>[KITE CLI LOGIN — PASSWORD]</b>\n"
                "Reply with <code>/cli_pass &lt;password&gt;</code>.\n"
                "<i>Your message will be deleted immediately after reading.</i>"
            )
            return

        if "verification method" in lower or ("app_code" in lower and "totp" in lower):
            with self._lock:
                self._state = "awaiting_method"
            self._enqueue(
                "📲 <b>[KITE CLI LOGIN — 2FA METHOD]</b>\n"
                "Reply with <code>/cli_method sms</code>, <code>totp</code>, <code>app_code</code>, or <code>pin</code>."
            )
            return

        if any(tok in lower for tok in ("otp:", "totp:", "app code:", "pin:", "two-factor")):
            with self._lock:
                self._state = "awaiting_otp"
            hint = "SMS / email OTP" if "sms" in lower or "email" in lower else "2FA code"
            self._enqueue(
                f"📲 <b>[KITE CLI LOGIN — {hint.upper()}]</b>\n"
                "Just reply with the 6-digit code directly.\n"
                "<i>Your message will be deleted immediately after reading.</i>"
            )
            return

        if "error:" in lower or "failed" in lower:
            line = cleaned.strip().splitlines()[-1][:160]
            with self._lock:
                self._cleanup_unlocked("failed")
            self._enqueue(f"❌ <b>[KITE CLI LOGIN FAILED]</b>\n<code>{line}</code>")

    def _reader_loop(self) -> None:
        buf = ""
        while True:
            with self._lock:
                fd = self._master_fd
                proc = self._proc
                deadline = self._deadline
            if fd is None or proc is None:
                return
            if deadline > 0 and time.monotonic() >= deadline:
                with self._lock:
                    self._cleanup_unlocked("failed")
                self._enqueue(
                    "⏱️ <b>[KITE CLI LOGIN TIMED OUT]</b>\nSend <code>/login_cli</code> to try again."
                )
                return

            try:
                ready, _, _ = select.select([fd], [], [], 0.25)
            except (OSError, ValueError):
                break

            if ready:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
                if len(buf) > 4096:
                    buf = buf[-2048:]
                self._handle_chunk(buf)
                # Reset buffer only after prompt tokens have been handled
                if any(
                    tok in buf.lower()
                    for tok in (
                        "user id:",
                        "password:",
                        "otp:",
                        "totp:",
                        "app code:",
                        "pin:",
                        "logged in as",
                        "verification method",
                    )
                ):
                    buf = ""

            if proc.poll() is not None:
                break

        with self._lock:
            final_state = self._state
            rc = proc.returncode if proc is not None else None
            if final_state not in ("succeeded", "failed", "idle"):
                if rc == 0:
                    self._cleanup_unlocked("succeeded")
                else:
                    self._cleanup_unlocked("failed")
                    self._enqueue(
                        f"❌ <b>[KITE CLI LOGIN EXITED]</b> (code {rc})\nSend <code>/login_cli</code> to retry."
                    )


def fetch_options_chain_pcr(
    underlying: str = "NIFTY",
    strikes: int = 10,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any] | None:
    """
    Fetches live options chain Window PCR (Put/Call OI ratio) via
    ``kite --json options chain <UNDERLYING> --strikes <N>``.

    Returns:
        Dict with ``underlying``, ``expiry``, ``spot``, ``window_pcr``,
        ``put_oi``, ``call_oi``, or ``None`` if unavailable.
    """
    clean = underlying.strip().upper()
    if not clean:
        return None
    n_strikes = max(1, min(25, int(strikes)))
    try:
        data = run_kite_cli_json(
            ["options", "chain", clean, "--strikes", str(n_strikes)],
            timeout=timeout,
        )
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    raw_pcr = data.get("window_pcr")
    if raw_pcr is None:
        return None
    try:
        pcr_val = float(raw_pcr)
    except (TypeError, ValueError):
        return None

    put_oi = 0.0
    call_oi = 0.0
    for row in data.get("rows") or []:
        if not isinstance(row, dict):
            continue
        call_leg = row.get("call")
        put_leg = row.get("put")
        if isinstance(call_leg, dict) and isinstance(call_leg.get("oi"), (int, float)):
            call_oi += float(call_leg["oi"])
        if isinstance(put_leg, dict) and isinstance(put_leg.get("oi"), (int, float)):
            put_oi += float(put_leg["oi"])

    return {
        "underlying": str(data.get("underlying") or clean),
        "expiry": str(data.get("expiry") or ""),
        "spot": float(data.get("spot") or 0.0),
        "window_pcr": round(pcr_val, 3),
        "put_oi": round(put_oi, 0),
        "call_oi": round(call_oi, 0),
    }
