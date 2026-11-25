import os
import re
import tempfile
import time
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiteconnect import KiteConnect
else:
    KiteConnect = Any

import pytz

from src.common import config

IST = pytz.timezone("Asia/Kolkata")
_cached_kite_client: Any = None


def is_token_valid(token_file_path):
    """
    Kite tokens are valid for the trading day and reset around 6:00 AM IST.
    Checks if token file was created after the most recent 6:00 AM IST cutoff.
    """
    if not token_file_path.exists():
        return False

    try:
        file_mtime_epoch = os.path.getmtime(token_file_path)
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

    match = re.search(r"request_token=([a-zA-Z0-9]+)", clean)
    if match:
        return match.group(1)

    # Clean any accidental URL query artifacts
    clean = clean.split("&")[0].split("?")[0].strip()
    return clean


def get_kite_client(force_refresh: bool = False) -> KiteConnect:
    """
    Initializes and returns an authenticated KiteConnect client singleton.
    Reuses existing verified session if available. If token is expired or missing,
    automatically launches the Zerodha login page in your browser and prompts for the redirect URL.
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
            with open(config.TOKEN_FILE_PATH) as f:
                access_token = f.read().strip()
        except OSError as read_err:
            print(f"[Auth] Could not read cached token file ({read_err}). Triggering re-authentication...")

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
    login_url = kite.login_url()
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

    raw_input = input("👉 Paste the entire redirected URL (or request_token): ").strip()
    request_token = extract_request_token(raw_input)

    # 3. Generate session and save token atomically only after new token is obtained
    data: Any = kite.generate_session(request_token, api_secret=config.API_SECRET)
    access_token = data["access_token"]
    kite.set_access_token(access_token)

    token_path = Path(config.TOKEN_FILE_PATH)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".access_token_", suffix=".tmp", dir=str(token_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(access_token, encoding="utf-8")
        os.replace(tmp_path, token_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    user_name = data.get("user_name", "User")
    user_id = data.get("user_id", "")
    print(
        f"\n✅ [Auth] Success! New access token generated for {user_name} ({user_id}) and saved for today.\n"
    )
    _cached_kite_client = kite
    return _cached_kite_client


if __name__ == "__main__":
    get_kite_client()
