"""Clients for the AWS services this service uses. Imported only when one is configured."""

from __future__ import annotations

from typing import Any

import boto3
from boto3.exceptions import Boto3Error
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

AWS_ERRORS = (Boto3Error, BotoCoreError, ClientError)


def client(service: str) -> Any:
    """Region and credentials come from the task's role (or the usual AWS settings)."""
    config = Config(
        connect_timeout=5, read_timeout=25, retries={"mode": "standard", "max_attempts": 4}
    )
    return boto3.client(service, config=config)
