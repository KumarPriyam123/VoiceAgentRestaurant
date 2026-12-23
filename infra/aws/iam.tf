# One secret per service, holding that service's keys and nothing else. The values are
# written by scripts/aws-secrets.sh and never pass through Terraform or its state.
locals {
  with_secrets = { for name, s in local.services : name => s if length(s.secrets) > 0 }
  admin_secret = aws_db_instance.main.master_user_secret[0].secret_arn

  # What each execution role may read before its container starts.
  readable = merge(
    { for name in keys(local.with_secrets) : name => [aws_secretsmanager_secret.service[name].arn] },
    { migrate = [aws_secretsmanager_secret.service["core"].arn, aws_secretsmanager_secret.service["n8n"].arn, local.admin_secret] },
  )
}

resource "aws_secretsmanager_secret" "service" {
  for_each                = local.with_secrets
  name                    = "${var.name}/${each.key}"
  recovery_window_in_days = 7
}

data "aws_iam_policy_document" "ecs_tasks" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  for_each           = merge(local.services, { migrate = null })
  name               = "${var.name}-${each.key}-start"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  for_each   = aws_iam_role.execution
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "read_secrets" {
  for_each = toset(concat(keys(local.with_secrets), ["migrate"]))
  name     = "read-own-secrets"
  role     = aws_iam_role.execution[each.key].name
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = local.readable[each.key] }]
  })
}

# What a service may do in AWS while it runs. Only voice and n8n may do anything.
resource "aws_iam_role" "task" {
  for_each           = toset(["voice", "n8n"])
  name               = "${var.name}-${each.key}-run"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy" "voice" {
  name = "recordings-and-jobs"
  role = aws_iam_role.task["voice"].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${aws_s3_bucket.recordings.arn}/recordings/*"
      },
      {
        # Without this, S3 answers 403 instead of 404 for a recording that is not there.
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = aws_s3_bucket.recordings.arn
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = aws_sqs_queue.post_call.arn
      },
    ]
  })
}

resource "aws_iam_role_policy" "n8n" {
  name = "port-forward"
  role = aws_iam_role.task["n8n"].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"]
      Resource = "*"
    }]
  })
}
