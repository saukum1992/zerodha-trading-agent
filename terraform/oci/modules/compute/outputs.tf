output "instance_pool_id" {
  value = oci_core_instance_pool.agent.id
}

output "instance_id" {
  value = data.oci_core_instance.agent.id
}

output "public_ip" {
  value = data.oci_core_instance.agent.public_ip
}

output "availability_domain" {
  value = data.oci_core_instance.agent.availability_domain
}

output "instance_shape" {
  value = data.oci_core_instance.agent.shape
}
