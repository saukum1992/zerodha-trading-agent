# OCI Always Free Terraform Stack (`terraform/oci`)

Provisions a **$0 Always Free** Ubuntu VM, VCN, and OCI Vault + Instance Principal IAM stack on Oracle Cloud Infrastructure (defaulting to Mumbai `ap-mumbai-1`) pre-bootstrapped for `zerodha-trading-agent` (`Asia/Kolkata` timezone, 2 GB swapfile, Python venv tooling, optional Tailscale, optional auto-clone, and `zerodha-agent.service` systemd unit).

## Always Free Guardrails Enforced
- **`instance_shape`**: Strictly restricted via `validation` to `VM.Standard.E2.1.Micro` (AMD 1 GB + 2 GB swapfile, default for reliable Mumbai capacity) or `VM.Standard.A1.Flex` (ARM).
- **`arm_ocpus` / `arm_memory_in_gbs`**: Capped at `2` OCPUs and `12` GB RAM (safe current Always Free limit).
- **`boot_volume_size_in_gbs`**: Capped between `50` and `200` GB (Always Free total storage quota).
- **Networking**: Uses 1 VCN, 1 Internet Gateway, 1 Public Subnet, stateless `UDP 41641` for Tailscale, and an **ephemeral** public IPv4 (all Always Free; does not allocate paid reserved IPs or load balancers).
- **Secrets (`enable_vault_secrets = true`)**: Creates an Always Free `DEFAULT` OCI Vault, `SOFTWARE` Master Key (unlimited & \$0), a VM-scoped Dynamic Group (`instance.id`), and a least-privilege IAM policy (`read secret-family in tenancy`). Actual `.env` values stay **out** of `terraform.tfvars` and `terraform.tfstate`.

## Usage

1. Configure OCI CLI authentication (`~/.oci/config`).
2. Copy `terraform.tfvars.example` to `terraform.tfvars` and fill in your tenancy OCID, SSH public key, and optional Tailscale auth key:

```powershell
cd terraform\oci
Copy-Item terraform.tfvars.example terraform.tfvars
terraform init
terraform plan
terraform apply
```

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

To pull the repo & build `.venv` manually on an existing VM (after updating `/etc/default/zerodha-agent`):

```bash
sudo -u ubuntu /usr/local/bin/sync-zerodha-repo.sh
```

`sync-zerodha-repo.sh` fetches `github-pat-read` via `InstancePrincipalsSecurityTokenSigner`, clones/pulls the repo via ephemeral `GIT_ASKPASS` (zero token written to `.git/config`), creates `/opt/zerodha-trading-agent/.venv`, and installs `requirements.txt` + `oci`.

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
