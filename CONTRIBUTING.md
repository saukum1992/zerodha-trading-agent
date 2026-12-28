# Contributing to `zerodha-trading-agent`

Thank you for contributing! This repository runs an algorithmic trading agent for NSE equities using Zerodha Kite Connect. Safety, risk controls, and zero-cost OCI infrastructure are non-negotiable.

## Branching & Pull Request Workflow

1. **Never push directly to `develop` or `main`.** Create a short-lived branch from `develop`:
   - `feat/<short-description>` — new features or strategy improvements
   - `fix/<short-description>` — bug fixes or risk hardening
   - `chore/<short-description>` — docs, formatting, CI, or dependency updates
2. Keep pull requests focused and small.
3. Complete the full checklist in `.github/pull_request_template.md`.
4. Ensure CI checks (**Python Lint, Hygiene & Tests** and **Terraform Format & Validate**) pass.
5. Request review from `@saukum1992` (listed in `.github/CODEOWNERS`) and resolve all feedback before merging.
6. Use **Squash and merge** (or rebase) to keep git history clean, and delete merged branches.

## Non-Negotiable Safety Rules

- **Paper Mode by Default:** Keep `TRADING_MODE = "PAPER"` by default. Never introduce changes that accidentally trigger live orders.
- **Fail-Closed Risk & Data Controls:** Broker errors, feed outages, missing indicators, and unknown market regime/VIX must fail closed.
- **No Bypassing `PreTradeValidator`:** All orders must route through `PreTradeValidator.validate_intent()` and `OrderManager.place_order()`.
- **Protect Manual/Foreign GTTs:** Never touch GTT orders outside `data/gtt_registry_{mode}.json`.
- **Statistical Rigor:** Strategy changes must include out-of-sample / walk-forward results with statutory fees and slippage, respecting the $N \ge 30$ sample gate.
- **No Secrets or Runtime Data in Git:** Never commit `.env`, `access_token.txt`, `*.token`, `*.tfvars`, `backend.hcl`, `*.tfstate`, `logs/`, or `data/`.
- **Always Free OCI Infra & Centralized Secrets:** Changes under `terraform/oci/` must stay within Always Free limits. Define secrets in `cloud-infra` (OCI Vault), not here.

## Local Checks Before Opening a PR

```bash
# Lint
ruff check .

# Full isolated test suite (data/ integrity enforced by test_zz_data_unchanged.py)
python -m unittest discover tests

# Terraform checks (when touching terraform/oci/)
terraform -chdir=terraform/oci fmt -check -recursive
terraform -chdir=terraform/oci init -backend=false
terraform -chdir=terraform/oci validate
```

### Optional Pre-commit Hooks

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```

## Branch Protection

Changes to `develop` (and `main`) should go through pull requests with passing CI checks, resolved review threads, and code owner review from `@saukum1992`.
