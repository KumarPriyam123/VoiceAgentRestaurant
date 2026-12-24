"""Set up, start, stop and update OrderBol on AWS (P13). See docs/aws.md.

scripts/aws-setup.sh, aws-secrets.sh, aws-up.sh and aws-down.sh call this, and the deploy
workflow calls ``release``. Credentials are the ones boto3 finds: a profile on the owner's
machine, GitHub's short-lived role in the workflow. Nothing here prints a secret.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.request
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "infra" / "aws"
NAME = "orderbol"
REGION = "ap-south-1"
TERRAFORM = "hashicorp/terraform:1.17.3"
LIVE = "live"
SERVICES: dict[str, dict[str, Any]] = json.loads((STACK / "services.json").read_text("utf-8"))
BUILT = sorted(s["image"] for s in SERVICES.values() if "/" not in s["image"])

# Made here once and then kept: changing the phone key or n8n's key would make stored
# data unreadable, and a changed token cuts services off from each other.
GENERATED = (
    "INTERNAL_TOKEN_CORE",
    "INTERNAL_TOKEN_GATEWAY",
    "INTERNAL_TOKEN_MCP",
    "INTERNAL_TOKEN_AGENT",
    "INTERNAL_TOKEN_VOICE",
    "INTERNAL_TOKEN_N8N",
    "N8N_WEBHOOK_SECRET",
    "N8N_ENCRYPTION_KEY",
    "STAFF_JWT_SECRET",
    "PHONE_HASH_SECRET",
    "PHONE_ENCRYPTION_KEY",
    "DB_POSTGRESDB_PASSWORD",
)


class StackError(Exception):
    """Something the owner has to read; printed without a traceback."""


def say(text: str) -> None:
    sys.stdout.write(f"==> {text}\n")
    sys.stdout.flush()


def client(service: str) -> Any:
    return boto3.client(service, region_name=REGION)


def confirm(question: str) -> None:
    if input(f"{question} Type yes: ").strip().lower() != "yes":
        raise StackError("stopped; nothing was changed")


# ---------- secrets ----------


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text("utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#"):
            values[key] = value
    return values


def build_secrets(
    env: Mapping[str, str], before: Mapping[str, Mapping[str, str]], database_host: str
) -> dict[str, dict[str, str]]:
    """Every service's secret, complete: a task does not start if a key is missing, and
    services read an empty value as "not set". Keys of outside providers come from the
    owner's .env; the rest is generated for this stack only, and kept once it exists."""
    kept = {k: v for service in before.values() for k, v in service.items() if v}
    ours = {name: kept.get(name) or secrets.token_hex(24) for name in GENERATED}
    ours["CONFIRM_TOKEN_KEYS"] = kept.get("CONFIRM_TOKEN_KEYS") or f"k1:{secrets.token_hex(24)}"
    ours["CONFIRM_TOKEN_ACTIVE_KID"] = kept.get("CONFIRM_TOKEN_ACTIVE_KID") or "k1"
    ours["DATABASE_URL"] = kept.get("DATABASE_URL") or (
        f"postgresql://{NAME}:{secrets.token_hex(24)}@{database_host}:5432/{NAME}"
    )
    return {
        name: {key: ours.get(key) or env.get(key, "") for key in service["secrets"]}
        for name, service in SERVICES.items()
        if service["secrets"]
    }


def check_turnstile(env: Mapping[str, str]) -> None:
    """Cloudflare's published test keys let every bot through: fine here, not in public."""
    for name in ("TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY"):
        if not env.get(name) or re.match(r"[123]x0{10}", env[name]):
            raise StackError(
                f"{name} in .env is empty or a test key: make a Turnstile widget (docs/aws.md)"
            )


