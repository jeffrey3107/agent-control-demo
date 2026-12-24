"""Settings. Secrets come from .env, everything else from Terraform through .env.demo."""

import os
from dataclasses import dataclass, fields

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    app_url: str
    aws_region: str
    gateway_url: str
    auth0_domain: str
    auth0_app_client_id: str
    auth0_app_client_secret: str
    auth0_audience: str
    auth0_connection: str
    anthropic_api_key: str
    model: str = "claude-opus-5-6"


def load() -> Settings:
    load_dotenv(".env")
    load_dotenv(".env.demo")
    names = [f.name for f in fields(Settings)]
    values = {n: os.environ.get(n.upper(), "").strip() for n in names}
    values["model"] = values["model"] or Settings.model
    missing = [n.upper() for n in names if not values[n]]
    if missing:
        raise SystemExit("Missing settings: " + ", ".join(missing) + ". See README.md.")
    return Settings(**values)
