# OCI Always Free Terraform Stack (`terraform/oci`)

Provisions a **$0 Always Free** Ubuntu VM, VCN, and OCI Vault + Instance Principal IAM stack on Oracle Cloud Infrastructure (defaulting to Mumbai `ap-mumbai-1`) pre-bootstrapped for `zerodha-trading-agent` (`Asia/Kolkata` timezone, 2 GB swapfile, Python venv tooling, official Zerodha `kite-cli` binary in `/home/ubuntu/.local/bin/kite`, optional Tailscale, optional auto-clone, and `zerodha-agent.service` systemd unit).

## Modular Layout (`modules/`)
- `modules/network`: Always Free VCN, Internet Gateway, public route table, security list (`UDP 41641` for Tailscale), and public subnet.
- `modules/security`: Always Free `DEFAULT` OCI Vault, `SOFTWARE` Master Key, VM Instance Principal Dynamic Group, and least-privilege Vault + Capacity Monitor IAM policies.
- `modules/compute`: Always Free Ubuntu VM (`VM.Standard.E2.1.Micro` or `VM.Standard.A1.Flex`) and `cloud-init.yaml.tftpl` bootstrap.
- `modules/backup`: Private Always Free Object Storage backup bucket (`zerodha-agent-state-backups`, 20 GB free pool), 30-day lifecycle policy, and VM backup IAM policy.
- `modules/monitoring`: Always Free OCI Notifications topic, optional email subscription, high CPU/memory alarms, and `$1`/`₹1` Monthly Budget cost guardrail.
Run `terraform init -backend-config=backend.hcl` once after pulling to register the local modules.

