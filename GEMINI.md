# 🤖 AGENT RULES & OPERATIONAL INSTRUCTIONS

## 📌 Critical Mandate: Always Update Docs, Markdown Files & In-Code Docstrings on Commit

Whenever code is added, modified, refactored, or committed in this repository, you **MUST ALWAYS** update all relevant documentation, `.md` files, and **in-code docstrings** alongside or before committing:

1. **Mandatory Documentation Synchronization**:
   - **`README.md`**: Update architecture trees, feature descriptions, institutional guards, and command tables.
   - **`INSTRUCTIONS.md`**: Update user instructions, quick command references, workflows, and parameter explanations.
   - **`AGENT.md`**: Update architectural diagrams, operational components, conviction scoring, and RMS specifications.
   - **`FLOW.md` & `diagram.html`**: Update Mermaid.js sequence, state, and flowchart diagrams whenever control flow or execution logic changes.
   - **`stocks.md`**: Update watchlist mappings, sectors, or ticker notes if watchlist logic is touched.

2. **Mandatory In-Code Docstring Synchronization**:
   - **Module & Runner Header Docstrings**: Every Python script's top docstring (e.g., `trade.py`, `main.py`, `report.py`) must be updated to list all current commands, flags, and usage examples whenever a command is added or changed.
   - **CLI Help Text**: Update `show_help()` or `argparse` descriptions so console output accurately reflects current functionality.
   - **Function & Class Docstrings**: Update all docstrings whenever arguments, return types, or operational logic change.
   - **No Stale Docstrings**: Never commit code with missing commands or outdated usage examples in header docstrings.

3. **Never Commit Stale Documentation**:
   - No feature, command, CLI flag, safety check, or module integration should exist in code without being clearly documented across both `.md` files and in-code docstrings.
   - All documentation must accurately mirror the live, working codebase at every commit.

4. **Code Quality & Testing Standards Before Commit**:
   - Run type checks: `python -m pyright .` (must maintain `0 errors, 0 warnings`).
   - Run linter & formatter: `python -m ruff check .` and `python -m ruff format .` (must be 100% PEP 8 compliant).
   - Run test suite: `python -m unittest tests/test_safety_guards.py` and `python src/execution/test_execution.py` (all tests must pass `OK`).
   - Verify master configuration in `config.toml`. Never hardcode API keys or secret credentials.

5. **Mandatory Strategy Backtest Validation (`trade.py backtest` Parity)**:
   - Whenever adding a new trading strategy or modifying any entry/exit/risk parameter in `config.toml`, **ALWAYS** run the full backtest using the **exact live parity path**:
     - `python trade.py backtest` (which uses `_build_swing_portfolio_backtester()` in `src/swing/run_backtest.py` and `train_ratio=0.50`).
     - `python trade.py backtest --wfo` (rolling walk-forward optimization across multiple folds to verify out-of-sample robustness and avoid overfitting to a single split).
   - **Never** instantiate `SwingPortfolioBacktester()` directly with class defaults or run a simplified scratch simulator to make parameter decisions — always compare against `develop` through `_build_swing_portfolio_backtester()`.
   - Record the before/after XIRR, ROI, Profit Factor, Win Rate, Max Drawdown, and Sharpe in the PR description.

6. **Secret Management Separation (`cloud-infra` vs. App Repo)**:
   - **Never** define OCI Vault secrets, store plaintext secret values, or add OCI secret-push scripts inside `zerodha-trading-agent`.
   - Define all OCI Vault secret placeholders in **`cloud-infra/terraform/oci/main.tf`** (`module.security.vault_secrets`).
   - Create masked-prompt update scripts (`getpass`) in **`cloud-infra/scripts/update_<app>_<secret>.py`** using `scripts/_oci_vault.py`.
   - In `zerodha-trading-agent`, only accept the Vault **Secret OCID** via Terraform (`terraform/oci/variables.tf`, `terraform.tfvars`, and empty placeholder in `terraform.tfvars.example`), pass it into `/etc/default/zerodha-agent`, and fetch it into memory at runtime in `cloud-init.yaml.tftpl` (`run-zerodha-agent.sh` via `fetch-oci-vault-env.py`).
