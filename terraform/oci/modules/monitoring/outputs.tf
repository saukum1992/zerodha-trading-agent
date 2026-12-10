output "notification_topic_id" {
  value = var.enable_monitoring_alerts ? oci_ons_notification_topic.alerts[0].id : null
}

output "budget_id" {
  value = var.enable_budget_alert ? oci_budget_budget.cost_guard[0].id : null
}
