variable "compartment_ocid" {
  type        = string
  description = "OCI Compartment OCID (usually your root tenancy OCID for Always Free setups)."

  validation {
    condition     = startswith(var.compartment_ocid, "ocid1.")
    error_message = "compartment_ocid must be a valid OCI OCID starting with 'ocid1.'."
  }
}

variable "region" {
  type        = string
  default     = "ap-mumbai-1"
  description = "OCI Home Region (must match your Always Free Home Region, e.g. ap-mumbai-1)."
}

variable "availability_domain_index" {
  type        = number
  default     = 0
  description = "Zero-based index into your region's Availability Domains (0, 1, 2). Rotate if A1.Flex hits capacity."

  validation {
    condition     = var.availability_domain_index >= 0 && floor(var.availability_domain_index) == var.availability_domain_index
    error_message = "availability_domain_index must be a non-negative integer."
  }
}

variable "name_prefix" {
  type        = string
  default     = "zerodha-agent"
  description = "Name prefix applied to VCN, subnet, security list, and compute instance."
}

variable "instance_shape" {
  type        = string
  default     = "VM.Standard.E2.1.Micro"
  description = "Strictly Always Free OCI compute shape: 'VM.Standard.E2.1.Micro' (AMD 1 GB, reliable Mumbai capacity) or 'VM.Standard.A1.Flex' (ARM, up to 2 OCPUs / 12 GB)."

  validation {
    condition     = contains(["VM.Standard.A1.Flex", "VM.Standard.E2.1.Micro"], var.instance_shape)
    error_message = "Only Always Free shapes are permitted: 'VM.Standard.A1.Flex' or 'VM.Standard.E2.1.Micro'."
  }
}

variable "arm_ocpus" {
  type        = number
  default     = 2
  description = "OCPUs for VM.Standard.A1.Flex (capped at 2 to stay within current Always Free limits)."

  validation {
    condition     = var.arm_ocpus >= 1 && var.arm_ocpus <= 2 && floor(var.arm_ocpus) == var.arm_ocpus
    error_message = "arm_ocpus must be 1 or 2 to guarantee $0 Always Free eligibility."
  }
}

variable "arm_memory_in_gbs" {
  type        = number
  default     = 12
  description = "RAM (GB) for VM.Standard.A1.Flex (capped at 12 GB to stay within current Always Free limits)."

  validation {
    condition     = var.arm_memory_in_gbs >= 1 && var.arm_memory_in_gbs <= 12 && floor(var.arm_memory_in_gbs) == var.arm_memory_in_gbs
    error_message = "arm_memory_in_gbs must be an integer between 1 and 12 to guarantee $0 Always Free eligibility."
  }
}

variable "boot_volume_size_in_gbs" {
  type        = number
  default     = 50
  description = "Boot volume size in GB (OCI minimum is 50 GB; Always Free allows up to 200 GB total across boot/block volumes)."

  validation {
    condition     = var.boot_volume_size_in_gbs >= 50 && var.boot_volume_size_in_gbs <= 200 && floor(var.boot_volume_size_in_gbs) == var.boot_volume_size_in_gbs
    error_message = "boot_volume_size_in_gbs must be between 50 and 200 GB to stay within Always Free storage limits."
  }
}

variable "ubuntu_version" {
  type        = string
  default     = "24.04"
  description = "Canonical Ubuntu LTS version for the boot image ('22.04' or '24.04')."

  validation {
    condition     = contains(["22.04", "24.04"], var.ubuntu_version)
    error_message = "ubuntu_version must be '22.04' or '24.04'."
  }
}

variable "ssh_public_key" {
  type        = string
  description = "OpenSSH public key string (e.g. contents of ~/.ssh/id_ed25519.pub) for the 'ubuntu' user."

  validation {
    condition     = length(trimspace(var.ssh_public_key)) > 20
    error_message = "ssh_public_key must be a valid non-empty OpenSSH public key."
  }
}

