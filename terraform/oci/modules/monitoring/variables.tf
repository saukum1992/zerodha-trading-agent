variable "compartment_ocid" {
  type = string
}

variable "tenancy_ocid" {
  type = string
}

variable "name_prefix" {
  type = string
}

variable "enable_monitoring_alerts" {
  type = bool
}

variable "alert_email" {
  type = string
}

variable "enable_budget_alert" {
  type = bool
}

variable "monthly_budget_amount" {
  type = number
}

variable "freeform_tags" {
  type = map(string)
}
