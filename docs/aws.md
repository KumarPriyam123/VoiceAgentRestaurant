# Running OrderBol on AWS

Everything is described in `infra/aws` (Terraform) and checked without an account by `scripts/infra-check.sh`. **It has not been applied to a real AWS account yet**; the first run below is the test.

## What runs where

```
Vercel: apps/web
   │ https, wss
   ▼
Load balancer (HTTPS) ── /ws/* ──▶ voice ─▶ agent ─▶ mcp ─▶ core ─▶ RDS PostgreSQL (private)
   │                                 │  └─▶ S3 recordings, SQS post-call jobs
   └──────── everything else ──▶ gateway ◀── core, n8n        Redis (a small task)
```

- Region Mumbai (`ap-south-1`). Seven Fargate tasks on ARM, one of each; service names are in `infra/aws/services.json` with their size, port and the names of their secrets.
- Tasks have public addresses because a NAT gateway would cost more than all of them. Their security group lets nothing in except the load balancer (gateway and voice) and each other. `/internal/*` is answered with 404 at the load balancer.
- The database has no public address and is reached only from the tasks, over TLS with a checked certificate.
- Recordings go to a private bucket that deletes them after `RETENTION_DAYS`, whether or not the nightly job runs.
- Secrets are in Secrets Manager, one per service. They are never in Terraform, its state, or a task definition.

## Cost

List prices for Mumbai, read from the AWS price list on 2026-12-23, without tax, traffic and calls:

| State | About | What it is |
|---|---|---|
| Running | $0.18 an hour ($4.42 a day) | Tasks $0.09, public addresses $0.05, load balancer $0.02, database $0.02 |
| Paused | $6.72 a month | Secrets $2.80, 20 GB database disk $2.62, two DNS zones $1.00, about 3 GB of images $0.30 |

`scripts/lib/aws_stack.py` holds the prices, and `scripts/aws-up.sh` and `aws-down.sh` print these sums. A budget alarm writes to `alert_email` at half the limit, at the limit, and when the month is forecast to pass it (`monthly_budget_usd`, 25 by default).

RDS starts a stopped database again by itself after seven days. While the demo is paused, a daily job stops it again.

## First time

You need Docker, the repository's Python environment (`uv sync --all-packages --frozen`), an AWS account and a domain whose DNS you can edit.

1. Sign in with a profile that may administer the account, and choose it for this shell. [AWS explains the sign-in here](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html). Do not use the root user's keys.
2. Copy `infra/aws/owner.auto.tfvars.example` to `infra/aws/owner.auto.tfvars` and fill it in. Git ignores the copy.
3. Run `scripts/aws-setup.sh`. It names the account and asks, makes the bucket for Terraform's state, shows the plan and asks again. The stack is created paused. The database exists from here on.
4. Confirm the e-mail from AWS Notifications, or no alarm reaches you.
5. At your domain's DNS, add the four `name_servers` from the output as NS records for the API's host name.
6. Make a [Turnstile widget](https://developers.cloudflare.com/turnstile/get-started/) for the web app's host name (free). Put its two keys, the provider keys you want to use and `PRIVACY_CONTACT_EMAIL` in `.env`, then run `scripts/aws-secrets.sh`. It refuses Cloudflare's test keys, which let every bot through. It generates this stack's own secrets once and keeps them afterwards; values from your laptop's stack are not reused. It lists keys that are not set, never values.
7. In GitHub, under Settings → Environments, create `production`, allow only `main` to deploy to it, and add the variable `AWS_DEPLOY_ROLE_ARN` from the output.
8. Run the `deploy` workflow. While the stack is paused it only builds and pushes the images.
9. On Vercel, import the repository with the root directory `apps/web` and load `.run/vercel.env` as its environment variables. Add `https://<your web address>/api/auth/callback/google` to the Google OAuth client.
10. Run `scripts/aws-up.sh`.
11. Sign in to the staff console as the owner and create an invite code under Invites. Calls on this stack need one, last 3 minutes at most and stop for the day at ₹300 (`settings = { core = { DEMO_DAILY_SPEND_PAISE = "30000" } }`).

## Every demo

```bash
scripts/aws-up.sh      # asks, starts the database, migrates, starts the services, checks the API
scripts/aws-down.sh    # asks, removes services and load balancer, stops the database, lists what is left
```

A new version: run the `deploy` workflow. It migrates the database before any service is replaced. If the migration fails, nothing is replaced. Old and new code run side by side for a minute, so a migration may add things but must not remove what the running version still uses.

After changing a key in `.env`: `scripts/aws-secrets.sh`, then `deploy`. Services read secrets only when they start.

## Webhooks

Once the API answers, set these in the providers' dashboards:

| Provider | URL |
|---|---|
| WhatsApp (Meta app → WhatsApp → Configuration) | `https://<api_domain>/webhooks/whatsapp`, with `WHATSAPP_VERIFY_TOKEN` |
| Razorpay (test mode → Webhooks) | `https://<api_domain>/webhooks/razorpay`, with `RAZORPAY_WEBHOOK_SECRET` |

A phone number, if there is one, is connected in the provider's flow: [phone.md](phone.md).

While the stack is paused these addresses do not answer. Providers retry for a while and then may switch a webhook off.

## Opening n8n

n8n has no public address. With the AWS CLI and its Session Manager plugin:

```bash
task=$(aws ecs list-tasks --cluster orderbol --service-name n8n --query 'taskArns[0]' --output text)
id=$(aws ecs describe-tasks --cluster orderbol --tasks "$task" --query 'tasks[0].containers[0].runtimeId' --output text)
aws ssm start-session --target "ecs:orderbol_${task##*/}_${id}" \
  --document-name AWS-StartPortForwardingSession --parameters '{"portNumber":["5678"],"localPortNumber":["5679"]}'
```

Then open `http://localhost:5679`. Its image imports and publishes the workflows at every start, so edit them in `n8n/workflows/`, not on the page.

## Checks to do on the real stack

These are P13's definition of done; none can be ticked before the first real run.

- A full voice order from the Vercel page.
- The budget alarm: set `monthly_budget_usd = 1` in `owner.auto.tfvars`, run `scripts/aws-up.sh`, wait for the e-mail (AWS updates cost data a few times a day), and set it back.
- `scripts/aws-down.sh`, then the AWS console: no task, no load balancer, database stopped.
- `deploy` from GitHub, with no AWS key in the repository's secrets.

## Removing everything

Deletion protection keeps the database from being removed by mistake. Set `deletion_protection = false` in `data.tf`, apply, empty the recordings bucket, then run `terraform destroy`. A final snapshot of the database stays and is billed until you delete it.
