output "api_url" {
  value = "https://${var.api_domain}"
}

output "name_servers" {
  description = "Add these as NS records for the API's host name where the domain is managed."
  value       = aws_route53_zone.api.name_servers
}

output "deploy_role_arn" {
  description = "GitHub variable AWS_DEPLOY_ROLE_ARN of the production environment."
  value       = aws_iam_role.deploy.arn
}

output "recordings_bucket" {
  value = aws_s3_bucket.recordings.bucket
}

output "database_host" {
  value = aws_db_instance.main.address
}

output "secret_names" {
  value = { for name, s in aws_secretsmanager_secret.service : name => s.name }
}

output "running_services" {
  value = keys(aws_ecs_service.service)
}