variable "ssh_allowed_cidrs" {
  type        = list(string)
  default     = []
  description = "CIDR blocks allowed inbound SSH (TCP/22). Leave empty if using Tailscale SSH exclusively, or set [\"YOUR_IP/32\"]."

  validation {
    condition     = alltrue([for c in var.ssh_allowed_cidrs : can(cidrhost(c, 0))])
    error_message = "Every entry in ssh_allowed_cidrs must be a valid CIDR block (e.g. \"103.93.196.36/32\"), or use [] for none."
  }
}

variable "vcn_cidr" {
  type        = string
  default     = "10.0.0.0/16"
  description = "CIDR block for the Always Free VCN."
}

variable "subnet_cidr" {
  type        = string
  default     = "10.0.1.0/24"
  description = "CIDR block for the public subnet inside the VCN."
}

variable "install_tailscale" {
  type        = bool
  default     = true
  description = "Install Tailscale via cloud-init and open stateless UDP/41641 for direct WireGuard connections."
}

variable "tailscale_auth_key_secret_ocid" {
  type        = string
  default     = ""
  description = "Optional OCID of an OCI Vault Secret (e.g. 'tailscale-auth-key') storing your Tailscale auth key so no plaintext key touches tfvars, tfstate, or user_data."
}

variable "swap_size_gb" {
  type        = number
  default     = 2
  description = "Swapfile size in GB created on first boot (especially helpful on 1 GB VM.Standard.E2.1.Micro)."

  validation {
    condition     = var.swap_size_gb >= 0 && var.swap_size_gb <= 8 && floor(var.swap_size_gb) == var.swap_size_gb
    error_message = "swap_size_gb must be an integer between 0 and 8."
  }
}

variable "app_dir" {
  type        = string
  default     = "/opt/zerodha-trading-agent"
  description = "Directory on the VM where the trading agent repository will live."
}

variable "freeform_tags" {
  type        = map(string)
  default     = { "project" = "zerodha-trading-agent", "tier" = "always-free" }
  description = "Optional freeform tags applied to all OCI resources."
}

variable "enable_vault_secrets" {
  type        = bool
  default     = true
  description = "Provision an Always Free OCI Vault (DEFAULT), SOFTWARE Master Key, Dynamic Group, and IAM Policy for secret-free VM auth."
}

variable "tenancy_ocid" {
  type        = string
  default     = ""
  description = "OCI Tenancy OCID for IAM Dynamic Group & Policy (defaults to compartment_ocid when deploying in root tenancy)."
}

variable "dynamic_group_matching_rule" {
  type        = string
  default     = ""
  description = "Optional OCI Dynamic Group matching rule. Defaults to all instances in compartment_ocid so multiple VMs can share the generic Git token secret."
}

variable "git_token_secret_ocid" {
  type        = string
  default     = ""
  description = "Optional OCID of a shared OCI Vault Secret (e.g. 'github-pat-read') storing your read-only GitHub PAT for cloning/pulling private repos across VMs."
}

variable "vault_secret_ocid" {
  type        = string
  default     = ""
  description = "Optional OCID of an OCI Vault Secret containing .env key=value lines (created outside Terraform so secrets stay out of tfstate)."
}

variable "kite_password_secret_ocid" {
  type        = string
  default     = ""
  description = "Optional OCID of the cloud-infra OCI Vault Secret (free-zerodha-kite-password) storing Zerodha password for /login_cli."
}

variable "repo_url" {
  type        = string
  default     = ""
  description = "Optional Git repository URL to clone automatically on first boot into app_dir."
}

variable "repo_branch" {
  type        = string
  default     = "develop"
  description = "Git branch to checkout when repo_url is set."
}

variable "callback_bind_port" {
  type        = number
  default     = 8765
  description = "Local port for Zerodha OAuth callback behind Tailscale Serve HTTPS (0 disables)."

  validation {
    condition     = var.callback_bind_port >= 0 && var.callback_bind_port <= 65535 && floor(var.callback_bind_port) == var.callback_bind_port
    error_message = "callback_bind_port must be an integer between 0 and 65535."
  }
}

