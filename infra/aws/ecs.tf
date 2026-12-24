locals {
  services = jsondecode(file("${path.module}/services.json"))
  built    = toset([for s in local.services : s.image if !strcontains(s.image, "/")])
  running  = var.paused ? {} : local.services

  # Reached through the load balancer; everything else only from inside.
  public_services = { for name in ["gateway", "voice"] : name => local.services[name].port }

  zone = "${var.name}.internal"
  url  = { for name, s in local.services : name => "http://${name}.${local.zone}:${s.port}" }

  redis_url = "redis://redis.${local.zone}:6379/0"

  # libpq and asyncpg both read these: the server must prove that it is our database.
  database_tls = {
    PGSSLMODE     = "verify-full"
    PGSSLROOTCERT = "/etc/ssl/certs/rds-ca.pem"
  }

  common = {
    APP_ENV        = "prod"
    LOG_LEVEL      = "INFO"
    RETENTION_DAYS = tostring(var.retention_days)
  }

  # Settings anyone may read. Secrets are named in services.json and live in Secrets Manager.
  plain = {
    gateway = merge(local.common, {
      CORE_URL          = local.url["core"]
      VOICE_URL         = local.url["voice"]
      REDIS_URL         = local.redis_url
      EVALS_RESULTS_DIR = "/app/evals/results"
      # This stack is reachable by anyone, so calls are by invitation (P14).
      DEMO_MODE             = "true"
      VOICE_ALLOWED_ORIGINS = var.web_origin
      TRUST_PROXY_HOPS      = "1" # the load balancer
    })
    core = merge(local.common, local.database_tls, {
      GATEWAY_URL                  = local.url["gateway"]
      REDIS_URL                    = local.redis_url
      OUTBOX_RELAY_ENABLED         = "true"
      EMBEDDING_PROVIDER           = "none"
      N8N_ORDER_STATUS_WEBHOOK_URL = "${local.url["n8n"]}/webhook/order-status-notify"
    })
    mcp = merge(local.common, {
      CORE_URL          = local.url["core"]
      MCP_ALLOWED_HOSTS = "mcp.${local.zone}:${local.services["mcp"].port}"
    })
    agent = merge(local.common, local.database_tls, {
      CORE_URL = local.url["core"]
      MCP_URL  = local.url["mcp"]
    })
    voice = merge(local.common, {
      AGENT_URL             = local.url["agent"]
      CORE_URL              = local.url["core"]
      MCP_URL               = local.url["mcp"]
      DEMO_MODE             = "true"
      VOICE_ALLOWED_ORIGINS = var.web_origin
      VOICE_RECORDINGS_DIR  = "/tmp/recordings"
      VOICE_MODEL_DIR       = "/app/models"
      RECORDINGS_BUCKET     = aws_s3_bucket.recordings.bucket
      POST_CALL_QUEUE_URL   = aws_sqs_queue.post_call.url
      AWS_DEFAULT_REGION    = var.region
    })
    n8n = {
      DB_TYPE                           = "postgresdb"
      DB_POSTGRESDB_HOST                = aws_db_instance.main.address
      DB_POSTGRESDB_PORT                = "5432"
      DB_POSTGRESDB_DATABASE            = "n8n"
      DB_POSTGRESDB_USER                = "n8n"
      DB_POSTGRESDB_SSL_ENABLED         = "true"
      DB_POSTGRESDB_SSL_CA_FILE         = "/etc/ssl/certs/rds-ca.pem"
      N8N_HOST                          = "localhost" # its page is only opened through a port forward
      N8N_PORT                          = tostring(local.services["n8n"].port)
      N8N_PROTOCOL                      = "http"
      N8N_SECURE_COOKIE                 = "false"
      N8N_DIAGNOSTICS_ENABLED           = "false"
      N8N_VERSION_NOTIFICATIONS_ENABLED = "false"
      N8N_BLOCK_ENV_ACCESS_IN_NODE      = "false"
      NODE_FUNCTION_ALLOW_BUILTIN       = "crypto"
      GENERIC_TIMEZONE                  = "Asia/Kolkata"
      TZ                                = "Asia/Kolkata"
      N8N_CORE_URL                      = local.url["core"]
      N8N_GATEWAY_URL                   = local.url["gateway"]
      N8N_VOICE_URL                     = local.url["voice"]
    }
    redis = {}
  }

  python_health = "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%d/healthz', timeout=2).status == 200 else 1)"
  node_health   = "fetch('http://127.0.0.1:%d/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"
  health = merge(
    { for n in ["core", "mcp", "agent", "voice"] : n => ["CMD", "python", "-c", format(local.python_health, local.services[n].port)] },
    { for n in ["gateway", "n8n"] : n => ["CMD", "node", "-e", format(local.node_health, local.services[n].port)] },
    { redis = ["CMD", "redis-cli", "ping"] },
  )
  command = {
    redis = ["redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "256mb", "--maxmemory-policy", "allkeys-lru"]
  }
}

resource "aws_ecr_repository" "service" {
  for_each             = local.built
  name                 = "${var.name}/${each.key}"
  image_tag_mutability = "IMMUTABLE_WITH_EXCLUSION"
  force_delete         = true

  # Tags are commits and never move, except the one that says what is running.
  image_tag_mutability_exclusion_filter {
    filter      = "live"
    filter_type = "WILDCARD"
  }

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "service" {
  for_each   = aws_ecr_repository.service
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the last five images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 5 }
      action       = { type = "expire" }
    }]
  })
}

