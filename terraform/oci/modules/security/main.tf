# Always Free OCI Vault, SOFTWARE Master Key, Dynamic Group, and Least-Privilege IAM Policies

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

resource "oci_identity_dynamic_group" "agent" {
  count          = var.enable_vault_secrets ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = "${var.name_prefix}-vm-dg"
  description    = "Dynamic group authorizing VMs in the compartment to read shared OCI Vault secrets (e.g. github-pat-read)."
  matching_rule  = var.dynamic_group_matching_rule != "" ? var.dynamic_group_matching_rule : "All {instance.compartment.id = '${var.compartment_ocid}'}"
  freeform_tags  = var.freeform_tags
}

resource "oci_identity_policy" "agent_vault" {
  count          = var.enable_vault_secrets ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = "${var.name_prefix}-vault-read-policy"
  description    = "Allow zerodha-agent VM dynamic group to read OCI Vault secrets."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to read secret-family in tenancy",
  ]
}

resource "oci_identity_policy" "agent_capacity_monitor" {
  count          = var.enable_vault_secrets && var.enable_capacity_monitor ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = "${var.name_prefix}-capacity-monitor-policy"
  description    = "Allow zerodha-agent VM dynamic group to query OCI Compute Capacity Reports and Availability Domains."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to manage compute-capacity-reports in tenancy",
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to inspect instance-family in tenancy",
    "Allow dynamic-group ${oci_identity_dynamic_group.agent[0].name} to inspect compartments in tenancy",
  ]
}
