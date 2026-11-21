# Zerodha Trading Agent

An automated trading agent framework built with Python and Zerodha's [Kite Connect API](https://kite.trade/).

## Directory Structure

```text
zerodha-trading-agent/
├── .env                # Your private API credentials (never committed to git)
├── .env.example        # Template for credentials
├── .gitignore          # Keeps secrets and tokens out of version control
├── requirements.txt    # Python dependencies
├── access_token.txt    # Cached daily access token (auto-generated)
└── src/
    ├── __init__.py
    ├── config.py       # Configuration and environment loader
    ├── auth.py         # Zerodha OAuth session and token manager
    └── test_connection.py # Health check for API connectivity and account funds
```

## Setup Instructions

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Configure Your `.env`
Open `.env` in this directory and fill in your Kite Connect API credentials:
```ini
ZERODHA_API_KEY=your_kite_api_key
ZERODHA_API_SECRET=your_kite_api_secret
REDIRECT_URL=http://127.0.0.1
```

### 3. Verify Connection
Run the connection test script:
```bash
python -m src.test_connection
```
The script will give you a login link. Open it in your browser, log in, copy the `request_token` from your address bar, and paste it into the terminal. Once verified, your access token is cached locally for the day.
