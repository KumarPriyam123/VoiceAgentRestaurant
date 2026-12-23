resource "aws_sns_topic" "alarms" {
  name = "${var.name}-alarms"
}

resource "aws_sns_topic_subscription" "owner" {
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# Whole account, so that something started by hand counts too.
resource "aws_budgets_budget" "monthly" {
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"

  dynamic "notification" {
    for_each = [
      { type = "ACTUAL", percent = 50 },
      { type = "ACTUAL", percent = 100 },
      { type = "FORECASTED", percent = 100 },
    ]
    content {
      notification_type          = notification.value.type
      threshold                  = notification.value.percent
      threshold_type             = "PERCENTAGE"
      comparison_operator        = "GREATER_THAN"
      subscriber_email_addresses = [var.alert_email]
    }
  }
}

locals {
  alarms = merge(
    {
      failed-jobs = {
        about     = "A job after a call failed four times and was set aside"
        namespace = "AWS/SQS", metric = "ApproximateNumberOfMessagesVisible", statistic = "Maximum"
        above     = 0, dimensions = { QueueName = aws_sqs_queue.post_call_failed.name }
      }
      database-connections = {
        about     = "The database is running out of connections"
        namespace = "AWS/RDS", metric = "DatabaseConnections", statistic = "Maximum"
        above     = 60, dimensions = { DBInstanceIdentifier = aws_db_instance.main.identifier }
      }
    },
    var.paused ? {} : {
      server-errors = {
        about     = "Guests or staff are getting errors"
        namespace = "AWS/ApplicationELB", metric = "HTTPCode_Target_5XX_Count", statistic = "Sum"
        above     = 5, dimensions = { LoadBalancer = aws_lb.main[0].arn_suffix }
      }
    },
    var.paused ? {} : {
      for name in keys(local.public_services) : "${name}-unhealthy" => {
        about     = "${name} is not answering its health check"
        namespace = "AWS/ApplicationELB", metric = "UnHealthyHostCount", statistic = "Maximum"
        above     = 0
        dimensions = {
          LoadBalancer = aws_lb.main[0].arn_suffix
          TargetGroup  = aws_lb_target_group.service[name].arn_suffix
        }
      }
    },
  )
}

resource "aws_cloudwatch_metric_alarm" "alarm" {
  for_each            = local.alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = each.value.about
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  statistic           = each.value.statistic
  dimensions          = each.value.dimensions
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value.above
  period              = 300
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "disk" {
  alarm_name          = "${var.name}-database-disk"
  alarm_description   = "Less than 2 GB left on the database's disk"
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  statistic           = "Minimum"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.main.identifier }
  comparison_operator = "LessThanThreshold"
  threshold           = 2000000000
  period              = 300
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
