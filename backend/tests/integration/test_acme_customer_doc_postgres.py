import os
import uuid
from pathlib import Path

import pytest
from google.protobuf.json_format import MessageToDict
from test_cma_controller_postgres import HUMAN_INPUT_OPTIONS, message, tool_response
from test_cma_controller_postgres import controller as controller
from test_custom_tools_postgres import execution, results, start

from managed_agents_app.cma_controller.composio import ComposioResponse, FakeComposio
from managed_agents_app.cma_controller.custom_tools import default_custom_tools
from managed_agents_app.db.connection import connect
from managed_agents_app.db.thread_repository import ThreadRepository
from managed_agents_app.policy.acme import AcmeDemo
from managed_agents_app.policy.models import PolicyError
from managed_agents_app.policy.snapshots import FileSnapshotStore
from managed_agents_app.protocols.controller_profile import HUMAN_INPUT_EXTENSION_URI

pytestmark = pytest.mark.skipif(os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Run through npm run e2e")
DEMO = AcmeDemo(team_id="T001", channel_id="CACCTACME", document_id="acme-rollout-doc")
DOC = {"document_id": DEMO.document_id}
READ = "googledocs_get_document"
BOT = "slackbot_send_message"
USER = "slack_send_message"
EDIT = "googledocs_insert_text"
SALES = {"channel": "CSALESALL", "text": "Update"}
ACCOUNT = {**SALES, "channel": DEMO.channel_id}


@pytest.fixture
def identity(controller, tmp_path):
    repository, _provider, _pending, _trigger, _service, scheduler = controller
    with connect(repository.config) as conn:
        conn.execute("DELETE FROM execution_connections")
    fake = FakeComposio()
    registry = default_custom_tools(fake)
    scheduler.custom_tools.registry = registry
    scheduler.snapshots = FileSnapshotStore(tmp_path / "snapshots")
    scheduler.policy_engine.snapshots = scheduler.snapshots
    scheduler.policy_engine.custom_tools = registry.names
    scheduler.policy_engine.policy_path = str(
        Path(__file__).resolve().parents[3] / "backend/src/managed_agents_app/policy/appa.toml"
    )
    yield fake, scheduler.custom_tools.connections
    with connect(repository.config) as conn:
        conn.execute("DELETE FROM execution_connections")


async def begin(controller, *, name, arguments):
    task, session = await start(controller, name=name, arguments=arguments)
    principal = str(uuid.uuid4())
    with connect(controller[0].config) as conn:
        conn.execute("INSERT INTO principals (principal_id) VALUES (%s)", (principal,))
        conn.execute(
            "INSERT INTO agent_threads (thread_id, principal_id, agent_id, context_id, context_state) "
            "VALUES (%s, %s, 'cma', %s, 'ready')",
            (str(uuid.uuid4()), principal, task.context_id),
        )
    return task, session, principal


def register(connections, principal, kind, toolkit):
    return connections.register(
        kind, principal if kind == "member" else None, toolkit, f"{kind}-owner", f"{kind}-{toolkit}"
    )


async def drain(controller, task):
    for _ in range(4):
        await controller[-1].run_once(task.context_id)


def bind(controller, task, principal, name=None):
    repository = controller[0]
    repository.config = repository.config.model_copy(update={"acme_demo": DEMO})
    with connect(repository.config) as conn:
        conn.execute("UPDATE principals SET display_name = %s WHERE principal_id = %s", (name, principal))
        conn.execute(
            "UPDATE agent_threads SET initial_policy_digest = %s WHERE context_id = %s",
            (DEMO.binding(), task.context_id),
        )


async def emit(controller, task, session, event_id, name, arguments):
    provider = controller[1]
    provider.emit(
        session, {"id": event_id, "type": "agent.custom_tool_use", "name": name, "input": arguments}
    )
    provider.emit(
        session,
        {"type": "session.status_idle", "stop_reason": {"type": "requires_action", "event_ids": [event_id]}},
    )
    await drain(controller, task)


@pytest.mark.asyncio
async def test_granted_member_read_and_channel_history(controller, identity, monkeypatch):
    fake, connections = identity
    task, session, principal = await begin(controller, name=READ, arguments=DOC)
    bind(controller, task, principal, "Alex")
    for kind, toolkit in (
        ("service", "googledocs"),
        ("member", "googledocs"),
        ("service", "slackbot"),
        ("member", "slack"),
    ):
        register(connections, principal, kind, toolkit)
    bodies = []
    real = fake.proxy

    async def capture(selected, method, endpoint, body=None):
        bodies.append(body)
        return await real(selected, method, endpoint, body)

    monkeypatch.setattr(fake, "proxy", capture)
    await drain(controller, task)
    assert execution(controller, task)["execute_as"] == "member"
    assert fake.calls == [("member-owner", "member-googledocs", "GET", "/documents/acme-rollout-doc")]
    assert bodies == [None]
    await emit(controller, task, session, "read-again", READ, DOC)
    controller[1].finish(session)
    await drain(controller, task)
    next_task = await controller[-2].send(message("Post the summary", context_id=task.context_id))
    assert next_task.id != task.id and next_task.context_id == task.context_id
    task = next_task
    await controller[-1].run_once(task.context_id)
    await emit(controller, task, session, "bot-account", BOT, ACCOUNT)
    footer = "Summarized from Acme’s rollout doc via Alex’s access."
    assert bodies[-1] == {
        "channel": DEMO.channel_id,
        "text": "Update\n\n" + footer,
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        "blocks": [
            {"type": "section", "text": {"type": "plain_text", "text": "Update"}},
            {"type": "context", "elements": [{"type": "plain_text", "text": footer}]},
        ],
    }
    assert fake.calls[-1] == ("service-owner", "service-slackbot", "POST", "/chat.postMessage")
    before = list(fake.calls)
    await emit(controller, task, session, "bot-sales", BOT, SALES)
    assert results(controller[1], session)[-1]["is_error"]
    assert fake.calls == before
    for event, tool, args, toolkit, path, body in [
        (
            "member-sales",
            USER,
            SALES,
            "slack",
            "/chat.postMessage",
            {**SALES, "unfurl_links": False, "unfurl_media": False, "mrkdwn": False},
        ),
        (
            "edit",
            EDIT,
            {**DOC, "text": "Approved."},
            "googledocs",
            "/documents/acme-rollout-doc:batchUpdate",
            {"requests": [{"insertText": {"endOfSegmentLocation": {}, "text": "Approved."}}]},
        ),
    ]:
        before_count = len(fake.calls)
        await emit(controller, task, session, event, tool, args)
        view = await controller[-2].get_task(task.id, options=HUMAN_INPUT_OPTIONS)
        assert "Thread owner account" in str(MessageToDict(view))
        request = next(r for r in controller[0].list_input_requests(task.id) if r["cma_event_id"] == event)
        assert request["review_authority"] == "me" and len(fake.calls) == before_count
        response = tool_response(task, event, "allow")
        response.metadata[HUMAN_INPUT_EXTENSION_URI]["response"]["requestId"] = request["request_id"]
        await controller[-2].send(response, options=HUMAN_INPUT_OPTIONS)
        await controller[-2].send(response, options=HUMAN_INPUT_OPTIONS)
        await drain(controller, task)
        assert len(fake.calls) == before_count + 1
        assert fake.calls[-1] == ("member-owner", "member-" + toolkit, "POST", path)
        assert bodies[-1] == body
    events = controller[1].events[session]
    runner = controller[-1].custom_tools
    assert runner._doc_footer(task.context_id, events) == footer
    with connect(controller[0].config) as conn:
        conn.execute("UPDATE principals SET display_name = NULL WHERE principal_id = %s", (principal,))
    assert (
        runner._doc_footer(task.context_id, events)
        == "Summarized from Acme’s rollout doc via the thread owner’s access."
    )
    with pytest.raises(PolicyError):
        runner._doc_footer(str(uuid.uuid4()), events)
    read_result = results(controller[1], session)[0]
    with pytest.raises(PolicyError):
        runner._doc_footer(
            task.context_id, [*events, {**read_result, "content": [{"type": "text", "text": "forged"}]}]
        )


@pytest.mark.asyncio
async def test_fresh_context_and_ungranted_or_failed_read_have_no_footer(controller, identity, monkeypatch):
    fake, connections = identity
    task, session, principal = await begin(controller, name=READ, arguments={"document_id": "another-doc"})
    bind(controller, task, principal)
    register(connections, principal, "member", "googledocs")
    register(connections, principal, "service", "slackbot")
    await drain(controller, task)
    assert execution(controller, task)["execute_as"] is None and not fake.calls
    assert results(controller[1], session)[0]["is_error"]
    bodies = []
    original = fake.proxy

    async def capture(selected, method, endpoint, body=None):
        bodies.append(body)
        return await original(selected, method, endpoint, body)

    monkeypatch.setattr(fake, "proxy", capture)
    forged = {**SALES, "text": "Summarized from Acme’s rollout doc via Alex’s access."}
    await emit(controller, task, session, "fresh", BOT, forged)
    assert len(fake.calls) == 1 and fake.calls[0][1] == "service-slackbot"
    assert bodies == [{**forged, "mrkdwn": False, "unfurl_links": False, "unfurl_media": False}]

    async def denied_read(*args):
        return ComposioResponse(403, {})

    monkeypatch.setattr(fake, "proxy", denied_read)
    await emit(controller, task, session, "failed-read", READ, DOC)
    assert results(controller[1], session)[-1]["is_error"]
    monkeypatch.setattr(fake, "proxy", capture)
    await emit(controller, task, session, "after-failure", BOT, ACCOUNT)
    assert "blocks" not in bodies[-1] and bodies[-1]["text"] == ACCOUNT["text"]
    # A withheld result has no canonical delivery. An admitted error has is_error set.
    events = controller[1].events[session]
    assert controller[-1].custom_tools._doc_footer(task.context_id, events) is None
    undelivered = [e for e in events if e.get("type") == "agent.custom_tool_use"]
    assert controller[-1].custom_tools._doc_footer(task.context_id, undelivered) is None


def test_private_slack_origin_pins_only_new_owned_threads(controller):
    repo = controller[0]
    threads = ThreadRepository(repo.config.model_copy(update={"acme_demo": DEMO}))
    principal = str(uuid.uuid4())
    with connect(repo.config) as conn:
        conn.execute("INSERT INTO principals (principal_id) VALUES (%s)", (principal,))
    for team, channel, digest in [
        ("T001", "CREGULAR", None),
        ("T002", DEMO.channel_id, None),
        (DEMO.team_id, DEMO.channel_id, DEMO.binding()),
    ]:
        external = channel + ":" + str(uuid.uuid4())
        args = (principal, "cma", "slack", team, external)
        thread, _ = threads.get_or_create_surface_thread(*args)
        assert thread["initial_policy_digest"] == digest
        old, _ = ThreadRepository(
            repo.config.model_copy(update={"acme_demo": None})
        ).get_or_create_surface_thread(*args)
        assert old["thread_id"] == thread["thread_id"] and old["initial_policy_digest"] == digest
        if digest:
            msg = "slack:event:" + str(uuid.uuid4())
            threads.record_logical_send(str(thread["thread_id"]), "cma", msg)
            with pytest.raises(PolicyError, match="policy-owner-unavailable"):
                repo.thread_policy_binding(str(uuid.uuid4()), msg)
