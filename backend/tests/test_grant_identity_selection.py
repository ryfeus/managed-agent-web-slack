import json
from dataclasses import replace

import pytest
from test_execution_identity import MEMBER, POLICY, SERVICE
from test_openappa_policy import helper

from managed_agents_app.policy.identity import ConnectionRequired, NotGranted, RunAs, resolve, rule_for
from managed_agents_app.policy.models import PolicyError


def test_grant_routing_intersects_before_testing_availability():
    available = rule_for(POLICY, "t")
    rule = available.model_copy(update={"select": "granted"})
    assert resolve(rule, [MEMBER, SERVICE], ("service",)) == RunAs(SERVICE)
    assert resolve(rule, [SERVICE], ("member",)) == ConnectionRequired()
    assert resolve(rule, [SERVICE], ()) == NotGranted()
    assert resolve(available, [MEMBER, SERVICE], ()) == RunAs(MEMBER)
    with pytest.raises(PolicyError, match="policy-identity-grants-unavailable"):
        resolve(rule, [MEMBER, SERVICE])
    with pytest.raises(PolicyError, match="policy-ambiguous-connection"):
        resolve(rule, [MEMBER, replace(MEMBER, connection_id="second")], ("member",))
    with pytest.raises(PolicyError, match="policy-unsupported-policy"):
        rule_for(POLICY + 'select = "unknown"\n', "t")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {},
        {"version": True, "granted": []},
        {"version": 1.0, "granted": []},
        {"version": 7, "granted": []},
        {"version": 1, "granted": "service"},
        {"version": 1, "granted": ["service", "member"]},
        {"version": 1, "granted": ["unknown"]},
        {"version": 1, "granted": ["member", "member"]},
        {"version": 1, "granted": [None]},
        {"version": 1, "granted": [], "extra": True},
        {"version": 1, "granted": [], "error": "invalid_policy"},
        {"version": 1, "error": "surprise"},
    ],
)
async def test_selector_rejects_malformed_responses(tmp_path, response):
    engine = helper(tmp_path, f"print({json.dumps(response)!r})\n")
    with pytest.raises(PolicyError, match="policy-invalid-response"):
        await engine.granted_identities(POLICY, "t", {}, ["member", "service"], 5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "program, timeout, error",
    [
        ("print(' ' * 1000000)", 5, "policy-invalid-response"),
        ("import time\ntime.sleep(60)", 0.1, "policy-runtime-timeout"),
        ("raise SystemExit(1)", 5, "policy-runtime-failure"),
        ("print('invalid')", 5, "policy-invalid-response"),
        ("""print('{"version":1,"granted":[],"granted":["member"]}')""", 5, "policy-invalid-response"),
        ("""print('{"version":1,"granted":["service"]}')""", 5, "policy-invalid-response"),
    ],
)
async def test_selector_subprocess_errors(tmp_path, program, timeout, error):
    with pytest.raises(PolicyError, match=error):
        await helper(tmp_path, program).granted_identities(POLICY, "t", {}, ["member"], timeout)
