"""Pure host-owned execution identity selection; never dispatches policy or provider I/O."""

from __future__ import annotations

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from managed_agents_app.policy.models import PolicyError

IdentityKind = Literal["member", "service"]


class IdentityRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    candidates: list[IdentityKind] = Field(min_length=1)
    select: Literal["available", "granted"] = "available"
    on_missing: Literal["deny"]

    @model_validator(mode="after")
    def unique_candidates(self) -> IdentityRule:
        if len(set(self.candidates)) != len(self.candidates):
            raise ValueError("Duplicate candidate")
        return self


class IdentityPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int
    tool: list[IdentityRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported(self) -> IdentityPolicy:
        if self.version != 1 or len({rule.name for rule in self.tool}) != len(self.tool):
            raise ValueError("Unsupported identity policy")
        return self


@dataclass(frozen=True)
class ExecutionConnection:
    connection_id: str
    kind: IdentityKind
    principal_id: str | None
    toolkit: str
    composio_user_id: str
    connected_account_id: str
    status: str = "active"


@dataclass(frozen=True)
class RunAs:
    connection: ExecutionConnection
    type: Literal["run_as"] = "run_as"


@dataclass(frozen=True)
class ConnectionRequired:
    type: Literal["connection_required"] = "connection_required"


@dataclass(frozen=True)
class NotGranted:
    type: Literal["not_granted"] = "not_granted"


def rule_for(policy_text: str, tool_name: str) -> IdentityRule | None:
    """Read host routing only; native contracts own identity/action permissions."""
    try:
        document = tomllib.loads(policy_text)
        if "identity" not in document:
            return None
        policy = IdentityPolicy.model_validate(document["identity"])
    except (ValueError, TypeError, ValidationError) as error:
        raise PolicyError("policy-unsupported-policy") from error
    return next((rule for rule in policy.tool if rule.name == tool_name), None)


def resolve(
    rule: IdentityRule, connections: Sequence[ExecutionConnection], granted: Sequence[str] | None = None
) -> RunAs | ConnectionRequired | NotGranted:
    candidates = rule.candidates
    if rule.select == "granted":
        if granted is None:
            raise PolicyError("policy-identity-grants-unavailable")
        candidates = [kind for kind in candidates if kind in granted]
        if not candidates:
            return NotGranted()
    for kind in candidates:
        matching = [
            connection
            for connection in connections
            if connection.kind == kind and connection.status == "active"
        ]
        if len(matching) > 1:
            raise PolicyError("policy-ambiguous-connection")
        if matching:
            return RunAs(matching[0])
    return ConnectionRequired()
