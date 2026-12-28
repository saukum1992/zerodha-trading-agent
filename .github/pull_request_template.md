## Summary

<!-- Briefly describe what changed and why. -->

## Type of Change

- [ ] Bug fix (non-breaking)
- [ ] Strategy / backtest change
- [ ] Risk / execution / GTT / RMS safety change
- [ ] Infrastructure (`terraform/oci`) change
- [ ] Documentation / CI / tooling update

## Safety & Risk Guardrail Checklist (Required)

- [ ] **Paper-Mode Default Preserved:** `TRADING_MODE` remains `"PAPER"` by default; no live orders can be triggered unintentionally.
- [ ] **Fail-Closed Controls Intact:** Broker/feed errors, missing indicators, and unknown market regime/VIX still fail closed.
- [ ] **PreTradeValidator & OrderManager:** No order path bypasses `PreTradeValidator.validate_intent()` or reduce-only SELL protections.
- [ ] **Live GTT / Foreign GTT Protection:** Agent only manages registered GTTs in `data/gtt_registry_{mode}.json` and never modifies manual/foreign GTTs.
- [ ] **No Secrets or Runtime Data Committed:** No `.env`, `access_token.txt`, `*.tfvars`, `backend.hcl`, `*.tfstate`, `logs/`, or `data/` files committed.
- [ ] **Always Free Infrastructure:** Any `terraform/oci` change stays strictly within OCI Always Free limits (no paid resources, no secret definitions here — secrets belong in `cloud-infra`).

## Verification

- [ ] `ruff check .` passes
- [ ] `python -m unittest discover tests` passes (and `test_zz_data_unchanged.py` confirms `data/` is untouched)
- [ ] `terraform -chdir=terraform/oci fmt -check -recursive` passes (if `terraform/` was modified)
- [ ] For strategy changes: included out-of-sample / walk-forward results noting sample size ($N \ge 30$ gate) and statutory fees + slippage

## Rollback / Notes

<!-- Optional: test output summary, edge cases considered, or rollback steps. -->