resource "aws_ecs_cluster" "main" {
  name = var.name

  setting {
    name  = "containerInsights"
    value = "disabled" # billed per metric; the alarms use free ones
  }
}

resource "aws_cloudwatch_log_group" "service" {
  for_each          = merge(local.services, { migrate = null })
  name              = "/${var.name}/${each.key}"
  retention_in_days = 14
}

resource "aws_service_discovery_private_dns_namespace" "main" {
  name = local.zone
  vpc  = aws_vpc.main.id
}

resource "aws_service_discovery_service" "service" {
  for_each = local.services
  name     = each.key

  dns_config {
    namespace_id = aws_service_discovery_private_dns_namespace.main.id

    dns_records {
      type = "A"
      ttl  = 10
    }
  }
}

resource "aws_ecs_task_definition" "service" {
  for_each                 = local.services
  family                   = "${var.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution[each.key].arn
  task_role_arn            = try(aws_iam_role.task[each.key].arn, null)

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name         = each.key
    image        = strcontains(each.value.image, "/") ? each.value.image : "${aws_ecr_repository.service[each.value.image].repository_url}:live"
    command      = lookup(local.command, each.key, null)
    essential    = true
    portMappings = [{ containerPort = each.value.port, protocol = "tcp" }]
    stopTimeout  = 120

    environment = [
      for k, v in merge(local.plain[each.key], lookup(var.settings, each.key, {})) : { name = k, value = v }
    ]
    secrets = [
      for k in each.value.secrets : { name = k, valueFrom = "${aws_secretsmanager_secret.service[each.key].arn}:${k}::" }
    ]

    healthCheck = { command = local.health[each.key], interval = 15, timeout = 5, retries = 3, startPeriod = each.key == "n8n" ? 300 : 60 }

    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.service[each.key].name
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
      }
    }
  }])

  lifecycle {
    precondition {
      condition     = length(setintersection(keys(merge(local.plain[each.key], lookup(var.settings, each.key, {}))), each.value.secrets)) == 0
      error_message = "A setting that services.json lists as a secret must not be a plain value."
    }
  }
}

resource "aws_ecs_service" "service" {
  for_each                           = local.running
  name                               = each.key
  cluster                            = aws_ecs_cluster.main.id
  task_definition                    = aws_ecs_task_definition.service[each.key].arn
  launch_type                        = "FARGATE"
  desired_count                      = 1
  enable_execute_command             = each.key == "n8n" # its page, through a port forward
  deployment_minimum_healthy_percent = contains(["n8n", "redis"], each.key) ? 0 : 100
  deployment_maximum_percent         = contains(["n8n", "redis"], each.key) ? 100 : 200
  health_check_grace_period_seconds  = contains(keys(local.public_services), each.key) ? 90 : null

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = true # the way out without a NAT gateway; nothing may come in
  }

  service_registries {
    registry_arn = aws_service_discovery_service.service[each.key].arn
  }

  dynamic "load_balancer" {
    for_each = contains(keys(local.public_services), each.key) ? [each.value.port] : []
    content {
      target_group_arn = aws_lb_target_group.service[each.key].arn
      container_name   = each.key
      container_port   = load_balancer.value
    }
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  depends_on = [aws_lb_listener.https]
}

# One-off task, run by scripts/aws-up.sh and the deploy workflow before the services:
# makes the roles and databases, then the tables, then the demo menu.
resource "aws_ecs_task_definition" "migrate" {
  family                   = "${var.name}-migrate"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution["migrate"].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  container_definitions = jsonencode([{
    name      = "migrate"
    image     = "${aws_ecr_repository.service["core"].repository_url}:live"
    essential = true
    command   = ["sh", "-c", "python -m orderbol_core.provision && alembic -c /app/core/alembic.ini upgrade head && python -m orderbol_core.seed --file /app/core/seed/chulha.yaml"]

    environment = [for k, v in merge(local.common, local.database_tls, { EMBEDDING_PROVIDER = "none" }) : { name = k, value = v }]
    secrets = [
      { name = "DATABASE_URL", valueFrom = "${aws_secretsmanager_secret.service["core"].arn}:DATABASE_URL::" },
      { name = "N8N_DB_PASSWORD", valueFrom = "${aws_secretsmanager_secret.service["n8n"].arn}:DB_POSTGRESDB_PASSWORD::" },
      { name = "PROVISION_ADMIN_USER", valueFrom = "${local.admin_secret}:username::" },
      { name = "PROVISION_ADMIN_PASSWORD", valueFrom = "${local.admin_secret}:password::" },
    ]

    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.service["migrate"].name
        awslogs-region        = var.region
        awslogs-stream-prefix = "migrate"
      }
    }
  }])
}