## Always Free Guardrails Enforced
- **`instance_shape`**: Strictly restricted via `validation` to `VM.Standard.E2.1.Micro` (AMD 1 GB + 2 GB swapfile, default for reliable Mumbai capacity) or `VM.Standard.A1.Flex` (ARM).
- **`arm_ocpus` / `arm_memory_in_gbs`**: Capped at `2` OCPUs and `12` GB RAM (safe current Always Free limit).
- **`boot_volume_size_in_gbs`**: Capped between `50` and `200` GB (Always Free total storage quota).
- **Networking**: Uses 1 VCN, 1 Internet Gateway, 1 Public Subnet, stateless `UDP 41641` for Tailscale, and an **ephemeral** public IPv4 (all Always Free; does not allocate paid reserved IPs or load balancers).
- **Secrets (`enable_vault_secrets = true`)**: Creates an Always Free `DEFAULT` OCI Vault, `SOFTWARE` Master Key (unlimited & \$0), a VM-scoped Dynamic Group (`instance.id`), and a least-privilege IAM policy (`read secret-family in tenancy`). Actual `.env` values stay **out** of `terraform.tfvars` and `terraform.tfstate`.
- **State & Log Backups (`enable_backup_bucket = true`)**: Creates a private Always Free OCI Object Storage bucket (`zerodha-agent-state-backups`, 20 GB free pool) with an auto-expire lifecycle rule (`backup_retention_days = 30` under `snapshots/`). On the VM, `zerodha-backup.timer` syncs `data/*.json` and `logs/` daily at `16:05` IST via Instance Principal (intentionally excluding `access_token.txt` so sessions regenerate cleanly via `/login` on rebuilds), and `run-zerodha-agent.sh` restores missing state JSON files on fresh rebuilds (`--restore-if-missing`).
- **Monitoring & Notifications (`enable_monitoring_alerts = true`)**: Creates an Always Free OCI Notifications topic (`zerodha-agent-alerts`), optional email subscription (`alert_email`), and `oci_computeagent` alarms (`CpuUtilization[5m].mean() > 90` and `MemoryUtilization[5m].mean() > 92`).
- **Budget Cost Guardrail (`enable_budget_alert = true`)**: Creates a free monthly OCI Budget (`monthly_budget_amount = 1`) scoping `compartment_ocid`, with `50%` actual and `100%` forecast spend alert rules sent to `alert_email` when set.
- **Flex & Micro Capacity Monitor (`enable_capacity_monitor = true`)**: Authorizes the VM's Instance Principal Dynamic Group to query OCI Compute Capacity Reports (`compute-capacity-reports`) and runs [`monitor_oci_capacity.py`](file:///c:/Users/sauku/VSCode/zerodha-trading-agent/scripts/monitor_oci_capacity.py) via `zerodha-capacity-monitor.timer` (every `5` minutes by default, 0 MB idle RAM) to check a multi-size `VM.Standard.A1.Flex` ladder (`2x12,2x8,1x6,1x4` via `capacity_monitor_sizes` / `OCI_CAPACITY_SIZES`) plus Always Free `VM.Standard.E2.1.Micro` (`capacity_monitor_include_micro = true` / `OCI_CAPACITY_INCLUDE_MICRO`) in a single batched API call per AD and send a grouped Telegram alert when any size/shape becomes `AVAILABLE` (anti-spam deduplicated in `data/oci_capacity_monitor_state.json`, never calling Telegram `getUpdates`). You can also query live capacity anytime from Telegram via `/capacity` (all Flex sizes + Micro) or `/capacity 1 6` (specific size).
- **Remote Encrypted State (`backend "oci"` in `versions.tf`)**: Uses Terraform `>= 1.12` native OCI Object Storage backend with locking (`If-None-Match: *`) into a dedicated private, versioned bucket (`resources-tfstate` via [`setup_oci_tfstate_backend.py`](file:///c:/Users/sauku/VSCode/zerodha-trading-agent/scripts/setup_oci_tfstate_backend.py)), keeping `terraform.tfstate` isolated from the VM's Instance Principal permissions (`zerodha-agent-state-backups`).

## Usage

1. Configure OCI CLI authentication (`~/.oci/config`).
2. Copy `terraform.tfvars.example` to `terraform.tfvars` and fill in your tenancy OCID and SSH public key.
3. Bootstrap the private versioned OCI remote-state bucket (`resources-tfstate`) and initialize/migrate state (`backend.hcl` is gitignored):

```powershell
# Preview target bucket, namespace, and backend.hcl path
python scripts/setup_oci_tfstate_backend.py --dry-run

# Create private versioned bucket, write terraform/oci/backend.hcl, and migrate state
python scripts/setup_oci_tfstate_backend.py --cleanup-local-state

cd terraform\oci
terraform plan
terraform apply
```

*(Or manually copy `backend.hcl.example` to `backend.hcl` and run `terraform init -backend-config=backend.hcl`.)*

## Storing Shared Tailscale Key, Git Token & `.env` in OCI Vault

After `terraform apply` prints `vault_id` and `vault_key_id`:

1. **Tailscale Auth Key (`tailscale-auth-key` — keeps plaintext key out of `tfvars`/`tfstate`):**
```bash
TS_B64=$(printf '%s' '<YOUR_TAILSCALE_AUTH_KEY>' | base64 -w0)
oci vault secret create-base64 \
  --compartment-id <compartment_ocid> \
  --vault-id <vault_id_from_output> \
  --key-id <vault_key_id_from_output> \
  --secret-name tailscale-auth-key \
  --secret-content-content "$TS_B64"
```

2. **Shared GitHub PAT (reusable across multiple VMs — generic name `github-pat-read`):**
```bash
# Base64-encode your read-only GitHub PAT (no trailing newline) and store in OCI Vault
GIT_B64=$(printf '%s' '<YOUR_GITHUB_PAT>' | base64 -w0)
oci vault secret create-base64 \
  --compartment-id <compartment_ocid> \
  --vault-id <vault_id_from_output> \
  --key-id <vault_key_id_from_output> \
  --secret-name github-pat-read \
  --secret-content-content "$GIT_B64"
```

3. **App `.env` Secret (`zerodha-agent-env`):**
```bash
ENV_B64=$(base64 -w0 .env)
oci vault secret create-base64 \
  --compartment-id <compartment_ocid> \
  --vault-id <vault_id_from_output> \
  --key-id <vault_key_id_from_output> \
  --secret-name zerodha-agent-env \
  --secret-content-content "$ENV_B64"
```

Copy the returned `ocid1.vaultsecret...` IDs into `tailscale_auth_key_secret_ocid`, `git_token_secret_ocid`, and `vault_secret_ocid` (along with `repo_url`) in `terraform.tfvars`.

### Updating Secrets in OCI Vault (`scripts/push_env_secret.py` & `scripts/push_tailscale_secret.py`)

Whenever you edit `.env` locally (for example, changing `REDIRECT_URL`), push a new `CURRENT` secret version to `zerodha-agent-env` using [`push_env_secret.py`](file:///c:/Users/sauku/VSCode/zerodha-trading-agent/scripts/push_env_secret.py):

```powershell
# 1. Validate `.env`, key names, and target Secret OCID without uploading
python scripts/push_env_secret.py --dry-run

# 2. Upload `.env` as the new CURRENT OCI Vault version and restart the VM agent
python scripts/push_env_secret.py --restart-vm
```

To rotate the reusable/new Tailscale auth key in `tailscale-auth-key` via [`push_tailscale_secret.py`](file:///c:/Users/sauku/VSCode/zerodha-trading-agent/scripts/push_tailscale_secret.py) (uses `tailscale_auth_key_secret_ocid` from `terraform.tfvars` with a masked prompt, `--stdin`, or `--key-file` so keys never enter shell history):

```powershell
# Masked prompt + upload to OCI Vault
python scripts/push_tailscale_secret.py

# Or read from a key file / dry-run / push and re-run join-tailscale.sh on VM
python scripts/push_tailscale_secret.py --key-file tailscale.key --dry-run
python scripts/push_tailscale_secret.py --rejoin-vm
```

`run-zerodha-agent.sh` and `join-tailscale.sh` fetch the `CURRENT` versions from OCI Vault on startup/boot, so `terraform.tfvars` does not need to change when rotating secret contents.

To pull the repo & build `.venv` manually on an existing VM (after updating `/etc/default/zerodha-agent`):

```bash
sudo -u ubuntu /usr/local/bin/sync-zerodha-repo.sh
```

`sync-zerodha-repo.sh` fetches `github-pat-read` via `InstancePrincipalsSecurityTokenSigner`, clones/pulls the repo via ephemeral `GIT_ASKPASS` (zero token written to `.git/config`), creates `/opt/zerodha-trading-agent/.venv`, and installs `requirements.txt` + `oci`.

## Zero-Paste Mobile & Laptop `/login` Over Tailscale Serve (Repeatable)

`cloud-init` creates swap, installs and joins Tailscale early via an ephemeral RAM-only `/run` authkey file (`tailscale up --auth-key=file:...`, so keys never appear in `/proc/cmdline` and SSH + `/var/log/cloud-init-output.log` are reachable even while Python dependencies finish installing), sets `CALLBACK_BIND_HOST=127.0.0.1` and `CALLBACK_BIND_PORT=8765` in `/etc/default/zerodha-agent`, and runs `tailscale serve --bg 8765` on every new VM.

1. **Once per Tailscale account (Admin Console → DNS):** Enable **MagicDNS** and **HTTPS Certificates**.
2. **Check your VM's private HTTPS URL:** Run `tailscale serve status` on the VM (`https://zerodha-agent.<your-tailnet>.ts.net`).
3. **Once in your Kite Developer App & `zerodha-agent-env` Vault secret:** Set `REDIRECT_URL=https://zerodha-agent.<your-tailnet>.ts.net`.
   - Whenever `/login`, the `08:50` IST reminder, or `TokenException` fires, `TelegramAuthController` spins up `127.0.0.1:8765` automatically so tapping the Telegram login link on your phone or laptop completes login with **zero copy-pasting** (while `/login <url>` remains a fallback).
   - *(Tip: if rebuilding a VM, remove the old offline `zerodha-agent` machine in Tailscale Admin Console first so the new VM keeps the exact `zerodha-agent.<tailnet>.ts.net` URL.)*

## Deploying Code Updates to the VM (Repeatable)

After pushing changes to GitHub (`develop`), update `/opt/zerodha-trading-agent` and restart the service in one command:

```bash
ssh ubuntu@zerodha-agent "sudo -u ubuntu /usr/local/bin/sync-zerodha-repo.sh && sudo systemctl restart zerodha-agent"
```

### Enabling the Flex Capacity Monitor on an Existing VM

Because `oci_core_instance_configuration.agent` preserves `metadata["user_data"]` across updates (`lifecycle { ignore_changes }`), apply the new IAM policy and install the timer on the live VM without rebuilding it:

```powershell
# 1. Apply the new OCI IAM policy (`zerodha-agent-capacity-monitor-policy`, zero VM downtime)
cd terraform\oci
terraform apply
```

```bash
# 2. Pull the monitor script and install/start zerodha-capacity-monitor.timer on the VM
ssh ubuntu@zerodha-agent "sudo -u ubuntu /usr/local/bin/sync-zerodha-repo.sh && sudo bash /opt/zerodha-trading-agent/scripts/install_capacity_monitor_vm.sh"

# 3. Optional: verify Telegram alert delivery and inspect timer logs
ssh ubuntu@zerodha-agent "sudo systemctl start zerodha-capacity-monitor.service && sudo journalctl -u zerodha-capacity-monitor.service -n 20 --no-pager"
```

## Post-Provision Setup on the VM (if `repo_url` was left blank)

```bash
ssh ubuntu@zerodha-agent
cd /opt/zerodha-trading-agent
git clone <your-repo-url> .
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt oci

# Enable 24/7 systemd service (pulls .env from OCI Vault if OCI_SECRET_OCID is set)
sudo systemctl enable --now zerodha-agent
sudo journalctl -u zerodha-agent -f
```
