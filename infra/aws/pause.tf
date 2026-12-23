# RDS starts a stopped database again by itself after seven days. While the demo is
# paused, stop it once a day; stopping a stopped one is refused, and that is fine.

resource "aws_iam_role" "stop_database" {
  name = "${var.name}-stop-database"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "stop_database" {
  name = "stop"
  role = aws_iam_role.stop_database.name
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "rds:StopDBInstance", Resource = aws_db_instance.main.arn }]
  })
}

resource "aws_scheduler_schedule" "stop_database" {
  name                         = "${var.name}-stop-database"
  state                        = var.paused ? "ENABLED" : "DISABLED"
  schedule_expression          = "cron(0 3 * * ? *)"
  schedule_expression_timezone = "Asia/Kolkata"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = "arn:aws:scheduler:::aws-sdk:rds:stopDBInstance"
    role_arn = aws_iam_role.stop_database.arn
    input    = jsonencode({ DbInstanceIdentifier = aws_db_instance.main.identifier })

    retry_policy {
      maximum_retry_attempts = 0
    }
  }
}