def web_settings(
    gateway: Mapping[str, str], env: Mapping[str, str], domain: str, retention_days: str
) -> dict[str, str]:
    """What the web app needs on Vercel."""
    return {
        "APP_ENV": "prod",
        "GATEWAY_URL": f"https://{domain}",
        "VOICE_WS_URL": f"wss://{domain}",
        "PUBLIC_GATEWAY_URL": f"https://{domain}",
        "DEMO_MODE": "true",
        "TURNSTILE_SITE_KEY": env["TURNSTILE_SITE_KEY"],
        "PRIVACY_CONTACT_EMAIL": env.get("PRIVACY_CONTACT_EMAIL", ""),
        "RETENTION_DAYS": retention_days,
        "AUTH_SECRET": secrets.token_hex(32),
        "GOOGLE_CLIENT_ID": env.get("GOOGLE_CLIENT_ID", ""),
        "GOOGLE_CLIENT_SECRET": env.get("GOOGLE_CLIENT_SECRET", ""),
        "STAFF_JWT_SECRET": gateway["STAFF_JWT_SECRET"],
        "STAFF_OWNER_EMAILS": gateway["STAFF_OWNER_EMAILS"],
        "STAFF_KITCHEN_EMAILS": gateway["STAFF_KITCHEN_EMAILS"],
    }


def current_secrets(manager: Any) -> dict[str, dict[str, str]]:
    found = {}
    for name, service in SERVICES.items():
        if not service["secrets"]:
            continue
        try:
            value = manager.get_secret_value(SecretId=f"{NAME}/{name}")["SecretString"]
            found[name] = json.loads(value)
        except manager.exceptions.ResourceNotFoundException as err:
            # Also the answer for a secret that was made but has no value yet.
            if "staging label" not in str(err):
                raise StackError(f"no secret {NAME}/{name}: run scripts/aws-setup.sh") from err
    return found


def write_secrets() -> None:
    env = read_env(ROOT / ".env")
    check_turnstile(env)
    manager = client("secretsmanager")
    before = current_secrets(manager)
    host = database()["Endpoint"]["Address"]
    after = build_secrets(env, before, host)
    for name, values in after.items():
        if values != before.get(name):
            manager.put_secret_value(SecretId=f"{NAME}/{name}", SecretString=json.dumps(values))
        empty = [key for key, value in values.items() if not value]
        say(f"{name}: {len(values)} keys" + (f", not set: {', '.join(empty)}" if empty else ""))
    web = ROOT / ".run" / "vercel.env"
    if not web.exists():
        web.parent.mkdir(exist_ok=True)
        chosen = owner_choices()
        lines = web_settings(
            after["gateway"], env, domain(), chosen.get("retention_days", "30")
        ).items()
        web.write_text("".join(f"{k}={v}\n" for k, v in lines), encoding="utf-8")
    say("settings for the web app are in .run/vercel.env (secret: never commit it)")
    say("running services read their secrets when they start: deploy again to pass on a change")


# ---------- Terraform ----------


def terraform(*args: str) -> None:
    """Terraform from its official image, with this session's credentials."""
    env = dict(os.environ)
    credentials = boto3.Session().get_credentials()
    if credentials is None:
        raise StackError("no AWS credentials: sign in with a profile first (docs/aws.md)")
    frozen = credentials.get_frozen_credentials()
    env["AWS_ACCESS_KEY_ID"] = str(frozen.access_key)
    env["AWS_SECRET_ACCESS_KEY"] = str(frozen.secret_key)
    env["AWS_SESSION_TOKEN"] = frozen.token or ""
    passed = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
    command = ["docker", "run", "--rm", "-v", f"{STACK}:/work", "-w", "/work"]
    for name in passed:  # by name only: the values never show in a process list
        command += ["-e", name]
    subprocess.run([*command, TERRAFORM, *args], env=env, check=True)


def apply(*, paused: bool, question: str | None = None) -> None:
    terraform("plan", "-input=false", "-out=next.tfplan", f"-var=paused={str(paused).lower()}")
    try:
        if question is not None:
            confirm(question)
        terraform("apply", "-input=false", "next.tfplan")
    finally:
        (STACK / "next.tfplan").unlink(missing_ok=True)


def setup() -> None:
    if not (STACK / "owner.auto.tfvars").is_file():
        raise StackError(
            "copy infra/aws/owner.auto.tfvars.example to owner.auto.tfvars and fill it in"
        )
    account = client("sts").get_caller_identity()["Account"]
    confirm(f"Set up OrderBol in AWS account {account}, {REGION}?")
    bucket = f"{NAME}-terraform-{account}"
    make_state_bucket(client("s3"), bucket)
    terraform(
        "init",
        "-input=false",
        f"-backend-config=bucket={bucket}",
        f"-backend-config=region={REGION}",
    )
    apply(
        paused=True,
        question="Create the resources above? Only the database in them is billed by the hour.",
    )
    say("now point the API's name servers at the zone above, then run scripts/aws-secrets.sh")


