from dataclasses import replace
from pathlib import Path

import pytest

from managed_agents_app.policy.identity import (
    ConnectionRequired,
    ExecutionConnection,
    RunAs,
    resolve,
    rule_for,
)
from managed_agents_app.policy.models import PolicyError, PolicyState, ToolPolicyRequest
from managed_agents_app.policy.openappa import OpenAppaPolicyEngine
from managed_agents_app.policy.snapshots import FileSnapshotStore

POLICY = """[identity]
version = 1
[[identity.tool]]
name = "t"
candidates = ["member", "service"]
on_missing = "deny"
"""
MEMBER = ExecutionConnection("member-id", "member", "owner", "test", "member-user", "member-account")
SERVICE = ExecutionConnection("service-id", "service", None, "test", "service-user", "service-account")


@pytest.mark.parametrize(
    "connections,expected",
    [
        ([SERVICE, MEMBER], MEMBER),
        ([SERVICE], SERVICE),
        ([replace(MEMBER, status="disabled"), SERVICE], SERVICE),
    ],
)
def test_resolution_selects_first_active_policy_candidate(connections, expected):
    assert resolve(rule_for(POLICY, "t"), connections) == RunAs(expected)


def test_resolution_is_explicit_and_does_not_invent_fallback():
    assert rule_for(POLICY, "other") is None
    assert rule_for("[policy]\nversion=2", "t") is None
    assert resolve(rule_for(POLICY, "t"), []) == ConnectionRequired()
    assert (
        resolve(rule_for(POLICY.replace('["member", "service"]', '["member"]'), "t"), [SERVICE])
        == ConnectionRequired()
    )


@pytest.mark.parametrize(
    "policy",
    [
        POLICY.replace("version = 1", "version = 2"),
        POLICY.replace("version = 1", "version = true"),
        POLICY.replace("version = 1", ""),
        POLICY.replace("version = 1", "version = 1\nextra = true"),
        POLICY.replace('on_missing = "deny"', 'on_missing = "connect"'),
        POLICY.replace('on_missing = "deny"', 'on_missing = "deny"\nextra = true'),
        POLICY.replace('["member", "service"]', '["member", "member"]'),
        POLICY.replace('["member", "service"]', '["unknown"]'),
        POLICY.replace('["member", "service"]', "[]"),
        POLICY + '\n[[identity.tool]]\nname="t"\ncandidates=["service"]\non_missing="deny"',
    ],
)
def test_unsupported_identity_policy_fails_closed(policy):
    with pytest.raises(PolicyError, match="policy-unsupported-policy"):
        rule_for(policy, "t")


def test_ambiguous_active_connections_fail_closed():
    with pytest.raises(PolicyError, match="ambiguous-connection"):
        resolve(rule_for(POLICY, "t"), [MEMBER, replace(MEMBER, connection_id="another")])


@pytest.mark.asyncio
async def test_identity_review_and_result_use_fresh_native_processes(tmp_path):
    root = Path(__file__).resolve().parents[2]
    engine = OpenAppaPolicyEngine(
        str(root / ".generated/openappa-bin/openappa-cma"),
        str(root / "services/openappa/tests/execute-as.toml"),
        custom_tools=("t", "read"),
        snapshots=FileSnapshotStore(tmp_path / "snapshots"),
    )
    request = ToolPolicyRequest(
        "context", "call", "app", "custom", "t", {}, state=PolicyState(), execute_as="service"
    )
    review = await engine.evaluate_tool_call(request, 10)
    assert review.decision == "human_review"
    checkpoint = review.checkpoint
    request = replace(request, state=PolicyState(checkpoint.key, 1, checkpoint.policy_digest))
    with pytest.raises(PolicyError, match="stale-review"):
        await engine.resolve_tool_call(replace(request, execute_as="member"), review.review, "allow", 10)
    allowed = await engine.resolve_tool_call(request, review.review, "allow", 10)
    assert allowed.decision == "allow"
    checkpoint = allowed.checkpoint
    request = replace(request, state=PolicyState(checkpoint.key, 2, checkpoint.policy_digest))
    admitted = await engine.evaluate_tool_result(request, allowed.authorization, "done", False, 10)
    assert admitted.text == "done"


@pytest.mark.asyncio
async def test_policy_bytes_are_the_same_for_host_resolution_and_native_call(tmp_path):
    root = Path(__file__).resolve().parents[2]
    path = tmp_path / "policy.toml"
    path.write_text((root / "services/openappa/tests/baseline.toml").read_text())
    engine = OpenAppaPolicyEngine(str(root / ".generated/openappa-bin/openappa-cma"), str(path))
    policy = engine.read_policy()
    path.write_text("malformed")
    request = ToolPolicyRequest("c", "i", "app", "builtin", "web_search", {}, policy_text=policy)
    assert (await engine.evaluate_tool_call(request, 10)).decision == "allow"
