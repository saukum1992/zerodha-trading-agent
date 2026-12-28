# Security Policy

## Reporting a Vulnerability or Credential Leak

Do **not** open an issue or paste credentials in PRs, comments, or logs.

1. Report privately via [GitHub Security Advisories](https://github.com/saukum1992/zerodha-trading-agent/security/advisories/new).
2. Include the affected module, impact, and steps to reproduce (redact all tokens, keys, and account IDs).

## If a Credential or Token Is Accidentally Committed

1. **Assume it is compromised immediately.**
2. Revoke and regenerate the affected credential immediately:
   - **Zerodha Kite API secret / access token / password** — regenerate in Kite Developer Console & change password/2FA.
   - **Telegram bot token** — revoke via `@BotFather` (`/revoke`).
   - **Tailscale auth key** — revoke in the Tailscale admin console.
3. Update the secret in OCI Vault via the corresponding masked-prompt script in `cloud-infra/scripts/`.
4. Notify `@saukum1992` to purge the secret from git history if required.

## Live Trading & Secret Handling Rules

- Never commit `.env*` (except `.env.example`), `access_token.txt`, `*.token`, `*.tfvars`, `backend.hcl`, `*.tfstate*`, `*.pem`, `*.key`, `id_rsa*`, `logs/`, or `data/`.
- Never run `scripts/verify_gtt_live.py` or `scripts/verify_sell_live.py` in CI or with automated credentials.
- All runtime secrets are fetched into memory from OCI Vault via Instance Principal.