def make_state_bucket(s3: Any, bucket: str) -> None:
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError as err:
        if err.response["Error"]["Code"] not in ("404", "NoSuchBucket"):
            raise
        s3.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": REGION})
    blocked = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
    s3.put_public_access_block(
        Bucket=bucket, PublicAccessBlockConfiguration=dict.fromkeys(blocked, True)
    )
    s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})


def owner_choices() -> dict[str, str]:
    values = read_env(STACK / "owner.auto.tfvars")
    return {k.strip(): v.strip().strip('"') for k, v in values.items()}


def domain() -> str:
    found = owner_choices().get("api_domain")
    if not found:
        raise StackError("api_domain is missing in infra/aws/owner.auto.tfvars")
    return found


# ---------- database ----------


def database() -> dict[str, Any]:
    try:
        found: dict[str, Any] = client("rds").describe_db_instances(DBInstanceIdentifier=NAME)[
            "DBInstances"
        ][0]
    except ClientError as err:
        raise StackError("there is no database yet: run scripts/aws-setup.sh") from err
    return found


def start_database() -> None:
    status = database()["DBInstanceStatus"]
    if status == "stopping":
        say("the database is still stopping; waiting before starting it")
        client("rds").get_waiter("db_instance_stopped").wait(DBInstanceIdentifier=NAME)
        status = "stopped"
    if status == "stopped":
        client("rds").start_db_instance(DBInstanceIdentifier=NAME)
    say("waiting for the database (some minutes after a stop)")
    client("rds").get_waiter("db_instance_available").wait(DBInstanceIdentifier=NAME)


# ---------- images, migration, services ----------


def move_live(ecr: Any, image: str, tag: str) -> str | None:
    """Point ``live`` at an image already pushed. Returns the manifest it pointed at."""
    repository = f"{NAME}/{image}"

    def manifest(name: str) -> str | None:
        got = ecr.batch_get_image(repositoryName=repository, imageIds=[{"imageTag": name}])
        return str(got["images"][0]["imageManifest"]) if got["images"] else None

    before, wanted = manifest(LIVE), manifest(tag)
    if wanted is None:
        raise StackError(f"{repository} has no image {tag}")
    put_live(ecr, image, wanted)
    return before


def put_live(ecr: Any, image: str, manifest: str) -> None:
    with contextlib.suppress(ecr.exceptions.ImageAlreadyExistsException):  # already there
        ecr.put_image(repositoryName=f"{NAME}/{image}", imageManifest=manifest, imageTag=LIVE)


def migrate() -> None:
    """Run the one-off task and wait: no service starts on tables it does not know."""
    ec2, ecs = client("ec2"), client("ecs")
    subnets = ec2.describe_subnets(
        Filters=[{"Name": "tag:Name", "Values": [f"{NAME}-public-0", f"{NAME}-public-1"]}]
    )["Subnets"]
    groups = ec2.describe_security_groups(
        Filters=[{"Name": "group-name", "Values": [f"{NAME}-tasks"]}]
    )["SecurityGroups"]
    started = ecs.run_task(
        cluster=NAME,
        taskDefinition=f"{NAME}-migrate",
        launchType="FARGATE",
        networkConfiguration={
            "awsvpcConfiguration": {
                "subnets": [s["SubnetId"] for s in subnets],
                "securityGroups": [g["GroupId"] for g in groups],
                "assignPublicIp": "ENABLED",
            }
        },
    )
    if not started["tasks"]:
        raise StackError(f"the migration did not start: {started['failures']}")
    task = started["tasks"][0]["taskArn"]
    say("migrating the database")
    ecs.get_waiter("tasks_stopped").wait(cluster=NAME, tasks=[task])
    ended = ecs.describe_tasks(cluster=NAME, tasks=[task])["tasks"][0]
    if ended["containers"][0].get("exitCode") != 0:
        reason = ended.get("stoppedReason", "")
        raise StackError(f"the migration failed ({reason}); see the log group /{NAME}/migrate")


