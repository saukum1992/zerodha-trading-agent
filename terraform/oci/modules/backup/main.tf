# Always Free Private Object Storage Backup Bucket + 30-Day Lifecycle Policy + VM IAM Policy

resource "oci_objectstorage_bucket" "backups" {
  count          = var.enable_backup_bucket ? 1 : 0
  compartment_id = var.compartment_ocid
  namespace      = var.backup_bucket_namespace
  name           = var.backup_bucket_name
  access_type    = "NoPublicAccess"
  storage_tier   = "Standard"
  versioning     = "Disabled"
  freeform_tags  = var.freeform_tags
}

resource "oci_identity_policy" "objectstorage_lifecycle" {
  count          = var.enable_backup_bucket ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = "${var.name_prefix}-objectstorage-lifecycle-policy"
  description    = "Authorize OCI Object Storage service principal to enforce snapshot retention lifecycle policies."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow service objectstorage-${var.region} to manage object-family in compartment id ${var.compartment_ocid}",
  ]
}

resource "oci_objectstorage_object_lifecycle_policy" "backups_retention" {
  count     = var.enable_backup_bucket ? 1 : 0
  bucket    = oci_objectstorage_bucket.backups[0].name
  namespace = var.backup_bucket_namespace

  depends_on = [oci_identity_policy.objectstorage_lifecycle]

  rules {
    name        = "expire-old-snapshots"
    action      = "DELETE"
    is_enabled  = true
    time_amount = var.backup_retention_days
    time_unit   = "DAYS"
    target      = "objects"

    object_name_filter {
      inclusion_prefixes = ["snapshots/"]
    }
  }
}

resource "oci_identity_policy" "agent_backups" {
  count          = var.enable_vault_secrets && var.enable_backup_bucket ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = "${var.name_prefix}-backup-bucket-policy"
  description    = "Allow zerodha-agent VM dynamic group to upload/read state & logs without deleting snapshots."
  freeform_tags  = var.freeform_tags

  statements = [
    "Allow dynamic-group ${var.dynamic_group_name} to manage objects in tenancy where all {target.bucket.name='${var.backup_bucket_name}', any {request.permission='OBJECT_CREATE', request.permission='OBJECT_OVERWRITE', request.permission='OBJECT_READ', request.permission='OBJECT_INSPECT'}}",
  ]
}
