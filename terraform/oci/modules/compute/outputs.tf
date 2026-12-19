output "instance_pool_id" {
  value = oci_core_instance_pool.agent.id
}

output "instance_id" {
  value = try(data.oci_core_instance.agent[0].id, null)
}

output "public_ip" {
  value = try(data.oci_core_instance.agent[0].public_ip, null)
}

output "availability_domain" {
  value = try(data.oci_core_instance.agent[0].availability_domain, null)
}

output "instance_shape" {
  value = try(data.oci_core_instance.agent[0].shape, null)
}
