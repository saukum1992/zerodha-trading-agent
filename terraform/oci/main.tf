locals {
  is_flex_shape      = length(regexall("Flex", var.instance_shape)) > 0
  tenancy_ocid       = var.tenancy_ocid != "" ? var.tenancy_ocid : var.compartment_ocid
  backup_bucket_name = "${var.name_prefix}-state-backups"
}

data "oci_objectstorage_namespace" "ns" {
  compartment_id = var.compartment_ocid
}

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_ocid
}

data "oci_core_images" "ubuntu" {
  compartment_id           = var.compartment_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = var.ubuntu_version
  shape                    = var.instance_shape
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

# 1. Always Free Virtual Cloud Network (VCN)
resource "oci_core_vcn" "main" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = [var.vcn_cidr]
  display_name   = "${var.name_prefix}-vcn"
  dns_label      = "zagentvcn"
  freeform_tags  = var.freeform_tags
}

# 2. Always Free Internet Gateway (for outbound Kite/Telegram/NSE traffic)
resource "oci_core_internet_gateway" "igw" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name_prefix}-igw"
  enabled        = true
  freeform_tags  = var.freeform_tags
}

# 3. Route Table directing internet traffic through the IGW
resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name_prefix}-public-rt"
  freeform_tags  = var.freeform_tags

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.igw.id
  }
}

# 4. Security List: outbound allowed; inbound SSH only from explicitly allowed CIDRs
resource "oci_core_security_list" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name_prefix}-public-sl"
  freeform_tags  = var.freeform_tags

  egress_security_rules {
    destination      = "0.0.0.0/0"
    destination_type = "CIDR_BLOCK"
    protocol         = "all"
    stateless        = false
    description      = "Allow outbound API requests (Zerodha Kite, Telegram, NSE, yfinance)"
  }

  dynamic "ingress_security_rules" {
    for_each = toset(var.ssh_allowed_cidrs)
    content {
      protocol    = "6" # TCP
      source      = ingress_security_rules.value
      source_type = "CIDR_BLOCK"
      stateless   = false
      description = "SSH access from operator CIDR"

      tcp_options {
        min = 22
        max = 22
      }
    }
  }

  dynamic "ingress_security_rules" {
    for_each = var.install_tailscale ? [1] : []
    content {
      protocol    = "17" # UDP
      source      = "0.0.0.0/0"
      source_type = "CIDR_BLOCK"
      stateless   = true
      description = "Tailscale direct WireGuard peer-to-peer connections (UDP 41641)"

      udp_options {
        min = 41641
        max = 41641
      }
    }
  }
}

# 5. Public Subnet
resource "oci_core_subnet" "public" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.main.id
  cidr_block                 = var.subnet_cidr
  display_name               = "${var.name_prefix}-public-subnet"
  dns_label                  = "zagentpub"
  route_table_id             = oci_core_route_table.public.id
  security_list_ids          = [oci_core_security_list.public.id]
  prohibit_public_ip_on_vnic = false
  freeform_tags              = var.freeform_tags
}

