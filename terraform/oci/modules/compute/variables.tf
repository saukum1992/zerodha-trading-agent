variable "compartment_ocid" {
  type = string
}

variable "name_prefix" {
  type = string
}

variable "availability_domain_index" {
  type = number
}

variable "instance_shape" {
  type = string
}

variable "arm_ocpus" {
  type = number
}

variable "arm_memory_in_gbs" {
  type = number
}

variable "boot_volume_size_in_gbs" {
  type = number
}

variable "ubuntu_version" {
  type = string
}

variable "ssh_public_key" {
  type = string
}

variable "subnet_id" {
  type = string
}

variable "cloud_init_template_path" {
  type = string
}

variable "app_dir" {
  type = string
}

variable "install_tailscale" {
  type = bool
}

variable "tailscale_auth_key_secret_ocid" {
  type = string
}

variable "swap_size_gb" {
  type = number
}

variable "git_token_secret_ocid" {
  type = string
}

variable "vault_secret_ocid" {
  type = string
}

variable "kite_password_secret_ocid" {
  type    = string
  default = ""
}

variable "repo_url" {
  type = string
}

variable "repo_branch" {
  type = string
}

variable "callback_bind_port" {
  type = number
}

variable "enable_tailscale_serve" {
  type = bool
}

variable "enable_backup_bucket" {
  type = bool
}

variable "backup_bucket_name" {
  type = string
}

variable "backup_bucket_namespace" {
  type = string
}

variable "enable_capacity_monitor" {
  type = bool
}

variable "capacity_monitor_shape" {
  type = string
}

variable "capacity_monitor_ocpus" {
  type = number
}

variable "capacity_monitor_memory_in_gbs" {
  type = number
}

variable "capacity_monitor_sizes" {
  type = string
}

variable "capacity_monitor_include_micro" {
  type = bool
}

variable "capacity_monitor_interval_minutes" {
  type = number
}

variable "freeform_tags" {
  type = map(string)
}
