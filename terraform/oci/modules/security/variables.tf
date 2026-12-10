variable "compartment_ocid" {
  type = string
}

variable "tenancy_ocid" {
  type = string
}

variable "name_prefix" {
  type = string
}

variable "enable_vault_secrets" {
  type = bool
}

variable "enable_capacity_monitor" {
  type = bool
}

variable "dynamic_group_matching_rule" {
  type = string
}

variable "freeform_tags" {
  type = map(string)
}
