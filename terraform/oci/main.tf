locals {
  tenancy_ocid       = var.tenancy_ocid != "" ? var.tenancy_ocid : var.compartment_ocid
  backup_bucket_name = "${var.name_prefix}-state-backups"
}

data "oci_objectstorage_namespace" "ns" {
  compartment_id = var.compartment_ocid
}

# 1. Networking (Always Free VCN, IGW, Route Table, Security List, Public Subnet)
module "network" {
  source = "./modules/network"

  compartment_ocid  = var.compartment_ocid
  name_prefix       = var.name_prefix
  vcn_cidr          = var.vcn_cidr
  subnet_cidr       = var.subnet_cidr
  ssh_allowed_cidrs = var.ssh_allowed_cidrs
  install_tailscale = var.install_tailscale
  freeform_tags     = var.freeform_tags
}



# App-specific secrets stored in the shared cloud-infra Vault (free-infra-vault)
resource "oci_vault_secret" "tailscale_auth_key" {
  count          = var.vault_id != "" && var.kms_key_id != "" ? 1 : 0
  compartment_id = var.compartment_ocid
  vault_id       = var.vault_id
  key_id         = var.kms_key_id
  secret_name    = "${var.name_prefix}-tailscale-auth-key"
  description    = "Tailscale auth key for ${var.name_prefix} VM."
  freeform_tags  = var.freeform_tags

  secret_content {
    content_type = "BASE64"
    content      = base64encode("REPLACE_VIA_SCRIPT")
  }

  lifecycle {
    ignore_changes = [secret_content]
  }
}

resource "oci_vault_secret" "app_env" {
  count          = var.vault_id != "" && var.kms_key_id != "" ? 1 : 0
  compartment_id = var.compartment_ocid
  vault_id       = var.vault_id
  key_id         = var.kms_key_id
  secret_name    = "${var.name_prefix}-env"
  description    = "Application .env secrets for ${var.name_prefix} VM."
  freeform_tags  = var.freeform_tags

  secret_content {
    content_type = "BASE64"
    content      = base64encode("REPLACE_VIA_SCRIPT")
  }

  lifecycle {
    ignore_changes = [secret_content]
  }
}

# 3. Compute (Always Free Ubuntu VM + cloud-init bootstrap)
module "compute" {
  source = "./modules/compute"

  compartment_ocid                  = var.compartment_ocid
  name_prefix                       = var.name_prefix
  availability_domain_index         = var.availability_domain_index
  instance_shape                    = var.instance_shape
  arm_ocpus                         = var.arm_ocpus
  arm_memory_in_gbs                 = var.arm_memory_in_gbs
  boot_volume_size_in_gbs           = var.boot_volume_size_in_gbs
  ubuntu_version                    = var.ubuntu_version
  ssh_public_key                    = var.ssh_public_key
  subnet_id                         = module.network.public_subnet_id
  cloud_init_template_path          = "${path.module}/cloud-init.yaml.tftpl"
  app_dir                           = var.app_dir
  install_tailscale                 = var.install_tailscale
  tailscale_auth_key_secret_ocid    = var.tailscale_auth_key_secret_ocid != "" ? var.tailscale_auth_key_secret_ocid : try(oci_vault_secret.tailscale_auth_key[0].id, "")
  swap_size_gb                      = var.swap_size_gb
  git_token_secret_ocid             = var.git_token_secret_ocid
  vault_secret_ocid                 = var.vault_secret_ocid != "" ? var.vault_secret_ocid : try(oci_vault_secret.app_env[0].id, "")
  repo_url                          = var.repo_url
  repo_branch                       = var.repo_branch
  callback_bind_port                = var.callback_bind_port
  enable_tailscale_serve            = var.enable_tailscale_serve
  enable_backup_bucket              = var.enable_backup_bucket
  backup_bucket_name                = local.backup_bucket_name
  backup_bucket_namespace           = data.oci_objectstorage_namespace.ns.namespace
  enable_capacity_monitor           = var.enable_capacity_monitor
  capacity_monitor_shape            = var.capacity_monitor_shape
  capacity_monitor_ocpus            = var.capacity_monitor_ocpus
  capacity_monitor_memory_in_gbs    = var.capacity_monitor_memory_in_gbs
  capacity_monitor_sizes            = var.capacity_monitor_sizes
  capacity_monitor_include_micro    = var.capacity_monitor_include_micro
  capacity_monitor_interval_minutes = var.capacity_monitor_interval_minutes
  freeform_tags                     = var.freeform_tags
}

# 4. Object Storage Backups (Always Free 20 GB Pool + 30-Day Lifecycle Policy)
module "backup" {
  source = "./modules/backup"

  compartment_ocid        = var.compartment_ocid
  tenancy_ocid            = local.tenancy_ocid
  region                  = var.region
  name_prefix             = var.name_prefix
  enable_backup_bucket    = var.enable_backup_bucket
  enable_vault_secrets    = var.enable_vault_secrets
  backup_bucket_name      = local.backup_bucket_name
  backup_bucket_namespace = data.oci_objectstorage_namespace.ns.namespace
  backup_retention_days   = var.backup_retention_days
  dynamic_group_name      = "free-infra-vm-dg"
  freeform_tags           = var.freeform_tags
}


