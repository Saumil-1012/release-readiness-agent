# Email alert when the account's monthly spend passes 50% / 100% of the limit, or is forecast to.
# Account-wide on purpose: a tag filter only works after the tag is activated in Billing,
# and this is a demo account, so all of its cost is this project's cost.
resource "aws_budgets_budget" "project" {
  count        = var.budget_email != "" ? 1 : 0
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = [["ACTUAL", 50], ["ACTUAL", 100], ["FORECASTED", 100]]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value[1]
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value[0]
      subscriber_email_addresses = [var.budget_email]
    }
  }
}
