"""Immutable connection ownership and administrator-controlled availability."""

from __future__ import annotations

import re
import uuid
from typing import Any, cast

from psycopg.errors import UniqueViolation

from managed_agents_app.config import AppConfig
from managed_agents_app.db.connection import connect, with_dsql_retry
from managed_agents_app.policy.identity import ExecutionConnection, IdentityKind
from managed_agents_app.policy.models import PolicyError


def connection_from_row(row: dict[str, Any]) -> ExecutionConnection:
    return ExecutionConnection(
        str(row["connection_id"]),
        cast(IdentityKind, row["kind"]),
        str(row["principal_id"]) if row["principal_id"] else None,
        str(row["toolkit"]),
        str(row["composio_user_id"]),
        str(row["connected_account_id"]),
        str(row["status"]),
    )


class ExecutionConnections:
    def __init__(self, config: AppConfig, role: str | None = None) -> None:
        self.config = config
        self.role = role

    def get_context_principal(self, context_id: str) -> str:
        with connect(self.config, self.role) as conn:
            rows = conn.execute(
                "SELECT principal_id FROM agent_threads WHERE context_id = %s", (context_id,)
            ).fetchall()
        if len(rows) != 1:
            raise PolicyError("policy-owner-unavailable")
        return str(rows[0]["principal_id"])

    def active(self, principal_id: str, toolkit: str) -> list[ExecutionConnection]:
        with connect(self.config, self.role) as conn:
            rows = conn.execute(
                "SELECT * FROM execution_connections WHERE status = 'active' AND toolkit = %s "
                "AND (kind = 'service' OR (kind = 'member' AND principal_id = %s))",
                (toolkit, principal_id),
            ).fetchall()
        return [connection_from_row(row) for row in rows]

    def get(self, connection_id: str) -> ExecutionConnection | None:
        with connect(self.config, self.role) as conn:
            row = conn.execute(
                "SELECT * FROM execution_connections WHERE connection_id = %s", (connection_id,)
            ).fetchone()
        return connection_from_row(row) if row else None

    def list(self) -> list[ExecutionConnection]:
        with connect(self.config, self.role) as conn:
            return [
                connection_from_row(row)
                for row in conn.execute(
                    "SELECT * FROM execution_connections ORDER BY created_at, connection_id"
                ).fetchall()
            ]

    def register(
        self,
        kind: str,
        principal_id: str | None,
        toolkit: str,
        composio_user_id: str,
        connected_account_id: str,
    ) -> ExecutionConnection:
        if kind not in {"member", "service"} or (kind == "member") != (principal_id is not None):
            raise ValueError("Member requires a principal; service must not have one")
        principal_id = str(uuid.UUID(principal_id)) if principal_id else None
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", toolkit) or any(
            not value or len(value) > 256 or any(ord(c) < 32 for c in value)
            for value in (composio_user_id, connected_account_id)
        ):
            raise ValueError("Invalid connection metadata")
        connection_id = str(uuid.uuid4())

        def operation() -> ExecutionConnection:
            with connect(self.config, self.role) as conn:
                if (
                    principal_id
                    and not conn.execute(
                        "SELECT 1 FROM principals WHERE principal_id = %s", (principal_id,)
                    ).fetchone()
                ):
                    raise ValueError("Principal does not exist")
                row = conn.execute(
                    "SELECT * FROM execution_connections WHERE connected_account_id = %s",
                    (connected_account_id,),
                ).fetchone()
                if row:
                    existing = connection_from_row(row)
                    expected = ExecutionConnection(
                        existing.connection_id,
                        cast(IdentityKind, kind),
                        principal_id,
                        toolkit,
                        composio_user_id,
                        connected_account_id,
                    )
                    if existing != expected:
                        raise ValueError("Connection mapping conflicts or is disabled")
                    return existing
                row = conn.execute(
                    "INSERT INTO execution_connections "
                    "(connection_id, kind, principal_id, toolkit, composio_user_id, "
                    "connected_account_id, status) "
                    "VALUES (%s, %s, %s, %s, %s, %s, 'active') RETURNING *",
                    (connection_id, kind, principal_id, toolkit, composio_user_id, connected_account_id),
                ).fetchone()
                assert row is not None
                return connection_from_row(row)

        try:
            return with_dsql_retry(operation)
        except UniqueViolation:
            # A concurrent identical registration can win; re-read without changing it.
            with connect(self.config, self.role) as conn:
                row = conn.execute(
                    "SELECT * FROM execution_connections WHERE connected_account_id = %s",
                    (connected_account_id,),
                ).fetchone()
            if row:
                existing = connection_from_row(row)
                if existing == ExecutionConnection(
                    existing.connection_id,
                    cast(IdentityKind, kind),
                    principal_id,
                    toolkit,
                    composio_user_id,
                    connected_account_id,
                ):
                    return existing
            raise ValueError("An active connection already exists") from None

    def disable(self, connection_id: str) -> None:
        with connect(self.config, self.role) as conn:
            if (
                conn.execute(
                    "UPDATE execution_connections SET status = 'disabled', updated_at = CURRENT_TIMESTAMP "
                    "WHERE connection_id = %s RETURNING connection_id",
                    (str(uuid.UUID(connection_id)),),
                ).fetchone()
                is None
            ):
                raise ValueError("Connection does not exist")
