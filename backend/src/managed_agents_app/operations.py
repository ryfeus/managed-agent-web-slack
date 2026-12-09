from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import boto3
from dotenv import load_dotenv

from managed_agents_app.cma_controller.execution_connections import ExecutionConnections
from managed_agents_app.config import AppConfig, load_config
from managed_agents_app.db import Database
from managed_agents_app.db.connection import connect

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = REPOSITORY_ROOT / "backend" / "migrations"


def main() -> None:
    if os.getenv("APP_ENV") != "e2e":
        load_dotenv(REPOSITORY_ROOT / ".env")
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("migrate")
    subcommands.add_parser("seed")
    mapping = subcommands.add_parser("map-slack")
    mapping.add_argument("--team-id", required=True)
    mapping.add_argument("--user-id", required=True)
    mapping.add_argument("--principal-id")
    subcommands.add_parser("sync-secrets")
    registration = subcommands.add_parser("connection-register")
    registration.add_argument("--kind", choices=("member", "service"), required=True)
    registration.add_argument("--principal-id")
    registration.add_argument("--toolkit", required=True)
    registration.add_argument("--composio-user-id", required=True)
    registration.add_argument("--connected-account-id", required=True)
    subcommands.add_parser("connection-list")
    disabling = subcommands.add_parser("connection-disable")
    disabling.add_argument("connection_id")
    args = parser.parse_args()
    load_config.cache_clear()
    if args.command == "migrate":
        migrate()
    elif args.command == "seed":
        seed()
    elif args.command == "map-slack":
        map_slack(args.team_id, args.user_id, args.principal_id)
    elif args.command == "sync-secrets":
        sync_secrets()
    else:
        connections = ExecutionConnections(load_config(), "admin")
        if args.command == "connection-register":
            print(
                json.dumps(
                    asdict(
                        connections.register(
                            args.kind,
                            args.principal_id,
                            args.toolkit,
                            args.composio_user_id,
                            args.connected_account_id,
                        )
                    )
                )
            )
        elif args.command == "connection-list":
            print(json.dumps([asdict(row) for row in connections.list()]))
        else:
            connections.disable(args.connection_id)
            print("Connection disabled.")


def migrate() -> None:
    config = load_config()
    _execute_admin(
        config,
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
    )
    for path in sorted(MIGRATIONS.glob("*.sql")):
        with connect(config, "admin") as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM schema_migrations WHERE version = %s LIMIT 1", (path.name,))
            if cur.fetchone():
                continue

        # Aurora DSQL permits only one DDL statement in a transaction. The
        # migrations use idempotent DDL so a partially applied file is safe to
        # rerun before its version marker is written.
        for statement in _statements(path.read_text()):
            _execute_migration_statement(config, statement, migration=path.name)
        _execute_admin(
            config,
            "INSERT INTO schema_migrations (version) VALUES (%s)",
            (path.name,),
        )
        print(f"Applied {path.name}")

    if config.database_mode == "postgres":
        return
    role = _identifier(config.dsql_role)
    with connect(config, "admin") as conn, conn.cursor() as cur:
        conn.autocommit = True
        try:
            cur.execute(f"CREATE ROLE {role} WITH LOGIN")
        except Exception as error:
            if "already exists" not in str(error).lower():
                raise
        role_arns = [
            value.strip() for value in os.getenv("DSQL_RUNTIME_ROLE_ARNS", "").split(",") if value.strip()
        ]
        for arn in role_arns:
            if not re.fullmatch(r"arn:aws:iam::\d{12}:role/[A-Za-z0-9+=,.@_/-]+", arn):
                raise ValueError(f"Invalid IAM role ARN: {arn}")
            try:
                escaped_arn = arn.replace("'", "''")
                cur.execute(f"AWS IAM GRANT {role} TO '{escaped_arn}'")
            except Exception as error:
                if "already" not in str(error).lower():
                    raise
        cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}")


def seed() -> None:
    config = load_config()
    db = Database(config, role="admin")
    db.ensure_principal(config.dev_principal_id)
    db.map_external_identity(config.dev_principal_id, "web", "development", "single-user")
    if config.slack_team_allowlist and config.slack_user_allowlist:
        db.map_external_identity(
            config.dev_principal_id,
            "slack",
            config.slack_team_allowlist,
            config.slack_user_allowlist,
        )
        print("Seeded the optional development Slack identity mapping.")
    else:
        print("No Slack allowlist pair configured; add Slack identities through DSQL administration.")


