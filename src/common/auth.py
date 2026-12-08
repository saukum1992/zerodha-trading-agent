"""
Zerodha Kite Connect Authentication & Session Manager.

Supports:
  - Daily cached access_token.txt validation (6:00 AM IST cutoff)
  - Dual interactive login prompt (terminal stdin + Telegram /login handoff)
  - Atomic token persistence and in-process KiteConnect client caching
  - TelegramAuthController for pre-market reminders, remote /login commands,
    and TokenException pause/resume recovery in continuous trading loops
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiteconnect import KiteConnect

    from src.common.alerts.telegram_notifier import TelegramNotifier
else:
    KiteConnect = Any

import pytz

from src.common import config
from src.common.agent_logger import redact_secrets
from src.common.alerts.telegram_notifier import get_telegram_notifier

IST = pytz.timezone("Asia/Kolkata")
_cached_kite_client: Any = None


def is_token_valid(token_file_path: Path | str) -> bool:
    """
    Kite tokens are valid for the trading day and reset around 6:00 AM IST.
    Checks if token file was created after the most recent 6:00 AM IST cutoff.
    """
    path = Path(token_file_path)
    if not path.exists():
        return False

    try:
        file_mtime_epoch = os.path.getmtime(path)
        token_mtime = datetime.fromtimestamp(file_mtime_epoch, tz=IST)
        now_ist = datetime.now(IST)

        today_6am = now_ist.replace(hour=6, minute=0, second=0, microsecond=0)
        if now_ist >= today_6am:
            cutoff = today_6am
        else:
            cutoff = today_6am - timedelta(days=1)

        return token_mtime >= cutoff
    except Exception:
        return False


def extract_request_token(raw_input: str) -> str:
    """
    Extracts the clean request_token from either a full redirected URL
    (e.g. http://127.0.0.1/?action=login&status=success&request_token=XXXXX)
    or a directly pasted token string.
    """
    clean = raw_input.strip()
    if not clean:
        raise ValueError("Input cannot be empty.")

    match = re.search(r"request_token=([a-zA-Z0-9_-]+)", clean)
    if match:
        return match.group(1)

    # Clean any accidental URL query artifacts
    clean = clean.split("&")[0].split("?")[0].strip()
    if not clean:
        raise ValueError("Could not extract a valid request_token from input.")
    return clean


def reset_cached_kite_client() -> None:
    """Clears the in-process cached KiteConnect client and closes its HTTP session."""
    global _cached_kite_client
    if _cached_kite_client is not None:
        try:
            if hasattr(_cached_kite_client, "reqsession") and _cached_kite_client.reqsession:
                _cached_kite_client.reqsession.close()
        except Exception:
            pass
    _cached_kite_client = None


def get_login_url() -> str:
    """Builds and returns the official Zerodha Kite Connect OAuth login URL."""
    if not config.API_KEY:
        raise ValueError("ZERODHA_API_KEY is missing! Please fill it inside .env file.")
    from kiteconnect import KiteConnect

    kite = KiteConnect(api_key=config.API_KEY)
    return str(kite.login_url())


def is_token_exception(exc: BaseException) -> bool:
    """
    Returns True if exc (or any chained __cause__/__context__) is a Zerodha TokenException
    indicating an expired or rejected session token.
    """
    token_exc_cls: type[BaseException] | None = None
    try:
        from kiteconnect.exceptions import TokenException

        token_exc_cls = TokenException
    except Exception:
        pass

    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if token_exc_cls is not None and isinstance(cur, token_exc_cls):
            return True
        if type(cur).__name__ == "TokenException":
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def save_access_token_atomically(access_token: str, token_path: Path | None = None) -> Path:
    """Atomically writes access_token to disk using temp-file + os.replace."""
    target = Path(token_path or config.TOKEN_FILE_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".access_token_", suffix=".tmp", dir=str(target.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(access_token, encoding="utf-8")
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def _complete_kite_login_with_profile(
    raw_input: str, kite: KiteConnect | None = None
) -> tuple[KiteConnect, str, str]:
    """
    Internal helper that exchanges raw_input for an access_token, saves it atomically,
    updates _cached_kite_client, and returns (client, user_name, user_id) without an
    extra profile() API round-trip.
    """
    global _cached_kite_client
    if not config.API_KEY or not config.API_SECRET:
        raise ValueError("API_KEY and API_SECRET are missing! Please fill them inside .env file.")

    from kiteconnect import KiteConnect

    request_token = extract_request_token(raw_input)
    client = kite or KiteConnect(api_key=config.API_KEY)
    data: Any = client.generate_session(request_token, api_secret=config.API_SECRET)
    access_token = data["access_token"]
    client.set_access_token(access_token)
    save_access_token_atomically(access_token)

    user_name = str(data.get("user_name", "User"))
    user_id = str(data.get("user_id", ""))
    print(
        f"\n✅ [Auth] Success! New access token generated for {user_name} ({user_id}) and saved for today.\n"
    )
    _cached_kite_client = client
    return client, user_name, user_id


def complete_kite_login(raw_input: str, kite: KiteConnect | None = None) -> KiteConnect:
    """
    Exchanges a redirected URL or raw request_token for a daily Kite access_token,
    persists it atomically, and updates the cached KiteConnect singleton.
    """
    client, _, _ = _complete_kite_login_with_profile(raw_input, kite=kite)
    return client


def _prompt_for_request_token(
    login_url: str, reason: str = "Zerodha authentication required"
) -> tuple[str, bool]:
    """
    Prompts for a Zerodha request_token via terminal stdin and, when configured,
    simultaneously via Telegram (/login <url_or_token>).

    Returns:
        (raw_input, telegram_active)
    """
    notifier = get_telegram_notifier()
    telegram_active = bool(
        getattr(config, "TELEGRAM_LOGIN_ENABLED", True) and notifier.is_configured
    )

    if not telegram_active:
        raw_input = input("👉 Paste the entire redirected URL (or request_token): ").strip()
        return raw_input, False

    notifier.flush_updates()
    sent = notifier.send_login_prompt(login_url, reason=reason)
    if sent:
        print(
            "📲 [Auth] Login link sent to Telegram! Paste the redirect URL here OR reply on Telegram with /login <url_or_token>."
        )

    stop_event = threading.Event()
    result_box: dict[str, Any] = {}

    def _read_stdin() -> None:
        try:
            val = input("👉 Paste the entire redirected URL (or request_token): ").strip()
            if val:
                result_box["token"] = val
                result_box["source"] = "terminal"
        except (EOFError, OSError):
            result_box["stdin_eof"] = True
            return
        except KeyboardInterrupt:
            result_box["interrupted"] = True
        stop_event.set()

    stdin_thread = threading.Thread(target=_read_stdin, daemon=True)
    stdin_thread.start()

    # Fast-path for immediate stdin returns (including mocked builtins.input in tests)
    if stop_event.wait(timeout=0.05):
        stdin_thread.join(timeout=0.2)
        if result_box.get("interrupted"):
            raise KeyboardInterrupt
        if "token" in result_box:
            return str(result_box["token"]), telegram_active

    timeout_sec = int(getattr(config, "TELEGRAM_LOGIN_TIMEOUT_SEC", 300))
    tg_token = notifier.wait_for_login_token(
        timeout_sec=timeout_sec,
        poll_interval_sec=2.0,
        stop_event=stop_event,
    )
    if tg_token:
        stop_event.set()
        print("\n📲 [Auth] Received Zerodha request_token from Telegram.")
        return tg_token, telegram_active

    if result_box.get("interrupted"):
        raise KeyboardInterrupt
    if "token" in result_box:
        return str(result_box["token"]), telegram_active

    raise TimeoutError(
        f"Timed out after {timeout_sec}s waiting for Zerodha request_token via terminal or Telegram."
    )


def get_kite_client(force_refresh: bool = False) -> KiteConnect:
    """
    Initializes and returns an authenticated KiteConnect client singleton.
    Reuses existing verified session if available. If token is expired or missing,
    opens the Zerodha login page in your browser, sends the login link to Telegram
    (when enabled), and accepts the redirect URL/request_token from either source.
    """
    global _cached_kite_client
    if _cached_kite_client is not None and not force_refresh:
        return _cached_kite_client

    if not config.API_KEY or not config.API_SECRET:
        raise ValueError("API_KEY and API_SECRET are missing! Please fill them inside .env file.")

    from kiteconnect import KiteConnect
    from kiteconnect.exceptions import TokenException

    kite = KiteConnect(api_key=config.API_KEY)

    # 1. Try loading cached token from today
    if not force_refresh and is_token_valid(config.TOKEN_FILE_PATH):
        access_token = ""
        try:
            with open(config.TOKEN_FILE_PATH, encoding="utf-8") as f:
                access_token = f.read().strip()
        except OSError as read_err:
            print(
                f"[Auth] Could not read cached token file ({read_err}). Triggering re-authentication..."
            )

        if access_token:
            kite.set_access_token(access_token)
            max_attempts = 3
            last_network_err: Exception | None = None
            token_rejected = False
            for attempt in range(max_attempts):
                try:
                    profile: Any = kite.profile()
                    user_name = profile.get("user_name", "User")
                    user_id = profile.get("user_id", "")
                    print(
                        f"[Auth] Reusing existing valid access token from today ({user_name} - {user_id})."
                    )
                    _cached_kite_client = kite
                    return _cached_kite_client
                except TokenException as te:
                    print(
                        f"[Auth] Zerodha rejected token (TokenException: {te}). Triggering re-authentication..."
                    )
                    token_rejected = True
                    try:
                        if hasattr(kite, "reqsession") and kite.reqsession:
                            kite.reqsession.close()
                    except Exception:
                        pass
                    break
                except Exception as net_err:
                    last_network_err = net_err
                    if attempt < max_attempts - 1:
                        time.sleep(0.5 * (2**attempt))

            if not token_rejected and last_network_err is not None:
                try:
                    if hasattr(kite, "reqsession") and kite.reqsession:
                        kite.reqsession.close()
                except Exception:
                    pass
                raise ConnectionError(
                    f"Failed to verify Kite access token after {max_attempts} attempts "
                    f"(existing token preserved): {last_network_err}"
                ) from last_network_err

    # 2. Need a fresh login
    login_url = str(kite.login_url())
    print("\n" + "=" * 65)
    print("🔐 ZERODHA AUTHENTICATION REQUIRED")
    print("=" * 65)
    print("Opening Zerodha login page in your default browser...")
    try:
        webbrowser.open(login_url)
    except Exception:
        pass

    print("\nIf browser did not open automatically, visit:")
    print(f"👉 {login_url}\n")
    print("After logging in, your browser will redirect to a URL like:")
    print("http://127.0.0.1/?action=login&status=success&request_token=XXXXX\n")

    raw_input, telegram_active = _prompt_for_request_token(
        login_url,
        reason="Daily Zerodha Kite session required",
    )

    # 3. Generate session and save token atomically only after new token is obtained
    client, user_name, user_id = _complete_kite_login_with_profile(raw_input, kite=kite)
    if telegram_active:
        try:
            get_telegram_notifier().send_login_success(user_name, user_id)
        except Exception:
            pass

    return client


class TelegramAuthController:
    """
    Coordinates remote Telegram /login commands, once-per-day pre-market login
    reminders, and TokenException pause/resume recovery in continuous loops.
    """

    def __init__(
        self,
        mode: str,
        on_authenticated: Callable[[Any], None] | None = None,
    ) -> None:
        self.mode = str(mode).upper()
        self.on_authenticated = on_authenticated
        self.awaiting_auth = False
        self._last_reminder_date: date | None = None
        self._last_prompt_ts: float = 0.0

    def requires_kite_auth(self) -> bool:
        """Returns True when this engine mode depends on Zerodha Kite sessions."""
        if self.mode == "LIVE":
            return True
        if (
            self.mode == "PAPER"
            and str(getattr(config, "DATA_SOURCE", "zerodha")).lower() == "zerodha"
        ):
            return True
        return False

    def _parse_hhmm(self, hhmm: str) -> tuple[int, int]:
        try:
            h_str, m_str = hhmm.strip().split(":", 1)
            return max(0, min(23, int(h_str))), max(0, min(59, int(m_str)))
        except Exception:
            return 8, 50

    def check_premarket_reminder(
        self, notifier: TelegramNotifier, now_ist: datetime | None = None
    ) -> bool:
        """
        Sends a once-per-day Telegram reminder with the Zerodha login link during the
        pre-market window (default 08:50–09:15 IST on weekdays) if no valid token exists.
        """
        if not bool(getattr(config, "PREMARKET_AUTH_REMINDER", True)):
            return False
        if not bool(getattr(config, "TELEGRAM_LOGIN_ENABLED", True)):
            return False
        if not notifier.is_configured or not self.requires_kite_auth():
            return False

        now = now_ist or datetime.now(IST)
        if now.weekday() >= 5:
            return False

        today = now.date()
        if self._last_reminder_date == today:
            return False

        rem_h, rem_m = self._parse_hhmm(
            str(getattr(config, "PREMARKET_AUTH_REMINDER_TIME", "08:50"))
        )
        window_start = now.replace(hour=rem_h, minute=rem_m, second=0, microsecond=0)
        market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
        if not (window_start <= now < market_open):
            return False

        if is_token_valid(config.TOKEN_FILE_PATH):
            self._last_reminder_date = today
            return False

        try:
            login_url = get_login_url()
            sent = notifier.send_login_prompt(
                login_url,
                reason="Pre-market reminder: today's Zerodha session is not authenticated yet",
            )
            if sent:
                self._last_reminder_date = today
                self._last_prompt_ts = time.monotonic()
                return True
        except Exception as err:
            print(
                f"[Auth Warning] Failed to send pre-market Telegram login reminder: {redact_secrets(str(err))}"
            )
        return False

    def handle_token_exception(
        self, notifier: TelegramNotifier, detail: str = "Token expired or rejected"
    ) -> None:
        """
        Pauses trading cycles and sends a rate-limited Telegram login prompt so the user
        can re-authenticate remotely via /login <url_or_token>.
        """
        self.awaiting_auth = True
        reset_cached_kite_client()

        now_mono = time.monotonic()
        if self._last_prompt_ts > 0 and (now_mono - self._last_prompt_ts) < 300:
            return

        if notifier.is_configured and bool(getattr(config, "TELEGRAM_LOGIN_ENABLED", True)):
            try:
                login_url = get_login_url()
                notifier.send_login_prompt(
                    login_url,
                    reason=f"Zerodha TokenException ({redact_secrets(detail)}). Trading paused until /login completes.",
                )
                self._last_prompt_ts = now_mono
            except Exception as err:
                print(
                    f"[Auth Warning] Failed to send Telegram re-auth prompt: {redact_secrets(str(err))}"
                )

    def handle_telegram_command(self, cmd: str, notifier: TelegramNotifier) -> bool:
        """
        Processes /login and /reauth commands (or direct request_token= URLs).
        Returns True if cmd was a login command/payload, False otherwise.
        """
        is_login, payload = notifier.parse_login_command(cmd, allow_bare_token=self.awaiting_auth)
        if not is_login:
            return False

        if not bool(getattr(config, "TELEGRAM_LOGIN_ENABLED", True)):
            notifier.send_message(
                "⚠️ <code>telegram_login_enabled</code> is disabled in <code>config.toml</code>."
            )
            return True

        if not payload:
            try:
                login_url = get_login_url()
                token_ok = is_token_valid(config.TOKEN_FILE_PATH)
                reason = (
                    "Manual /login requested (today's token file exists — use link to refresh)"
                    if token_ok
                    else "Manual /login requested — no valid token for today"
                )
                notifier.send_login_prompt(login_url, reason=reason)
                self._last_prompt_ts = time.monotonic()
            except Exception as err:
                notifier.send_login_error(redact_secrets(str(err)))
            return True

        try:
            new_kite, user_name, user_id = _complete_kite_login_with_profile(payload)
            self.awaiting_auth = False
            self._last_reminder_date = datetime.now(IST).date()
            if self.on_authenticated is not None:
                self.on_authenticated(new_kite)
            notifier.send_login_success(user_name, user_id)
        except Exception as err:
            notifier.send_login_error(redact_secrets(str(err)))
        return True


if __name__ == "__main__":
    get_kite_client()
