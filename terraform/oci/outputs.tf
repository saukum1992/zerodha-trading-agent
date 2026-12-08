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
