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
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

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
    if not clean or not re.fullmatch(r"[a-zA-Z0-9_-]+", clean):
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


def _resolve_callback_bind_target() -> tuple[str, int] | None:
    """
    Determines the (host, port) for the ephemeral OAuth callback HTTP server.
    Uses CALLBACK_BIND_HOST / CALLBACK_BIND_PORT when explicitly configured (e.g. behind
    Tailscale Serve HTTPS), otherwise binds local http://127.0.0.1[:port] or localhost.
    """
    bind_port = int(getattr(config, "CALLBACK_BIND_PORT", 0) or 0)
    bind_host = str(getattr(config, "CALLBACK_BIND_HOST", "") or "").strip()
    if bind_port > 0:
        return (bind_host or "127.0.0.1", bind_port)

    redirect_url = str(getattr(config, "REDIRECT_URL", "http://127.0.0.1") or "").strip()
    parsed = urlparse(redirect_url)
    host = parsed.hostname or "127.0.0.1"
    scheme = (parsed.scheme or "http").lower()
    if scheme != "http" or host not in ("127.0.0.1", "localhost"):
        return None
    return (host, parsed.port or 80)


def _stop_callback_server(
    callback_pair: tuple[HTTPServer, threading.Thread] | None,
    stop_event: threading.Event | None = None,
) -> None:
    """Cleanly shuts down and closes an ephemeral OAuth callback HTTP server."""
    if stop_event is not None:
        stop_event.set()
    if callback_pair is None:
        return
    server, cb_thread = callback_pair
    try:
        server.shutdown()
    except Exception:
        pass
    try:
        server.server_close()
    except Exception:
        pass
    cb_thread.join(timeout=0.5)


