resource "aws_route53_zone" "api" {
  name = var.api_domain
}

resource "aws_acm_certificate" "api" {
  domain_name       = var.api_domain
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "certificate" {
  for_each = { (var.api_domain) = one(aws_acm_certificate.api.domain_validation_options) }
  zone_id  = aws_route53_zone.api.zone_id
  name     = each.value.resource_record_name
  type     = each.value.resource_record_type
  records  = [each.value.resource_record_value]
  ttl      = 300
}

# Only waited for when starting: the owner has to point the domain at the zone first.
resource "aws_acm_certificate_validation" "api" {
  count                   = var.paused ? 0 : 1
  certificate_arn         = aws_acm_certificate.api.arn
  validation_record_fqdns = [for r in aws_route53_record.certificate : r.fqdn]

  timeouts {
    create = "15m"
  }
}

resource "aws_lb" "main" {
  count                      = var.paused ? 0 : 1
  name                       = var.name
  load_balancer_type         = "application"
  security_groups            = [aws_security_group.alb.id]
  subnets                    = aws_subnet.public[*].id
  idle_timeout               = 600 # longer than the longest call (CALL_MAX_SECONDS)
  drop_invalid_header_fields = true
}

resource "aws_lb_target_group" "service" {
  for_each             = var.paused ? {} : local.public_services
  name                 = "${var.name}-${each.key}"
  port                 = each.value
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 120

  health_check {
    path                = "/healthz"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  count             = var.paused ? 0 : 1
  load_balancer_arn = aws_lb.main[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "redirect"
    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}

resource "aws_lb_listener" "https" {
  count             = var.paused ? 0 : 1
  load_balancer_arn = aws_lb.main[0].arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = aws_acm_certificate_validation.api[0].certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.service["gateway"].arn
  }
}

# Service-to-service routes have tokens of their own; the internet does not get to try.
resource "aws_lb_listener_rule" "internal" {
  count        = var.paused ? 0 : 1
  listener_arn = aws_lb_listener.https[0].arn
  priority     = 10

  condition {
    path_pattern { values = ["/internal", "/internal/*"] }
  }

  action {
    type = "fixed-response"
    fixed_response {
      content_type = "application/json"
      message_body = "{\"error\":{\"code\":\"NOT_FOUND\",\"message\":\"no such route\"}}"
      status_code  = "404"
    }
  }
}

resource "aws_lb_listener_rule" "calls" {
  count        = var.paused ? 0 : 1
  listener_arn = aws_lb_listener.https[0].arn
  priority     = 20

  condition {
    path_pattern { values = ["/ws/*"] }
  }

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.service["voice"].arn
  }
}

resource "aws_route53_record" "api" {
  count   = var.paused ? 0 : 1
  zone_id = aws_route53_zone.api.zone_id
  name    = var.api_domain
  type    = "A"

  alias {
    name                   = aws_lb.main[0].dns_name
    zone_id                = aws_lb.main[0].zone_id
    evaluate_target_health = false
  }
}