def map_slack(team_id: str, user_id: str, principal_id: str | None) -> None:
    if not re.fullmatch(r"T[A-Z0-9]+", team_id):
        raise ValueError("--team-id must be a Slack team ID such as T01234567")
    if not re.fullmatch(r"[UW][A-Z0-9]+", user_id):
        raise ValueError("--user-id must be a human Slack member ID such as U01234567")
    config = load_config()
    target = principal_id or config.dev_principal_id
    if not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", target, re.I
    ):
        raise ValueError("--principal-id must be a UUID")
    db = Database(config, role="admin")
    db.ensure_principal(target)
    db.map_external_identity(target, "slack", team_id, user_id)
    print(f"Mapped Slack {team_id}/{user_id} to principal {target}.")


def sync_secrets() -> None:
    outputs: dict[str, dict[str, Any]] = json.loads(
        subprocess.check_output(["terraform", "-chdir=infra/app", "output", "-json"], cwd=REPOSITORY_ROOT)
    )
    mappings = {
        "anthropic_api_key_secret_arn": "ANTHROPIC_API_KEY",
        "composio_api_key_secret_arn": "COMPOSIO_API_KEY",
        "anthropic_webhook_signing_key_secret_arn": "ANTHROPIC_WEBHOOK_SIGNING_KEY",
        "slack_signing_secret_arn": "SLACK_SIGNING_SECRET",
        "slack_bot_token_secret_arn": "SLACK_BOT_TOKEN",
        "web_access_token_secret_arn": "WEB_ACCESS_TOKEN",
        "web_cookie_secret_secret_arn": "WEB_COOKIE_SECRET",
    }
    for output_name, environment_name in mappings.items():
        secret_id = outputs.get(output_name, {}).get("value")
        value = os.getenv(environment_name)
        if not secret_id or not value:
            print(f"Skipping {environment_name}; value or Terraform output is unavailable.")
            continue
        region = str(secret_id).split(":")[3]
        boto3.client("secretsmanager", region_name=region).put_secret_value(
            SecretId=secret_id, SecretString=value
        )
        print(f"Updated {environment_name} secret.")


def _statements(source: str) -> list[str]:
    return [statement.strip() for statement in re.split(r";\s*(?:\n|$)", source) if statement.strip()]


def _execute_migration_statement(config: AppConfig, statement: str, *, migration: str = "") -> None:
    # Migration 011 normalizes legacy provenance before its first DROP. DSQL commits
    # each DDL separately; after that DROP, a partial rerun must not reinterpret new
    # stateless decisions or reference columns already removed.
    if migration == "011_stateless_openappa.sql" and "UPDATE cma_input_requests" in statement:
        with connect(config, "admin") as conn:
            if not conn.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
                "AND table_name = 'cma_input_requests' AND column_name = 'policy_snapshot_revision'"
            ).fetchone():
                return
    index = re.match(
        r"^(CREATE\s+(?:UNIQUE\s+)?INDEX)\s+(?!ASYNC\b)(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\b",
        statement,
        re.I,
    )
    if config.database_mode == "postgres" or index is None:
        _execute_admin(config, statement)
        return

    # PostgreSQL accepts CREATE INDEX; DSQL requires ASYNC even for an existing table.
    async_statement = statement.replace(index.group(1), index.group(1) + " ASYNC", 1)
    with connect(config, "admin") as conn, conn.cursor() as cur:
        cur.execute(async_statement)
        row = cur.fetchone() if cur.description else None
        job_id = str(row["job_id"]) if row and row.get("job_id") else None
    _wait_for_dsql_index(config, index.group(2), job_id)


def _wait_for_dsql_index(config: AppConfig, index_name: str, job_id: str | None) -> None:
    if job_id:
        deadline = time.monotonic() + 300
        while True:
            with connect(config, "admin") as conn, conn.cursor() as cur:
                cur.execute("SELECT status, details FROM sys.jobs WHERE job_id = %s", (job_id,))
                job = cur.fetchone()
            if job is None or job["status"] == "completed":
                break
            if job["status"] == "failed":
                raise RuntimeError(f"DSQL index build failed for {index_name}: {job['details']}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"DSQL index build timed out for {index_name}")
            time.sleep(1)

    # IF NOT EXISTS can return no job ID on a retry. Never mark the migration
    # applied until its unique index is valid, whether newly built or preexisting.
    with connect(config, "admin") as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT i.indisvalid AS valid FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = %s",
            (index_name,),
        )
        index = cur.fetchone()
    if index is None or not index["valid"]:
        raise RuntimeError(f"DSQL index is not valid: {index_name}")


def _execute_admin(config: AppConfig, statement: str, parameters: tuple[object, ...] = ()) -> None:
    """Execute exactly one statement in its own DSQL transaction."""
    with connect(config, "admin") as conn, conn.cursor() as cur:
        cur.execute(statement, parameters)


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", value):
        raise ValueError(f"Invalid SQL identifier: {value}")
    return value


if __name__ == "__main__":
    main()