def _start_local_callback_server(
    result_box: dict[str, Any], stop_event: threading.Event
) -> tuple[HTTPServer, threading.Thread] | None:
    """
    Starts an ephemeral HTTP server on REDIRECT_URL (or CALLBACK_BIND_HOST/PORT) to
    capture Zerodha's redirected ?request_token=... automatically.
    Returns (server, thread) or None if callback binding is not applicable or fails.
    """
    target = _resolve_callback_bind_target()
    if target is None:
        return None
    host, port = target

    class _ReusableHTTPServer(HTTPServer):
        allow_reuse_address = True

    class _CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            req_parsed = urlparse(self.path)
            if req_parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return

            qs = parse_qs(req_parsed.query)
            token_vals = qs.get("request_token", [])
            if token_vals and token_vals[0].strip():
                result_box["token"] = token_vals[0].strip()
                result_box["source"] = "browser_callback"
                body = (
                    b"<!doctype html><html><body style='font-family:sans-serif;padding:2rem;'>"
                    b"<h2>&#9989; Zerodha Login Successful</h2>"
                    b"<p>Request token captured by Trading Agent. You may close this browser tab.</p>"
                    b"</body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                stop_event.set()
                return

            status_vals = qs.get("status", [])
            if status_vals and status_vals[0].lower() != "success":
                body = (
                    b"<!doctype html><html><body style='font-family:sans-serif;padding:2rem;'>"
                    b"<h2>&#10060; Zerodha Login Did Not Succeed</h2>"
                    b"<p>Please retry logging in from your browser.</p>"
                    b"</body></html>"
                )
                self.send_response(400)
            else:
                body = (
                    b"<!doctype html><html><body style='font-family:sans-serif;padding:2rem;'>"
                    b"<h2>Waiting for Zerodha OAuth redirect...</h2>"
                    b"</body></html>"
                )
                self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    try:
        server = _ReusableHTTPServer((host, port), _CallbackHandler)
    except OSError as bind_err:
        print(
            f"ℹ️ [Auth] Local redirect listener unavailable on {host}:{port} ({bind_err}). "
            "Falling back to manual URL paste / Telegram /login."
        )
        return None

    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    print(f"🌐 [Auth] Listening for Zerodha browser redirect on http://{host}:{port}/ ...")
    return server, thread


def _prompt_for_request_token(
    login_url: str,
    reason: str = "Zerodha authentication required",
    prestarted_callback: tuple[HTTPServer, threading.Thread] | None = None,
    result_box: dict[str, Any] | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[str, bool]:
    """
    Prompts for a Zerodha request_token concurrently via:
      1. Local HTTP callback server on REDIRECT_URL (auto-captures same-machine redirects)
      2. Terminal stdin paste
      3. Telegram /login <url_or_token> (when configured and enabled)

    Returns:
        (raw_input, telegram_active)
    """
    notifier = get_telegram_notifier()
    telegram_active = bool(
        getattr(config, "TELEGRAM_LOGIN_ENABLED", True) and notifier.is_configured
    )

    ev = stop_event if stop_event is not None else threading.Event()
    box = result_box if result_box is not None else {}
    owns_callback = prestarted_callback is None
    callback_pair = (
        prestarted_callback
        if prestarted_callback is not None
        else _start_local_callback_server(box, ev)
    )

    try:
        if not telegram_active and callback_pair is None:
            raw_input = input("👉 Paste the entire redirected URL (or request_token): ").strip()
            return raw_input, False

        if telegram_active:
            notifier.flush_updates()
            sent = notifier.send_login_prompt(login_url, reason=reason)
            if sent:
                print(
                    "📲 [Auth] Login link sent to Telegram! Complete login in browser or reply on Telegram with /login <url_or_token>."
                )

        def _read_stdin() -> None:
            try:
                val = input("👉 Paste the entire redirected URL (or request_token): ").strip()
                if val and not ev.is_set():
                    box.setdefault("token", val)
                    box.setdefault("source", "terminal")
            except (EOFError, OSError):
                box["stdin_eof"] = True
                return
            except KeyboardInterrupt:
                box["interrupted"] = True
            ev.set()

        stdin_thread = threading.Thread(target=_read_stdin, daemon=True)
        stdin_thread.start()

        timeout_sec = int(getattr(config, "TELEGRAM_LOGIN_TIMEOUT_SEC", 300))

        # Fast-path for immediate stdin/callback returns (including mocked builtins.input in tests)
        if ev.wait(timeout=0.05):
            stdin_thread.join(timeout=0.2)
            if box.get("interrupted"):
                raise KeyboardInterrupt
            if "token" in box:
                if box.get("source") == "browser_callback":
                    print("\n✅ [Auth] Captured request_token automatically from browser redirect.")
                return str(box["token"]), telegram_active

        if telegram_active:
            tg_token = notifier.wait_for_login_token(
                timeout_sec=timeout_sec,
                poll_interval_sec=2.0,
                stop_event=ev,
            )
            if tg_token and not ev.is_set():
                ev.set()
                print("\n📲 [Auth] Received Zerodha request_token from Telegram.")
                return tg_token, telegram_active
        else:
            ev.wait(timeout=timeout_sec)

        if box.get("interrupted"):
            raise KeyboardInterrupt
        if "token" in box:
            if box.get("source") == "browser_callback":
                print("\n✅ [Auth] Captured request_token automatically from browser redirect.")
            return str(box["token"]), telegram_active

        raise TimeoutError(
            f"Timed out after {timeout_sec}s waiting for Zerodha request_token via browser, terminal, or Telegram."
        )
    finally:
        if owns_callback:
            _stop_callback_server(callback_pair, ev)
        else:
            ev.set()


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
    cb_stop = threading.Event()
    cb_box: dict[str, Any] = {}
    callback_pair = _start_local_callback_server(cb_box, cb_stop)
    try:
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
            prestarted_callback=callback_pair,
            result_box=cb_box,
            stop_event=cb_stop,
        )
    finally:
        _stop_callback_server(callback_pair, cb_stop)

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
        self._last_cli_reminder_date: date | None = None
        self._last_prompt_ts: float = 0.0
        self._cb_pair: tuple[HTTPServer, threading.Thread] | None = None
        self._cb_box: dict[str, Any] = {}
        self._cb_stop: threading.Event | None = None
        self._cb_deadline: float = 0.0
        from src.common.kite_cli_client import KiteCliPtyLogin

        self._cli_login = KiteCliPtyLogin()

    def _ensure_callback_listener(self) -> None:
        """Starts or extends the temporary OAuth redirect listener for remote/local auto-capture."""
        timeout_sec = max(30, int(getattr(config, "TELEGRAM_LOGIN_TIMEOUT_SEC", 300)))
        if self._cb_pair is not None:
            self._cb_deadline = time.monotonic() + timeout_sec
            return
        self._cb_stop = threading.Event()
        self._cb_box = {}
        self._cb_pair = _start_local_callback_server(self._cb_box, self._cb_stop)
        if self._cb_pair is not None:
            self._cb_deadline = time.monotonic() + timeout_sec

    def stop_callback_listener(self) -> None:
        """Stops any active background OAuth redirect listener cleanly."""
        _stop_callback_server(self._cb_pair, self._cb_stop)
        self._cb_pair = None
        self._cb_stop = None
        self._cb_box = {}
        self._cb_deadline = 0.0

    def _activate_login_payload(self, payload: str, notifier: TelegramNotifier) -> None:
        """Completes Kite login from a request_token/URL, refreshes client, and notifies Telegram."""
        try:
            new_kite, user_name, user_id = _complete_kite_login_with_profile(payload)
            self.awaiting_auth = False
            self._last_reminder_date = datetime.now(IST).date()
            self.stop_callback_listener()
            if self.on_authenticated is not None:
                self.on_authenticated(new_kite)
            notifier.send_login_success(user_name, user_id)
        except Exception as err:
            notifier.send_login_error(redact_secrets(str(err)))

    def poll_cli_login(self, notifier: TelegramNotifier) -> bool:
        """Flushes any queued prompts/results from an active ``kite-cli`` PTY login session."""
        msgs = self._cli_login.pop_messages()
        for msg in msgs:
            notifier.send_message(msg)
        return bool(msgs)

    def poll_callback(self, notifier: TelegramNotifier) -> bool:
        """
        Checks whether the background OAuth callback listener captured a request_token
        (e.g. via Tailscale Serve HTTPS) and completes login automatically, and flushes
        any pending prompts from an active ``kite-cli`` PTY login session.
        Returns True if authentication completed, False otherwise.
        """
        self.poll_cli_login(notifier)
        if self._cb_pair is None:
            return False

        if self._cb_stop is not None and self._cb_stop.is_set() and "token" in self._cb_box:
            token = str(self._cb_box["token"])
            print("\n✅ [Auth] Captured request_token automatically from OAuth redirect.")
            self._activate_login_payload(token, notifier)
            return not self.awaiting_auth

        if self._cb_deadline > 0 and time.monotonic() >= self._cb_deadline:
            self.stop_callback_listener()
        return False

    def requires_kite_auth(self) -> bool:
        """Returns True when this engine mode depends on Zerodha Kite sessions."""
        if self.mode == "LIVE":
            return True
        if self.mode == "PAPER" and str(getattr(config, "DATA_SOURCE", "zerodha")).lower() in (
            "zerodha",
            "kite_cli",
        ):
            return True
        return False

    def _parse_hhmm(self, hhmm: str) -> tuple[int, int]:
        try:
            h_str, m_str = hhmm.strip().split(":", 1)
            return max(0, min(23, int(h_str))), max(0, min(59, int(m_str)))
        except Exception:
            return 8, 0

    def check_premarket_reminder(
        self, notifier: TelegramNotifier, now_ist: datetime | None = None
    ) -> bool:
        """
        Sends a once-per-day Telegram reminder with the Zerodha login link during the
        pre-market window (default 08:00–09:15 IST on weekdays) if no valid token exists.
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
        rem_h, rem_m = self._parse_hhmm(
            str(getattr(config, "PREMARKET_AUTH_REMINDER_TIME", "08:00"))
        )
        window_start = now.replace(hour=rem_h, minute=rem_m, second=0, microsecond=0)
        market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
        if not (window_start <= now < market_open):
            return False

        sent_any = False

        # Determine which sessions need reminding today
        need_api = False
        if self._last_reminder_date != today:
            if is_token_valid(config.TOKEN_FILE_PATH):
                self._last_reminder_date = today
            else:
                need_api = True

        need_cli = False
        if (
            str(getattr(config, "DATA_SOURCE", "zerodha")).lower() == "kite_cli"
            and self._last_cli_reminder_date != today
        ):
            from src.common.kite_cli_client import is_kite_cli_session_valid

            if is_kite_cli_session_valid(now_ist=now):
                self._last_cli_reminder_date = today
            else:
                need_cli = True

        # Send a single combined message when both API & CLI sessions are expired
        if need_api:
            try:
                login_url = get_login_url()
                if need_cli:
                    sent = notifier.send_login_prompt(
                        login_url,
                        reason="Pre-market reminder: today's Zerodha API session is not authenticated yet",
                        include_cli_login=True,
                        cli_reason="Pre-market reminder: today's kite-cli market-data session is expired",
                    )
                else:
                    sent = notifier.send_login_prompt(
                        login_url,
                        reason="Pre-market reminder: today's Zerodha API session is not authenticated yet",
                    )
                if sent:
                    self._last_reminder_date = today
                    self._last_prompt_ts = time.monotonic()
                    self._ensure_callback_listener()
                    sent_any = True
                    if need_cli:
                        self._last_cli_reminder_date = today
                        need_cli = False
            except Exception as err:
                print(
                    f"[Auth Warning] Failed to send pre-market Telegram login reminder: {redact_secrets(str(err))}"
                )

        if need_cli:
            try:
                sent_cli = notifier.send_cli_login_prompt(
                    reason="Pre-market reminder: today's kite-cli market-data session is expired"
                )
                if sent_cli:
                    self._last_cli_reminder_date = today
                    sent_any = True
            except Exception as err:
                print(
                    f"[Auth Warning] Failed to send pre-market kite-cli reminder: {redact_secrets(str(err))}"
                )

        return sent_any

    def handle_token_exception(
        self,
        notifier: TelegramNotifier,
        detail: str = "Token expired or rejected",
        now_ist: datetime | None = None,
    ) -> None:
        """
        Pauses trading cycles and sends a rate-limited Telegram login prompt so the user
        can re-authenticate remotely via /login <url_or_token>.

        If a token resets early (e.g. Zerodha's ~06:00 AM IST cutoff) before
        ``PREMARKET_AUTH_REMINDER_TIME`` (default 08:00 IST) on a weekday, the prompt
        is deferred so ``check_premarket_reminder()`` sends it at the configured morning time.
        """
        self.awaiting_auth = True
        reset_cached_kite_client()

        now = now_ist or datetime.now(IST)
        if now.weekday() < 5:
            rem_h, rem_m = self._parse_hhmm(
                str(getattr(config, "PREMARKET_AUTH_REMINDER_TIME", "08:00"))
            )
            window_start = now.replace(hour=rem_h, minute=rem_m, second=0, microsecond=0)
            if now < window_start:
                return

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
                self._ensure_callback_listener()
            except Exception as err:
                print(
                    f"[Auth Warning] Failed to send Telegram re-auth prompt: {redact_secrets(str(err))}"
                )

    def _handle_cli_login_command(
        self, action: str, payload: str, raw_cmd: str, notifier: TelegramNotifier
    ) -> bool:
        """Handles /login_cli, /cli_pass, /cli_method, /otp, and /cli_cancel commands."""
        if not bool(getattr(config, "TELEGRAM_LOGIN_ENABLED", True)):
            notifier.send_message(
                "⚠️ <code>telegram_login_enabled</code> is disabled in <code>config.toml</code>."
            )
            return True

        if action == "cancel":
            stopped = self._cli_login.cancel()
            notifier.send_message(
                "🛑 Cancelled active kite-cli login session."
                if stopped
                else "ℹ️ No active kite-cli login session."
            )
            return True

        if action == "start":
            if self._cli_login.state == "awaiting_user_id" and payload:
                ok, msg = self._cli_login.submit_input(
                    payload, expected_states=("awaiting_user_id",)
                )
            else:
                ok, msg = self._cli_login.start(user_id=payload or None)
            icon = "📡" if ok else "⚠️"
            notifier.send_message(f"{icon} {msg}")
            time.sleep(0.15)
            self.poll_cli_login(notifier)
            return True

        if action == "password":
            notifier.delete_message_for_command(raw_cmd)
            if not payload:
                notifier.send_message("⚠️ Usage: <code>/cli_pass &lt;password&gt;</code>")
                return True
            ok, msg = self._cli_login.submit_input(payload, expected_states=("awaiting_password",))
            if not ok:
                notifier.send_message(f"⚠️ {msg}")
            time.sleep(0.15)
            self.poll_cli_login(notifier)
            return True

        if action == "method":
            if not payload:
                notifier.send_message("⚠️ Usage: <code>/cli_method sms|totp|app_code|pin</code>")
                return True
            ok, msg = self._cli_login.submit_input(payload, expected_states=("awaiting_method",))
            if not ok:
                notifier.send_message(f"⚠️ {msg}")
            time.sleep(0.15)
            self.poll_cli_login(notifier)
            return True

        if action == "otp":
            notifier.delete_message_for_command(raw_cmd)
            if not payload:
                notifier.send_message("⚠️ Usage: <code>/otp &lt;code&gt;</code>")
                return True
            ok, msg = self._cli_login.submit_input(payload, expected_states=("awaiting_otp",))
            if not ok:
                notifier.send_message(f"⚠️ {msg}")
            time.sleep(0.15)
            self.poll_cli_login(notifier)
            return True

        return False

    def handle_telegram_command(self, cmd: str, notifier: TelegramNotifier) -> bool:
        """
        Processes /login, /reauth, /login_cli, /cli_pass, /cli_method, /otp, /cli_cancel
        commands (or direct request_token= URLs).
        Returns True if cmd was a login command/payload, False otherwise.
        """
        from src.common.alerts.telegram_notifier import TelegramNotifier as _TgNotifier

        cli_action, cli_payload = _TgNotifier.parse_cli_login_command(
            cmd, active_cli_state=self._cli_login.state
        )
        if cli_action is not None:
            return self._handle_cli_login_command(cli_action, cli_payload, cmd, notifier)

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
                self._ensure_callback_listener()
            except Exception as err:
                notifier.send_login_error(redact_secrets(str(err)))
            return True

        self._activate_login_payload(payload, notifier)
        return True


def get_active_kite_client(preferred_client: Any = None) -> Any | None:
    """
    Returns an authenticated KiteConnect client without triggering interactive login.
    Checks preferred_client, cached singleton, or today's access_token.txt file.
    """
    global _cached_kite_client
    if preferred_client is not None:
        return preferred_client
    if _cached_kite_client is not None:
        return _cached_kite_client
    if not config.API_KEY or not is_token_valid(config.TOKEN_FILE_PATH):
        return None
    try:
        access_token = config.TOKEN_FILE_PATH.read_text(encoding="utf-8").strip()
        if not access_token:
            return None
        from kiteconnect import KiteConnect

        kite = KiteConnect(api_key=config.API_KEY)
        kite.set_access_token(access_token)
        _cached_kite_client = kite
        return _cached_kite_client
    except Exception:
        return None


if __name__ == "__main__":
    get_kite_client()
