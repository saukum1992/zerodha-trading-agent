locals {
  is_flex_shape = length(regexall("Flex", var.instance_shape)) > 0
  selected_ad = data.oci_identity_availability_domains.ads.availability_domains[
    var.availability_domain_index % length(data.oci_identity_availability_domains.ads.availability_domains)
  ].name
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

resource "oci_core_instance_configuration" "agent" {
  compartment_id = var.compartment_ocid
  display_name   = "${var.name_prefix}-instance-config"
  freeform_tags  = var.freeform_tags

  instance_details {
    instance_type = "compute"

    launch_details {
      compartment_id                      = var.compartment_ocid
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
        image_id                = data.oci_core_images.ubuntu.images[0].id
        boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
      }

      create_vnic_details {
        subnet_id              = var.subnet_id
        assign_public_ip       = true
        skip_source_dest_check = false
        display_name           = "${var.name_prefix}-vnic"
        hostname_label         = "zerodha-agent"
      }

      metadata = {
        ssh_authorized_keys = trimspace(var.ssh_public_key)
        user_data = base64encode(replace(templatefile(var.cloud_init_template_path, {
          app_dir                           = var.app_dir
          install_tailscale                 = var.install_tailscale
          tailscale_auth_key_secret_ocid    = var.tailscale_auth_key_secret_ocid
          swap_size_gb                      = var.swap_size_gb
          git_token_secret_ocid             = var.git_token_secret_ocid
          vault_secret_ocid                 = var.vault_secret_ocid
          repo_url                          = var.repo_url
          repo_branch                       = var.repo_branch
          callback_bind_port                = var.callback_bind_port
          enable_tailscale_serve            = var.enable_tailscale_serve
          enable_backup_bucket              = var.enable_backup_bucket
          backup_bucket_name                = var.backup_bucket_name
          backup_bucket_namespace           = var.backup_bucket_namespace
          enable_capacity_monitor           = var.enable_capacity_monitor
          capacity_monitor_shape            = var.capacity_monitor_shape
          capacity_monitor_ocpus            = var.capacity_monitor_ocpus
          capacity_monitor_memory_in_gbs    = var.capacity_monitor_memory_in_gbs
          capacity_monitor_sizes            = var.capacity_monitor_sizes
          capacity_monitor_include_micro    = var.capacity_monitor_include_micro
          capacity_monitor_interval_minutes = var.capacity_monitor_interval_minutes
        }), "\r\n", "\n"))
      }
    }
  }

  # Prevent instance configuration replacement when Canonical publishes newer base Ubuntu images
  lifecycle {
    create_before_destroy = true
    ignore_changes = [
      instance_details[0].launch_details[0].source_details[0].image_id,
      instance_details[0].launch_details[0].metadata["user_data"],
    ]
  }
}

resource "oci_core_instance_pool" "agent" {
  compartment_id            = var.compartment_ocid
  instance_configuration_id = oci_core_instance_configuration.agent.id
  size                      = 1
  display_name              = "${var.name_prefix}-pool"
  freeform_tags             = var.freeform_tags

  placement_configurations {
    availability_domain = local.selected_ad
    primary_subnet_id   = var.subnet_id
  }

  timeouts {
    create = "24h"
  }
}

data "oci_core_instance_pool_instances" "agent" {
  compartment_id   = var.compartment_ocid
  instance_pool_id = oci_core_instance_pool.agent.id
}

data "oci_core_instance" "agent" {
  count       = length(data.oci_core_instance_pool_instances.agent.instances) > 0 ? 1 : 0
  instance_id = data.oci_core_instance_pool_instances.agent.instances[0].id
}
