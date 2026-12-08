locals {
  is_flex_shape = length(regexall("Flex", var.instance_shape)) > 0
}

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_ocid
}

data "oci_core_images" "ubuntu" {
  compartment_id           = var.compartment_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = var.ubuntu_version
  shape                    = var.instance_shape
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

# 1. Always Free Virtual Cloud Network (VCN)
resource "oci_core_vcn" "main" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = [var.vcn_cidr]
  display_name   = "${var.name_prefix}-vcn"
  dns_label      = "zagentvcn"
  freeform_tags  = var.freeform_tags
}

# 2. Always Free Internet Gateway (for outbound Kite/Telegram/NSE traffic)
resource "oci_core_internet_gateway" "igw" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name_prefix}-igw"
  enabled        = true
  freeform_tags  = var.freeform_tags
}

# 3. Route Table directing internet traffic through the IGW
resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name_prefix}-public-rt"
  freeform_tags  = var.freeform_tags

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.igw.id
  }
}

# 4. Security List: outbound allowed; inbound SSH only from explicitly allowed CIDRs
resource "oci_core_security_list" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name_prefix}-public-sl"
  freeform_tags  = var.freeform_tags

  egress_security_rules {
    destination      = "0.0.0.0/0"
    destination_type = "CIDR_BLOCK"
    protocol         = "all"
    stateless        = false
    description      = "Allow outbound API requests (Zerodha Kite, Telegram, NSE, yfinance)"
  }

  dynamic "ingress_security_rules" {
    for_each = toset(var.ssh_allowed_cidrs)
    content {
      protocol    = "6" # TCP
      source      = ingress_security_rules.value
      source_type = "CIDR_BLOCK"
      stateless   = false
      description = "SSH access from operator CIDR"

      tcp_options {
        min = 22
        max = 22
      }
    }
  }

  dynamic "ingress_security_rules" {
    for_each = var.install_tailscale ? [1] : []
    content {
      protocol    = "17" # UDP
      source      = "0.0.0.0/0"
      source_type = "CIDR_BLOCK"
      stateless   = true
      description = "Tailscale direct WireGuard peer-to-peer connections (UDP 41641)"

      udp_options {
        min = 41641
        max = 41641
      }
    }
  }
}

# 5. Public Subnet
resource "oci_core_subnet" "public" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.main.id
  cidr_block                 = var.subnet_cidr
  display_name               = "${var.name_prefix}-public-subnet"
  dns_label                  = "zagentpub"
  route_table_id             = oci_core_route_table.public.id
  security_list_ids          = [oci_core_security_list.public.id]
  prohibit_public_ip_on_vnic = false
  freeform_tags              = var.freeform_tags
}

# 6. Always Free Compute Instance (ephemeral public IPv4 is Always Free)
resource "oci_core_instance" "agent" {
  compartment_id = var.compartment_ocid
  availability_domain = data.oci_identity_availability_domains.ads.availability_domains[
    var.availability_domain_index % length(data.oci_identity_availability_domains.ads.availability_domains)
  ].name
  display_name                        = "${var.name_prefix}-vm"
  shape                               = var.instance_shape
  is_pv_encryption_in_transit_enabled = true
  freeform_tags                       = var.freeform_tags

  dynamic "shape_config" {
    for_each = local.is_flex_shape ? [1] : []
    content {
      ocpus         = var.arm_ocpus
      memory_in_gbs = var.arm_memory_in_gbs
    }
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  create_vnic_details {
    subnet_id              = oci_core_subnet.public.id
    assign_public_ip       = true
    skip_source_dest_check = false
    display_name           = "${var.name_prefix}-vnic"
    hostname_label         = "zerodha-agent"
  }

  metadata = {
    ssh_authorized_keys = trimspace(var.ssh_public_key)
    user_data = base64encode(replace(templatefile("${path.module}/cloud-init.yaml.tftpl", {
      app_dir            = var.app_dir
      install_tailscale  = var.install_tailscale
      tailscale_auth_key = var.tailscale_auth_key
      swap_size_gb       = var.swap_size_gb
    }), "\r\n", "\n"))
  }

  # Prevent instance recreation when Canonical publishes newer base Ubuntu images
  lifecycle {
    ignore_changes = [
      source_details[0].source_id,
      metadata["user_data"],
    ]
  }
}
