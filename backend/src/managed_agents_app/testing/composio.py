"""Credential-free connection fixtures; never used outside the local harness."""

from managed_agents_app.cma_controller.execution_connections import ExecutionConnections
from managed_agents_app.config import AppConfig
from managed_agents_app.db.connection import connect


def seed_connections(config: AppConfig, mode: str = "both") -> None:
    from managed_agents_app.testing.factory import validate_local_database

    validate_local_database(config)
    if mode not in {"both", "member", "service", "none"}:
        raise ValueError("Unknown connection fixture")
    with connect(config) as conn:
        if conn.execute("SELECT 1 FROM cma_tool_executions LIMIT 1").fetchone():
            raise ValueError("Connection fixtures require a fresh local test")
        conn.execute("DELETE FROM execution_connections")
    connections = ExecutionConnections(config)
    for toolkit in ("googledocs", "slack", "slackbot"):
        for kind in ("member", "service"):
            if (toolkit == "slack" and kind == "service") or (toolkit == "slackbot" and kind == "member"):
                continue
            if mode not in {"both", kind}:
                continue
            connections.register(
                kind,
                config.dev_principal_id if kind == "member" else None,
                toolkit,
                f"fake-{kind}",
                f"fake-{kind}-{toolkit}",
            )
