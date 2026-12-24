# Plans the whole stack against a pretend AWS: no account, no network, no cost.
#   scripts/infra-check.sh

mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["ap-south-1a", "ap-south-1b", "ap-south-1c"] }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_db_instance" {
    defaults = {
      arn                = "arn:aws:rds:ap-south-1:123456789012:db:orderbol"
      address            = "orderbol.example.ap-south-1.rds.amazonaws.com"
      master_user_secret = [{ secret_arn = "arn:aws:secretsmanager:ap-south-1:123456789012:secret:rds-admin", kms_key_id = "k", secret_status = "active" }]
    }
  }
  mock_resource "aws_acm_certificate" {
    defaults = {
      arn = "arn:aws:acm:ap-south-1:123456789012:certificate/a"
      domain_validation_options = [{
        domain_name          = "api.example.com", resource_record_name = "_a.api.example.com"
        resource_record_type = "CNAME", resource_record_value = "_b.acm-validations.aws"
      }]
    }
  }
  mock_resource "aws_acm_certificate_validation" {
    defaults = { certificate_arn = "arn:aws:acm:ap-south-1:123456789012:certificate/a" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock" }
  }
  mock_resource "aws_iam_openid_connect_provider" {
    defaults = { arn = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::orderbol-recordings-mock", bucket = "orderbol-recordings-mock" }
  }
  mock_resource "aws_sqs_queue" {
    defaults = {
      arn = "arn:aws:sqs:ap-south-1:123456789012:mock"
      url = "https://sqs.ap-south-1.amazonaws.com/123456789012/mock"
    }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:ap-south-1:123456789012:mock" }
  }
  mock_resource "aws_lb" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:ap-south-1:123456789012:loadbalancer/app/orderbol/1"
      arn_suffix = "app/orderbol/1", dns_name = "lb.example.com", zone_id = "Z1"
    }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-south-1:123456789012:listener/app/orderbol/1/2" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:ap-south-1:123456789012:targetgroup/orderbol/3"
      arn_suffix = "targetgroup/orderbol/3"
    }
  }
  mock_resource "aws_ecs_cluster" {
    defaults = { arn = "arn:aws:ecs:ap-south-1:123456789012:cluster/orderbol", id = "arn:aws:ecs:ap-south-1:123456789012:cluster/orderbol" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = {
      arn                  = "arn:aws:ecs:ap-south-1:123456789012:task-definition/mock:1"
      arn_without_revision = "arn:aws:ecs:ap-south-1:123456789012:task-definition/mock"
    }
  }
  mock_resource "aws_service_discovery_service" {
    defaults = { arn = "arn:aws:servicediscovery:ap-south-1:123456789012:service/srv-1" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:ap-south-1:123456789012:secret:mock" }
  }
}

variables {
  api_domain  = "api.example.com"
  web_origin  = "https://demo.example.com"
  alert_email = "owner@example.com"
}

run "running" {
  variables {
    paused = false
  }

  assert {
    condition     = !aws_db_instance.main.publicly_accessible && aws_db_instance.main.storage_encrypted
    error_message = "the database must be private and encrypted"
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.database.cidr_ipv4 == null && aws_vpc_security_group_ingress_rule.database.referenced_security_group_id == aws_security_group.tasks.id
    error_message = "only the services may reach the database"
  }
  assert {
    condition     = toset([for r in aws_vpc_security_group_ingress_rule.alb : r.from_port]) == toset([80, 443])
    error_message = "the internet reaches the load balancer on 80 and 443 only"
  }
  assert {
    condition     = alltrue([for r in aws_vpc_security_group_ingress_rule.tasks_from_alb : r.cidr_ipv4 == null])
    error_message = "no service is open to the internet, though its task has a public address"
  }
  assert {
    condition     = toset(keys(aws_ecs_service.service)) == toset(["agent", "core", "gateway", "mcp", "n8n", "redis", "voice"])
    error_message = "every service runs"
  }
  assert {
    condition = alltrue(flatten([
      for name, t in aws_ecs_task_definition.service : [
        for e in jsondecode(t.container_definitions)[0].environment : !contains(flatten([for s in local.services : s.secrets]), e.name)
      ]
    ]))
    error_message = "a secret is written into a task definition as a plain value"
  }
  assert {
    condition = alltrue(flatten([
      for name, t in aws_ecs_task_definition.service : [
        for s in jsondecode(t.container_definitions)[0].secrets : startswith(s.valueFrom, "arn:aws:secretsmanager:")
      ]
    ]))
    error_message = "secrets come from Secrets Manager"
  }
  assert {
    condition = alltrue([
      for name in ["gateway", "voice"] : contains(
        [for e in jsondecode(aws_ecs_task_definition.service[name].container_definitions)[0].environment : "${e.name}=${e.value}"],
        "DEMO_MODE=true"
      )
    ])
    error_message = "a stack that anyone can reach takes calls by invitation only"
  }
  assert {
    condition     = aws_lb.main[0].idle_timeout > 480
    error_message = "a call must not be cut off by the load balancer"
  }
  assert {
    condition     = one(aws_lb_listener_rule.internal[0].action).type == "fixed-response" && aws_lb_listener_rule.internal[0].priority < aws_lb_listener_rule.calls[0].priority
    error_message = "service-to-service routes must not be reachable from outside"
  }
  assert {
    condition     = one(aws_s3_bucket_lifecycle_configuration.recordings.rule).expiration[0].days == 30
    error_message = "recordings are deleted after RETENTION_DAYS"
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.recordings.restrict_public_buckets && aws_s3_bucket_public_access_block.recordings.block_public_policy
    error_message = "recordings are never public"
  }
  assert {
    condition     = aws_scheduler_schedule.stop_database.state == "DISABLED"
    error_message = "a running demo must keep its database"
  }
}

run "paused" {
  variables {
    paused = true
  }

  assert {
    condition     = length(aws_ecs_service.service) == 0 && length(aws_lb.main) == 0
    error_message = "nothing that is billed by the hour is left"
  }
  assert {
    condition     = aws_scheduler_schedule.stop_database.state == "ENABLED"
    error_message = "RDS starts by itself after seven days and has to be stopped again"
  }
}

run "secret_as_plain_setting_is_refused" {
  command = plan

  variables {
    paused   = true
    settings = { voice = { SARVAM_API_KEY = "oops" } }
  }

  expect_failures = [aws_ecs_task_definition.service["voice"]]
}

run "only_the_production_environment_of_this_repository_may_deploy" {
  variables {
    paused = true
  }

  assert {
    condition = one([
      for c in data.aws_iam_policy_document.github.statement[0].condition : c.values if c.variable == "token.actions.githubusercontent.com:sub"
    ]) == tolist(["repo:KumarPriyam123@207655150/VoiceAgentRestaurant@1488291924:environment:production"])
    error_message = "the role must name one repository and one environment"
  }
}
