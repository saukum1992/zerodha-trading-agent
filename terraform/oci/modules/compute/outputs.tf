output "instance_id" {
  value = oci_core_instance.agent.id
}

output "public_ip" {
  value = oci_core_instance.agent.public_ip
}

output "availability_domain" {
  value = oci_core_instance.agent.availability_domain
}

output "instance_shape" {
  value = oci_core_instance.agent.shape
}
