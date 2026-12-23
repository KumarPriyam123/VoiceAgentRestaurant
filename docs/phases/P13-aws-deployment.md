# P13 — AWS deployment

**Goal:** the whole system runs on AWS, deploys from GitHub without long-lived keys, and can be paused between demos so the bill stays small.

**Read first:** CLAUDE.md (I7, I10); current AWS docs for ECS Fargate, RDS for PostgreSQL (pgvector), ALB WebSockets, GitHub OIDC; current AWS pricing.

## Build

1. Terraform in `infra/aws/`:
    - VPC: public subnets for the ALB and Fargate tasks (public IPs, tight security groups, **no NAT gateway**); private subnets for RDS.
    - ECR repositories; ECS Fargate cluster and services: gateway, core, mcp, agent, voice, n8n.
    - ALB with HTTPS (ACM), WebSocket support, idle timeout raised for voice calls, path-based routing.
    - RDS PostgreSQL with pgvector, private, encrypted, automated backups.
    - Redis: ElastiCache or a small Redis task. DECIDE on cost and record.
    - S3 for recordings: block public access, encryption, lifecycle deletion at `RETENTION_DAYS`.
    - SQS for post-call jobs (upload recording, write transcript summary).
    - Secrets Manager for every secret; CloudWatch logs and alarms; AWS Budgets alarm.
2. GitHub Actions deploy via an OIDC role: build → push to ECR → run migrations → deploy services.
3. Web app on Vercel (or Amplify; DECIDE and record), pointed at the ALB domain.
4. `scripts/aws-up.sh` and `scripts/aws-down.sh`: scale services to 0 and stop RDS between demos; list what still costs money when down.
5. Re-point WhatsApp and Razorpay webhooks to the ALB domain.

## Out of scope

Multi-region, autoscaling beyond basic rules.

## Definition of done

The code is written and checked without an account (HANDOFF, P13). The boxes wait for the first run on a real account (`docs/aws.md`).

- [ ] A full voice order end to end on the AWS stack.
- [ ] Budget alarm fires in a test (lower the threshold temporarily).
- [ ] `aws-down.sh` leaves only cheap resources, listed in HANDOFF with their monthly cost.
- [ ] RDS has no public endpoint; no secret appears as a plain environment value in any task definition (check).
- [ ] Deploy works from a clean GitHub runner with no stored AWS keys.

## Failure mode guarded against

A runaway cloud bill (NAT gateway, idle services) or an exposed database.
