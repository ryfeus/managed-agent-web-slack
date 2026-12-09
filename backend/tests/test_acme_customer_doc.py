from dataclasses import replace
from pathlib import Path

import pytest

from managed_agents_app.cma_controller.composio import ComposioResponse, FakeComposio
from managed_agents_app.cma_controller.custom_tools import (
    ExecutionIdentity,
    InvalidToolCall,
    ToolContext,
    default_custom_tools,
)
from managed_agents_app.policy.models import PolicyError, PolicyState, ToolPolicyRequest
from managed_agents_app.policy.openappa import OpenAppaPolicyEngine
from managed_agents_app.policy.snapshots import FileSnapshotStore

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "examples/acme-customer-doc/appa.toml"
READ = "googledocs_get_document"
EDIT = "googledocs_insert_text"
BOT = "slackbot_send_message"
USER = "slack_send_message"
DOC = {"document_id": "acme-rollout-doc"}
ACCT = {"channel": "CACCTACME", "text": "Rollout is on track."}
SALES = {**ACCT, "channel": "CSALESALL"}


def after(decision):
    checkpoint = decision.checkpoint
    return PolicyState(checkpoint.key, checkpoint.expected_revision + 1, checkpoint.policy_digest)


@pytest.mark.asyncio
async def test_two_sessions_and_exact_native_authority(tmp_path):
    engine = OpenAppaPolicyEngine(
        str(ROOT / ".generated/openappa-bin/openappa-cma"),
        str(POLICY),
        custom_tools=(READ, EDIT, BOT, USER),
        snapshots=FileSnapshotStore(tmp_path),
    )

    def call(name, args, who, invocation, state=None, context="A"):
        return ToolPolicyRequest(
            context, invocation, "cma", "custom", name, args, state=state or PolicyState(), execute_as=who
        )

    policy = POLICY.read_text()
    for tool, args, expected in [
        (READ, DOC, ("member",)),
        (BOT, ACCT, ("service",)),
        (BOT, SALES, ("service",)),
        (USER, SALES, ("member",)),
        (EDIT, {**DOC, "text": "x"}, ("member",)),
        (READ, {"document_id": "elsewhere"}, ()),
    ]:
        assert await engine.granted_identities(policy, tool, args, ["service", "member"], 10) == expected
    refused = await engine.evaluate_tool_call(call(READ, DOC, "service", "service-read"), 10)
    assert refused.decision == "deny" and refused.review is None
    read = call(READ, DOC, "member", "read", after(refused))
    allowed = await engine.evaluate_tool_call(read, 10)
    assert allowed.decision == "allow"
    admitted = await engine.evaluate_tool_result(
        replace(read, state=after(allowed)), allowed.authorization, "Synthetic rollout", False, 10
    )
    assert admitted.decision == "deliver"
    state = after(admitted)
    for name, args, who, expected, inv in [
        (BOT, ACCT, "service", "allow", "account"),
        (BOT, SALES, "service", "deny", "sales"),
        (USER, SALES, "member", "human_review", "user"),
        (EDIT, {**DOC, "text": "x"}, "member", "human_review", "edit"),
    ]:
        req = call(name, args, who, inv, state)
        decision = await engine.evaluate_tool_call(req, 10)
        assert decision.decision == expected, inv
        if expected == "human_review":
            assert decision.review.authority == "me" and "as-me" in decision.review.description
            decision = await engine.resolve_tool_call(
                replace(req, state=after(decision)), decision.review, "allow", 10
            )
            assert decision.decision == "allow"
        state = after(decision)
    fresh = await engine.evaluate_tool_call(call(BOT, SALES, "service", "fresh", context="B"), 10)
    assert fresh.decision == "allow"


@pytest.mark.parametrize(
    "name,args",
    [
        (READ, {**DOC, "_as": "service"}),
        (READ, {"document_id": "https://docs.google.com/document/d/other"}),
        (BOT, {**SALES, "url": "https://example.org"}),
        (EDIT, {**DOC, "text": "x", "index": 1}),
        (USER, {**SALES, "connected_account_id": "override"}),
        (BOT, {"channel": {"id": "CSALESALL"}, "text": "x"}),
    ],
)
def test_strict_tool_arguments(name, args):
    with pytest.raises(InvalidToolCall):
        default_custom_tools().prepare(name, args)


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
async def test_standalone_narrowing_follows_tool_declaration_for_service(tmp_path, declared):
    name = "read_ticket"
    policy = (
        POLICY.read_text().replace(READ, name).replace("_as:member,document_id", "_as:service,document_id")
    )
    if not declared:
        policy = policy.replace(f'[host_remedies]\naccept_narrowing = ["{name}"]\n', "")
    engine = OpenAppaPolicyEngine(
        str(ROOT / ".generated/openappa-bin/openappa-cma"),
        str(POLICY),
        custom_tools=(name,),
        snapshots=FileSnapshotStore(tmp_path),
    )
    request = ToolPolicyRequest(
        "A", "read", "cma", "custom", name, DOC, state=PolicyState(), execute_as="service", policy_text=policy
    )
    if not declared:
        with pytest.raises(PolicyError, match="policy-remedy-unsupported"):
            await engine.evaluate_tool_call(request, 10)
        return
    allowed = await engine.evaluate_tool_call(request, 10)
    assert allowed.decision == "allow"
    delivered = await engine.evaluate_tool_result(
        replace(request, state=after(allowed)), allowed.authorization, "Synthetic ticket", False, 10
    )
    assert delivered.decision == "deliver"


@pytest.mark.asyncio
async def test_mixed_narrowing_offers_stay_held(tmp_path):
    engine = OpenAppaPolicyEngine(
        str(ROOT / ".generated/openappa-bin/openappa-cma"),
        str(POLICY),
        custom_tools=(READ,),
        snapshots=FileSnapshotStore(tmp_path),
    )
    policy = POLICY.read_text().replace(
        "confined_results = []", f'confined_results = ["host/cma-custom/{READ}"]'
    )
    policy = policy.replace(
        'delta = { audience = ["CACCTACME"] }', 'tags = ["rollout"]\ndelta = { audience = ["CACCTACME"] }'
    )
    policy += """
[[policy.sanitizer]]
name = "scrub"
tags = ["rollout"]
on = ["tool_output"]
permits = { audience = { from = ["CACCTACME"], to = ["public"] } }
[externals.sanitizers.scrub]
builtin = "redact-email"
"""
    request = ToolPolicyRequest(
        "A", "read", "cma", "custom", READ, DOC, state=PolicyState(), execute_as="member", policy_text=policy
    )
    with pytest.raises(PolicyError, match="policy-remedy-unsupported"):
        await engine.evaluate_tool_call(request, 10)


@pytest.mark.asyncio
async def test_slack_ok_false_on_http_success_is_a_declared_failure(monkeypatch):
    proxy = FakeComposio()

    async def rejected(*args):
        return ComposioResponse(200, {"ok": False, "error": "channel_not_found"})

    monkeypatch.setattr(proxy, "proxy", rejected)
    tool, args = default_custom_tools(proxy).prepare(BOT, SALES)
    result = await tool.handler(
        args, ToolContext("invocation", 10, ExecutionIdentity("service", "service-owner", "service-slackbot"))
    )
    assert result.is_error and "channel_not_found" not in result.text
