output "instance_id" {
  description = "OCID of the provisioned Always Free compute instance."
  value       = module.compute.instance_id
}

output "public_ip" {
  description = "Ephemeral Always Free public IPv4 address of the compute instance."
  value       = module.compute.public_ip
}

output "availability_domain" {
  description = "Availability Domain where the instance was placed."
  value       = module.compute.availability_domain
}

output "instance_shape" {
  description = "Active Always Free instance shape."
  value       = module.compute.instance_shape
}

output "ssh_command" {
  description = "SSH command (requires your IP in ssh_allowed_cidrs or Tailscale SSH)."
  value       = "ssh ubuntu@${module.compute.public_ip}"
}

output "vault_id" {
  description = "OCID of the Always Free OCI Vault (for storing .env secrets)."
  value       = module.security.vault_id
}

output "vault_key_id" {
  description = "OCID of the SOFTWARE-protected Master Encryption Key in OCI Vault."
  value       = module.security.vault_key_id
}

output "dynamic_group_name" {
  description = "IAM Dynamic Group name granting Instance Principal access to the VM."
  value       = module.security.dynamic_group_name
}

output "backup_bucket_name" {
  description = "Always Free private OCI Object Storage bucket storing daily state/log backups."
  value       = module.backup.backup_bucket_name
}

output "backup_bucket_namespace" {
  description = "OCI Object Storage namespace for the backup bucket."
  value       = var.enable_backup_bucket ? data.oci_objectstorage_namespace.ns.namespace : null
}

output "notification_topic_id" {
  description = "OCID of the Always Free OCI Notifications topic for Monitoring alarms."
  value       = module.monitoring.notification_topic_id
}

output "budget_id" {
  description = "OCID of the OCI Monthly Budget Always Free cost guardrail."
  value       = module.monitoring.budget_id
}
