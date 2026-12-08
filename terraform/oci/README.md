# OCI Always Free Terraform Stack (`terraform/oci`)

Provisions a **$0 Always Free** Ubuntu VM + VCN on Oracle Cloud Infrastructure (defaulting to Mumbai `ap-mumbai-1`) pre-bootstrapped for `zerodha-trading-agent` (`Asia/Kolkata` timezone, swapfile, Python venv tooling, optional Tailscale, and a `zerodha-agent.service` systemd unit).

## Always Free Guardrails Enforced
- **`instance_shape`**: Strictly restricted via `validation` to `VM.Standard.E2.1.Micro` (AMD 1 GB + 2 GB swapfile, default for reliable Mumbai capacity) or `VM.Standard.A1.Flex` (ARM).
- **`arm_ocpus` / `arm_memory_in_gbs`**: Capped at `2` OCPUs and `12` GB RAM (safe current Always Free limit).
- **`boot_volume_size_in_gbs`**: Capped between `50` and `200` GB (Always Free total storage quota).
- **Networking**: Uses 1 VCN, 1 Internet Gateway, 1 Public Subnet, and an **ephemeral** public IPv4 (all Always Free; does not allocate paid reserved IPs or load balancers).

## Usage

1. Configure OCI CLI authentication (`~/.oci/config`) or set `OCI_CLI_USER`, `OCI_CLI_FINGERPRINT`, `OCI_CLI_TENANCY`, `OCI_CLI_REGION`, `OCI_CLI_KEY_FILE`.
2. Copy `terraform.tfvars.example` to `terraform.tfvars` and fill in your tenancy OCID, SSH public key, and IP CIDR:

```powershell
cd terraform\oci
Copy-Item terraform.tfvars.example terraform.tfvars
terraform init
terraform plan
terraform apply
```

> **Tip for `Out of host capacity` on `VM.Standard.A1.Flex`:** Capacity for free ARM VMs in `ap-mumbai-1` can be temporarily full. Either rotate `availability_domain_index` (`0`, `1`, `2`), retry `terraform apply` periodically, or set `instance_shape = "VM.Standard.E2.1.Micro"` (1 GB AMD + 2 GB swapfile).

## Post-Provision Setup on the VM

```bash
ssh ubuntu@<public_ip>
# If you left tailscale_auth_key empty, bring Tailscale up with OCI-safe DNS & Tailscale SSH:
sudo tailscale up --accept-dns=false --ssh
# Once Tailscale SSH works, you can set ssh_allowed_cidrs = [] in terraform.tfvars to close public port 22.

cd /opt/zerodha-trading-agent
git clone <your-repo-url> .
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Copy your .env and config.toml from your laptop, then start the service:
sudo systemctl enable --now zerodha-agent
sudo journalctl -u zerodha-agent -f
```