# 6. Always Free Compute Instance (ephemeral public IPv4 is Always Free)
resource "oci_core_instance" "agent" {
  compartment_id = var.compartment_ocid
  availability_domain = data.oci_identity_availability_domains.ads.availability_domains[
    var.availability_domain_index % length(data.oci_identity_availability_domains.ads.availability_domains)
  ].name
  display_name                        = "${var.name_prefix}-vm"
  shape                               = var.instance_shape
  is_pv_encryption_in_transit_enabled = true
  freeform_tags                       = var.freeform_tags

  dynamic "shape_config" {
    for_each = local.is_flex_shape ? [1] : []
    content {
      ocpus         = var.arm_ocpus
      memory_in_gbs = var.arm_memory_in_gbs
    }
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  create_vnic_details {
    subnet_id              = oci_core_subnet.public.id
    assign_public_ip       = true
    skip_source_dest_check = false
    display_name           = "${var.name_prefix}-vnic"
    hostname_label         = "zerodha-agent"
  }

  metadata = {
    ssh_authorized_keys = trimspace(var.ssh_public_key)
    user_data = base64encode(replace(templatefile("${path.module}/cloud-init.yaml.tftpl", {
      app_dir                           = var.app_dir
      install_tailscale                 = var.install_tailscale
      tailscale_auth_key_secret_ocid    = var.tailscale_auth_key_secret_ocid
      swap_size_gb                      = var.swap_size_gb
      git_token_secret_ocid             = var.git_token_secret_ocid
      vault_secret_ocid                 = var.vault_secret_ocid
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
    }), "\r\n", "\n"))
  }

  # Prevent instance recreation when Canonical publishes newer base Ubuntu images
  lifecycle {
    ignore_changes = [
      source_details[0].source_id,
      metadata["user_data"],
    ]
  }
}

# 7. Always Free OCI Vault & SOFTWARE Master Key (0 cost; virtual private vaults & HSM keys avoided)
resource "oci_kms_vault" "agent" {
  count          = var.enable_vault_secrets ? 1 : 0
  compartment_id = var.compartment_ocid
  display_name   = "${var.name_prefix}-vault"
  vault_type     = "DEFAULT"
  freeform_tags  = var.freeform_tags
}

resource "oci_kms_key" "agent" {
  count               = var.enable_vault_secrets ? 1 : 0
  compartment_id      = var.compartment_ocid
  display_name        = "${var.name_prefix}-master-key"
  management_endpoint = oci_kms_vault.agent[0].management_endpoint
  protection_mode     = "SOFTWARE"
  freeform_tags       = var.freeform_tags

  key_shape {
    algorithm = "AES"
    length    = 32
  }
}

# 8. Instance Principal Dynamic Group + Least-Privilege IAM Policy to read Vault secrets
resource "oci_identity_dynamic_group" "agent" {
  count          = var.enable_vault_secrets ? 1 : 0
  compartment_id = local.tenancy_ocid
  name           = "${var.name_prefix}-vm-dg"
  description    = "Dynamic group authorizing VMs in the compartment to read shared OCI Vault secrets (e.g. github-pat-read)."
  matching_rule  = var.dynamic_group_matching_rule != "" ? var.dynamic_group_matching_rule : "All {instance.compartment.id = '${var.compartment_ocid}'}"
  freeform_tags  = var.freeform_tags
}

resource "oci_identity_policy" "agent_vault" {
  count          = var.enable_vault_secrets ? 1 : 0
  compartment_id = local.tenancy_ocid
  name           = "${var.name_prefix}-vault-read-policy"
  description    = "Allow zerodha-agent VM dynamic group to read OCI Vault secrets."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to read secret-family in tenancy",
  ]
}

resource "oci_identity_policy" "agent_capacity_monitor" {
  count          = var.enable_vault_secrets && var.enable_capacity_monitor ? 1 : 0
  compartment_id = local.tenancy_ocid
  name           = "${var.name_prefix}-capacity-monitor-policy"
  description    = "Allow zerodha-agent VM dynamic group to query OCI Compute Capacity Reports and Availability Domains."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to manage compute-capacity-reports in tenancy",
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to inspect instance-family in tenancy",
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to inspect compartments in tenancy",
  ]
}

# 9. Always Free Private Object Storage Bucket + Auto-Expire Lifecycle Policy (20 GB free pool)
resource "oci_objectstorage_bucket" "backups" {
  count          = var.enable_backup_bucket ? 1 : 0
  compartment_id = var.compartment_ocid
  namespace      = data.oci_objectstorage_namespace.ns.namespace
  name           = local.backup_bucket_name
  access_type    = "NoPublicAccess"
  storage_tier   = "Standard"
  versioning     = "Disabled"
  freeform_tags  = var.freeform_tags
}

resource "oci_identity_policy" "objectstorage_lifecycle" {
  count          = var.enable_backup_bucket ? 1 : 0
  compartment_id = local.tenancy_ocid
  name           = "${var.name_prefix}-objectstorage-lifecycle-policy"
  description    = "Authorize OCI Object Storage service principal to enforce snapshot retention lifecycle policies."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow service objectstorage-${var.region} to manage object-family in compartment id ${var.compartment_ocid}",
  ]
}

resource "oci_objectstorage_object_lifecycle_policy" "backups_retention" {
  count     = var.enable_backup_bucket ? 1 : 0
  bucket    = oci_objectstorage_bucket.backups[0].name
  namespace = data.oci_objectstorage_namespace.ns.namespace

  depends_on = [oci_identity_policy.objectstorage_lifecycle]

  rules {
    name        = "expire-old-snapshots"
    action      = "DELETE"
    is_enabled  = true
    time_amount = var.backup_retention_days
    time_unit   = "DAYS"
    target      = "objects"

    object_name_filter {
      inclusion_prefixes = ["snapshots/"]
    }
  }
}

resource "oci_identity_policy" "agent_backups" {
  count          = var.enable_vault_secrets && var.enable_backup_bucket ? 1 : 0
  compartment_id = local.tenancy_ocid
  name           = "${var.name_prefix}-backup-bucket-policy"
  description    = "Allow zerodha-agent VM dynamic group to upload/read state & logs without deleting snapshots."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to manage objects in tenancy where all {target.bucket.name='${local.backup_bucket_name}', any {request.permission='OBJECT_CREATE', request.permission='OBJECT_OVERWRITE', request.permission='OBJECT_READ', request.permission='OBJECT_INSPECT'}}",
  ]
}

