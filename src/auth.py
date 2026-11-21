import os
from datetime import datetime, date
from kiteconnect import KiteConnect
from src import config

def is_token_valid(token_file_path):
    """
    Kite tokens are valid for the trading day and reset around 6:00 AM IST.
    Checks if token file was created today.
    """
    if not token_file_path.exists():
        return False
    
    file_mtime = datetime.fromtimestamp(os.path.getmtime(token_file_path)).date()
    return file_mtime == date.today()

def get_kite_client():
    """
    Initializes and returns an authenticated KiteConnect client.
    Reuses existing valid token if available, otherwise prompts for request token.
    """
    if not config.API_KEY or not config.API_SECRET:
        raise ValueError(
            "API_KEY and API_SECRET are missing! Please fill them inside .env file."
        )

    kite = KiteConnect(api_key=config.API_KEY)

    # 1. Try loading cached token from today
    if is_token_valid(config.TOKEN_FILE_PATH):
        with open(config.TOKEN_FILE_PATH, "r") as f:
            access_token = f.read().strip()
        if access_token:
            kite.set_access_token(access_token)
            try:
                # Validate that token is genuinely active on Zerodha's servers
                kite.profile()
                print("[Auth] Reusing existing valid access token from today.")
                return kite
            except Exception:
                print("[Auth] Cached token expired or was invalidated. Re-authenticating...")
                try:
                    if config.TOKEN_FILE_PATH.exists():
                        config.TOKEN_FILE_PATH.unlink()
                except Exception:
                    pass

    # 2. Need a fresh login
    login_url = kite.login_url()
    print("\n" + "=" * 60)
    print("ZERODHA AUTHENTICATION REQUIRED")
    print("=" * 60)
    print("1. Open this URL in your browser and log in:")
    print(f"\n   {login_url}\n")
    print("2. After login, you will be redirected to your Redirect URL.")
    print("   Look at your browser's address bar. It will look like:")
    print("   http://127.0.0.1/?request_token=YOUR_REQUEST_TOKEN&action=login...\n")
    
    request_token = input("3. Paste the request_token here: ").strip()

    if not request_token:
        raise ValueError("Request token cannot be empty.")

    # 3. Generate session and save token
    data = kite.generate_session(request_token, api_secret=config.API_SECRET)
    access_token = data["access_token"]
    kite.set_access_token(access_token)

    with open(config.TOKEN_FILE_PATH, "w") as f:
        f.write(access_token)

    print("[Auth] Success! New access token generated and saved for today.\n")
    return kite

if __name__ == "__main__":
    get_kite_client()
