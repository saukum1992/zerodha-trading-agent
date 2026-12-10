variable "compartment_ocid" {
  type = string
}

variable "tenancy_ocid" {
  type = string
}

variable "region" {
  type = string
}

variable "name_prefix" {
  type = string
}

variable "enable_backup_bucket" {
  type = bool
}

variable "enable_vault_secrets" {
  type = bool
}

variable "backup_bucket_name" {
  type = string
}

variable "backup_bucket_namespace" {
  type = string
}

variable "backup_retention_days" {
  type = number
}

variable "dynamic_group_name" {
  type    = string
  default = ""
}

variable "freeform_tags" {
  type = map(string)
}
