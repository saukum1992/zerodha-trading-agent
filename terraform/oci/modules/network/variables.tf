variable "compartment_ocid" {
  type = string
}

variable "name_prefix" {
  type = string
}

variable "vcn_cidr" {
  type = string
}

variable "subnet_cidr" {
  type = string
}

variable "ssh_allowed_cidrs" {
  type = list(string)
}

variable "install_tailscale" {
  type = bool
}

variable "freeform_tags" {
  type = map(string)
}