# 10. Always Free OCI Notifications Topic + Optional Email Subscription + Monitoring Alarms
resource "oci_ons_notification_topic" "alerts" {
  count          = var.enable_monitoring_alerts ? 1 : 0
  compartment_id = var.compartment_ocid
  name           = "${var.name_prefix}-alerts"
  description    = "Always Free operational alerts (high CPU, high memory) for ${var.name_prefix}."
  freeform_tags  = var.freeform_tags
}

resource "oci_ons_subscription" "email" {
  count          = var.enable_monitoring_alerts && trimspace(var.alert_email) != "" ? 1 : 0
  compartment_id = var.compartment_ocid
  topic_id       = oci_ons_notification_topic.alerts[0].id
  protocol       = "EMAIL"
  endpoint       = trimspace(var.alert_email)
  freeform_tags  = var.freeform_tags
}

resource "oci_monitoring_alarm" "high_cpu" {
  count                 = var.enable_monitoring_alerts ? 1 : 0
  compartment_id        = var.compartment_ocid
  destinations          = [oci_ons_notification_topic.alerts[0].id]
  display_name          = "${var.name_prefix}-high-cpu"
  is_enabled            = true
  metric_compartment_id = var.compartment_ocid
  namespace             = "oci_computeagent"
  query                 = "CpuUtilization[5m]{resourceDisplayName = \"${var.name_prefix}-vm\"}.mean() > 90"
  severity              = "WARNING"
  pending_duration      = "PT5M"
  alarm_summary         = "OCI VM ${var.name_prefix}-vm CPU utilization > 90% for 5m."
  body                  = "CpuUtilization exceeded 90% (5m mean) on ${var.name_prefix}-vm. Check python / cloud-init load via Tailscale SSH or Telegram /log."
  message_format        = "ONS_OPTIMIZED"
  freeform_tags         = var.freeform_tags
}

resource "oci_monitoring_alarm" "high_memory" {
  count                 = var.enable_monitoring_alerts ? 1 : 0
  compartment_id        = var.compartment_ocid
  destinations          = [oci_ons_notification_topic.alerts[0].id]
  display_name          = "${var.name_prefix}-high-memory"
  is_enabled            = true
  metric_compartment_id = var.compartment_ocid
  namespace             = "oci_computeagent"
  query                 = "MemoryUtilization[5m]{resourceDisplayName = \"${var.name_prefix}-vm\"}.mean() > 92"
  severity              = "CRITICAL"
  pending_duration      = "PT5M"
  alarm_summary         = "OCI VM ${var.name_prefix}-vm memory utilization > 92% for 5m."
  body                  = "MemoryUtilization exceeded 92% (5m mean) on ${var.name_prefix}-vm. Verify swap and zerodha-agent memory usage."
  message_format        = "ONS_OPTIMIZED"
  freeform_tags         = var.freeform_tags
}

# 11. Free OCI Budget Cost Guardrail ($1 / ₹1 monthly threshold + Actual/Forecast email alerts when alert_email is set)
resource "oci_budget_budget" "cost_guard" {
  count          = var.enable_budget_alert ? 1 : 0
  amount         = var.monthly_budget_amount
  compartment_id = local.tenancy_ocid
  reset_period   = "MONTHLY"
  display_name   = "${var.name_prefix}-free-tier-guard"
  description    = "Always Free cost guardrail alerting immediately if any paid charge accrues."
  target_type    = "COMPARTMENT"
  targets        = [var.compartment_ocid]
  freeform_tags  = var.freeform_tags
}

resource "oci_budget_alert_rule" "actual_spend" {
  count          = var.enable_budget_alert && trimspace(var.alert_email) != "" ? 1 : 0
  budget_id      = oci_budget_budget.cost_guard[0].id
  threshold      = 50
  threshold_type = "PERCENTAGE"
  type           = "ACTUAL"
  recipients     = trimspace(var.alert_email)
  display_name   = "${var.name_prefix}-actual-spend-50pct"
  description    = "Alerts immediately when actual monthly spend reaches 50% of monthly_budget_amount."
  message        = "ALERT: OCI compartment spend reached 50% of your Always Free guardrail budget."
  freeform_tags  = var.freeform_tags
}

resource "oci_budget_alert_rule" "forecast_spend" {
  count          = var.enable_budget_alert && trimspace(var.alert_email) != "" ? 1 : 0
  budget_id      = oci_budget_budget.cost_guard[0].id
  threshold      = 100
  threshold_type = "PERCENTAGE"
  type           = "FORECAST"
  recipients     = trimspace(var.alert_email)
  display_name   = "${var.name_prefix}-forecast-spend-100pct"
  description    = "Alerts early when forecasted monthly spend exceeds 100% of monthly_budget_amount."
  message        = "NOTICE: OCI forecasted spend exceeds your Always Free guardrail budget."
  freeform_tags  = var.freeform_tags
}