def running_services() -> list[str]:
    found = client("ecs").describe_services(cluster=NAME, services=sorted(SERVICES))["services"]
    return sorted(s["serviceName"] for s in found if s["status"] == "ACTIVE")


def wait_until_stable(names: Iterable[str]) -> None:
    say("waiting until every service is healthy")
    client("ecs").get_waiter("services_stable").wait(cluster=NAME, services=sorted(names))


def release(tag: str) -> None:
    """Put one commit's images live. A failed migration leaves everything as it was."""
    ecr = client("ecr")
    up = running_services() if database()["DBInstanceStatus"] == "available" else []
    before = move_live(ecr, "core", tag)
    if up:
        try:
            migrate()
        except StackError:
            if before is not None:
                put_live(ecr, "core", before)
            raise
    for image in BUILT:
        move_live(ecr, image, tag)
    if not up:
        say("the demo is paused: scripts/aws-up.sh will start it with these images")
        return
    for name in up:
        if name != "redis":
            client("ecs").update_service(cluster=NAME, service=name, forceNewDeployment=True)
    wait_until_stable(up)
    say(f"{tag[:12]} is live")


def up() -> None:
    database()  # is there a stack at all?
    confirm(
        f"Start the demo? It costs about ${running_cost():.2f} an hour, calls not included, "
        "until scripts/aws-down.sh."
    )
    start_database()
    migrate()
    apply(paused=False)
    wait_until_stable(running_services())
    url = f"https://{domain()}/healthz"
    with urllib.request.urlopen(url, timeout=20) as answer:
        say(f"{url} answers {answer.status}")


def down() -> None:
    apply(
        paused=True,
        question="Stop every service and remove the load balancer? Open calls are cut off.",
    )
    if database()["DBInstanceStatus"] == "available":
        client("rds").stop_db_instance(DBInstanceIdentifier=NAME)
        say("the database is stopping; a daily job stops it again when RDS restarts it")
    say("still billed while down, in USD a month (docs/aws.md has the prices):")
    for what, usd in left_when_down(database()["AllocatedStorage"]):
        sys.stdout.write(f"    {usd:6.2f}  {what}\n")


# ---------- cost (USD, Mumbai, on demand, AWS price list read on 2026-12-23) ----------

VCPU_HOUR, GB_HOUR = 0.02383, 0.00261  # Fargate on ARM
ALB_HOUR, IPV4_HOUR, DATABASE_HOUR = 0.0239, 0.005, 0.021
DISK_GB_MONTH, SECRET_MONTH, ZONE_MONTH, IMAGE_GB_MONTH = 0.131, 0.40, 0.50, 0.10
IMAGES_GB = 3  # a guess: five versions of six images that share most of their layers


def running_cost() -> float:
    """An hour with everything on, without traffic, disk or model calls."""
    cpu = sum(s["cpu"] for s in SERVICES.values()) / 1024
    memory = sum(s["memory"] for s in SERVICES.values()) / 1024
    addresses = len(SERVICES) + 2  # one for each task, two for the load balancer
    tasks: float = cpu * VCPU_HOUR + memory * GB_HOUR
    return tasks + ALB_HOUR + addresses * IPV4_HOUR + DATABASE_HOUR


def left_when_down(disk_gb: int) -> list[tuple[str, float]]:
    stored = 1 + sum(1 for s in SERVICES.values() if s["secrets"])  # and the administrator's
    return [
        (f"{disk_gb} GB database disk", disk_gb * DISK_GB_MONTH),
        (f"{stored} secrets", stored * SECRET_MONTH),
        ("2 DNS zones (the API's domain, internal names)", 2 * ZONE_MONTH),
        (f"about {IMAGES_GB} GB of images", IMAGES_GB * IMAGE_GB_MONTH),
    ]


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="aws_stack")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "secrets", "up", "down"):
        commands.add_parser(name)
    commands.add_parser("release").add_argument("tag")
    args = parser.parse_args(argv)
    try:
        if args.command == "release":
            release(args.tag)
        else:
            {"setup": setup, "secrets": write_secrets, "up": up, "down": down}[args.command]()
    except StackError as err:
        raise SystemExit(f"error: {err}") from err


if __name__ == "__main__":
    main(sys.argv[1:])
