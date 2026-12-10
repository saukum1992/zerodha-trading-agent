output "vault_id" {
  value = var.enable_vault_secrets ? oci_kms_vault.agent[0].id : null
}

output "vault_key_id" {
  value = var.enable_vault_secrets ? oci_kms_key.agent[0].id : null
}

output "dynamic_group_name" {
  value = var.enable_vault_secrets ? oci_identity_dynamic_group.agent[0].name : null
}
