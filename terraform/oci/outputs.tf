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
  value       = module.compute.public_ip != null ? "ssh ubuntu@${module.compute.public_ip}" : null
}



output "backup_bucket_name" {
  description = "Always Free private OCI Object Storage bucket storing daily state/log backups."
  value       = module.backup.backup_bucket_name
}

output "backup_bucket_namespace" {
  description = "OCI Object Storage namespace for the backup bucket."
  value       = var.enable_backup_bucket ? data.oci_objectstorage_namespace.ns.namespace : null
}


