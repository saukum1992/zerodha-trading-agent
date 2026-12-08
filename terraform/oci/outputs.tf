output "instance_id" {
  description = "OCID of the provisioned Always Free compute instance."
  value       = oci_core_instance.agent.id
}

output "public_ip" {
  description = "Ephemeral Always Free public IPv4 address of the compute instance."
  value       = oci_core_instance.agent.public_ip
}

output "availability_domain" {
  description = "Availability Domain where the instance was placed."
  value       = oci_core_instance.agent.availability_domain
}

output "instance_shape" {
  description = "Active Always Free instance shape."
  value       = oci_core_instance.agent.shape
}

output "ssh_command" {
  description = "SSH command (requires your IP in ssh_allowed_cidrs or Tailscale SSH)."
  value       = "ssh ubuntu@${oci_core_instance.agent.public_ip}"
}

output "vault_id" {
  description = "OCID of the Always Free OCI Vault (for storing .env secrets)."
  value       = var.enable_vault_secrets ? oci_kms_vault.agent[0].id : null
}

output "vault_key_id" {
  description = "OCID of the SOFTWARE-protected Master Encryption Key in OCI Vault."
  value       = var.enable_vault_secrets ? oci_kms_key.agent[0].id : null
}

output "dynamic_group_name" {
  description = "IAM Dynamic Group name granting Instance Principal access to the VM."
  value       = var.enable_vault_secrets ? oci_identity_dynamic_group.agent[0].name : null
}

output "backup_bucket_name" {
  description = "Always Free private OCI Object Storage bucket storing daily state/log backups."
  value       = var.enable_backup_bucket ? oci_objectstorage_bucket.backups[0].name : null
}

output "backup_bucket_namespace" {
  description = "OCI Object Storage namespace for the backup bucket."
  value       = var.enable_backup_bucket ? data.oci_objectstorage_namespace.ns.namespace : null
}

output "notification_topic_id" {
  description = "OCID of the Always Free OCI Notifications topic for Monitoring alarms."
  value       = var.enable_monitoring_alerts ? oci_ons_notification_topic.alerts[0].id : null
}

output "budget_id" {
  description = "OCID of the OCI Monthly Budget Always Free cost guardrail."
  value       = var.enable_budget_alert ? oci_budget_budget.cost_guard[0].id : null
}
