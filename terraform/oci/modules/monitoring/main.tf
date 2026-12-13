# Always Free OCI Notifications, Compute Monitoring Alarms, and Free Monthly Budget Guardrail

resource "oci_ons_notification_topic" "alerts" {
  count          = var.enable_monitoring_alerts ? 1 : 0
  compartment_id = var.compartment_ocid
  name           = "${var.name_prefix}-alerts"
  description    = "Always Free operational alerts (high CPU, high memory) for ${var.name_prefix}."
  freeform_tags  = var.freeform_tags
}

resource "oci_ons_subscription" "email" {
  count          = var.enable_monitoring_alerts && trimspace(var.alert_email) != "" ? 1 : 0
  compartment_id = var.compartment_ocid
  topic_id       = oci_ons_notification_topic.alerts[0].id
  protocol       = "EMAIL"
  endpoint       = trimspace(var.alert_email)
  freeform_tags  = var.freeform_tags
}

resource "oci_monitoring_alarm" "high_cpu" {
  count                 = var.enable_monitoring_alerts ? 1 : 0
  compartment_id        = var.compartment_ocid
  destinations          = [oci_ons_notification_topic.alerts[0].id]
  display_name          = "${var.name_prefix}-high-cpu"
  is_enabled            = true
  metric_compartment_id = var.compartment_ocid
  namespace             = "oci_computeagent"
  query                 = "CpuUtilization[5m]{resourceDisplayName = \"${var.name_prefix}-vm\"}.mean() > 90"
  severity              = "WARNING"
  pending_duration      = "PT5M"
  alarm_summary         = "OCI VM ${var.name_prefix}-vm CPU utilization > 90% for 5m."
  body                  = "CpuUtilization exceeded 90% (5m mean) on ${var.name_prefix}-vm. Check python / cloud-init load via Tailscale SSH or Telegram /log."
  message_format        = "ONS_OPTIMIZED"
  freeform_tags         = var.freeform_tags
}

resource "oci_monitoring_alarm" "high_memory" {
  count                 = var.enable_monitoring_alerts ? 1 : 0
  compartment_id        = var.compartment_ocid
  destinations          = [oci_ons_notification_topic.alerts[0].id]
  display_name          = "${var.name_prefix}-high-memory"
  is_enabled            = true
  metric_compartment_id = var.compartment_ocid
  namespace             = "oci_computeagent"
  query                 = "MemoryUtilization[5m]{resourceDisplayName = \"${var.name_prefix}-vm\"}.mean() > 92"
  severity              = "CRITICAL"
  pending_duration      = "PT5M"
  alarm_summary         = "OCI VM ${var.name_prefix}-vm memory utilization > 92% for 5m."
  body                  = "MemoryUtilization exceeded 92% (5m mean) on ${var.name_prefix}-vm. Verify swap and zerodha-agent memory usage."
  message_format        = "ONS_OPTIMIZED"
  freeform_tags         = var.freeform_tags
}

resource "oci_budget_budget" "cost_guard" {
  count          = var.enable_budget_alert ? 1 : 0
  amount         = var.monthly_budget_amount
  compartment_id = var.tenancy_ocid
  reset_period   = "MONTHLY"
  display_name   = "${var.name_prefix}-free-tier-guard"
  description    = "Always Free cost guardrail alerting immediately if any paid charge accrues."
  target_type    = "COMPARTMENT"
  targets        = [var.compartment_ocid]
  freeform_tags  = var.freeform_tags
}

resource "oci_budget_alert_rule" "actual_spend" {
  count          = var.enable_budget_alert && trimspace(var.alert_email) != "" ? 1 : 0
  budget_id      = oci_budget_budget.cost_guard[0].id
  threshold      = 50
  threshold_type = "PERCENTAGE"
  type           = "ACTUAL"
  recipients     = trimspace(var.alert_email)
  display_name   = "${var.name_prefix}-actual-spend-50pct"
  description    = "Alerts immediately when actual monthly spend reaches 50% of monthly_budget_amount."
  message        = "ALERT: OCI compartment spend reached 50% of your Always Free guardrail budget."
  freeform_tags  = var.freeform_tags
}

resource "oci_budget_alert_rule" "forecast_spend" {
  count          = var.enable_budget_alert && trimspace(var.alert_email) != "" ? 1 : 0
  budget_id      = oci_budget_budget.cost_guard[0].id
  threshold      = 100
  threshold_type = "PERCENTAGE"
  type           = "FORECAST"
  recipients     = trimspace(var.alert_email)
  display_name   = "${var.name_prefix}-forecast-spend-100pct"
  description    = "Alerts early when forecasted monthly spend exceeds 100% of monthly_budget_amount."
  message        = "NOTICE: OCI forecasted spend exceeds your Always Free guardrail budget."
  freeform_tags  = var.freeform_tags
}

resource "oci_limits_quota" "always_free_compute_guard" {
  count          = var.enable_budget_alert ? 1 : 0
  compartment_id = var.compartment_ocid
  description    = "Prevent accidental launch of paid compute shapes (allows Always Free E2.1.Micro and A1.Flex)."
  name           = "${var.name_prefix}-always-free-compute-guard"
  statements = [
    "zero compute-core quotas in tenancy",
    "unset compute-core quota 'standard-e2-micro-core-count' in tenancy",
    "set compute-core quota 'standard-a1-core-count' to 2 in tenancy",
    "set compute-core quota 'standard-a1-core-regional-count' to 2 in tenancy",
  ]
  freeform_tags = var.freeform_tags
}