variable "enable_tailscale_serve" {
  type        = bool
  default     = true
  description = "Run `tailscale serve --bg <callback_bind_port>` on boot so https://<node>.<tailnet>.ts.net forwards privately to the VM's OAuth callback port."
}

variable "enable_backup_bucket" {
  type        = bool
  default     = true
  description = "Provision an Always Free private OCI Object Storage bucket + 30-day lifecycle policy for daily state/log backups (20 GB free pool)."
}

variable "backup_retention_days" {
  type        = number
  default     = 30
  description = "Number of days to retain dated daily snapshots under snapshots/ in Object Storage before auto-deletion."

  validation {
    condition     = var.backup_retention_days >= 1 && var.backup_retention_days <= 365 && floor(var.backup_retention_days) == var.backup_retention_days
    error_message = "backup_retention_days must be an integer between 1 and 365."
  }
}

variable "enable_monitoring_alerts" {
  type        = bool
  default     = true
  description = "Provision Always Free OCI Notifications topic and Compute Monitoring alarms (CPU > 90%, Memory > 90%)."
}

variable "alert_email" {
  type        = string
  default     = ""
  description = "Optional email address for Always Free OCI Monitoring alarms and Budget spend alerts."
}

variable "enable_budget_alert" {
  type        = bool
  default     = true
  description = "Provision a free OCI Monthly Budget guard (alerts via alert_email if spend ever becomes non-zero)."
}

variable "monthly_budget_amount" {
  type        = number
  default     = 1
  description = "Monthly budget threshold in tenancy billing currency (e.g., 1 = $1 or ₹1 guardrail)."

  validation {
    condition     = var.monthly_budget_amount >= 1
    error_message = "monthly_budget_amount must be at least 1."
  }
}

variable "enable_capacity_monitor" {
  type        = bool
  default     = true
  description = "Authorize the VM Instance Principal to query OCI compute capacity reports and run the Flex capacity Telegram monitor timer."
}

variable "capacity_monitor_shape" {
  type        = string
  default     = "VM.Standard.A1.Flex"
  description = "Target OCI compute shape monitored for Always Free host capacity."
}

variable "capacity_monitor_ocpus" {
  type        = number
  default     = 2
  description = "Target OCPU count checked by the OCI Flex capacity monitor."

  validation {
    condition     = var.capacity_monitor_ocpus >= 1
    error_message = "capacity_monitor_ocpus must be at least 1."
  }
}

variable "capacity_monitor_memory_in_gbs" {
  type        = number
  default     = 12
  description = "Target RAM (GB) checked by the OCI Flex capacity monitor."

  validation {
    condition     = var.capacity_monitor_memory_in_gbs >= 1
    error_message = "capacity_monitor_memory_in_gbs must be at least 1."
  }
}

variable "capacity_monitor_sizes" {
  type        = string
  default     = "2x12,2x8,1x6,1x4"
  description = "Comma-separated Flex sizes (<ocpus>x<memory_gb>) checked in a single batched OCI report per AD."
}

variable "capacity_monitor_include_micro" {
  type        = bool
  default     = true
  description = "Also probe Always Free VM.Standard.E2.1.Micro alongside Flex sizes in the batched capacity report."
}

variable "capacity_monitor_interval_minutes" {
  type        = number
  default     = 5
  description = "Polling interval in minutes for zerodha-capacity-monitor.timer."

  validation {
    condition     = var.capacity_monitor_interval_minutes >= 1 && var.capacity_monitor_interval_minutes <= 60 && floor(var.capacity_monitor_interval_minutes) == var.capacity_monitor_interval_minutes
    error_message = "capacity_monitor_interval_minutes must be an integer between 1 and 60."
  }
}

variable "vault_id" {
  type        = string
  default     = ""
  description = "Shared OCI Vault OCID from cloud-infra (free-infra-vault)."
}

variable "kms_key_id" {
  type        = string
  default     = ""
  description = "Shared OCI KMS Master Key OCID from cloud-infra (free-infra-master-key)."
}
