output "backup_bucket_name" {
  value = var.enable_backup_bucket ? oci_objectstorage_bucket.backups[0].name : null
}
