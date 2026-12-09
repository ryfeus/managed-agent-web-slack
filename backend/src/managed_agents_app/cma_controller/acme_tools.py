"""Google Docs and Slack operations over host-selected Composio connections."""

import json
from typing import Annotated, Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from managed_agents_app.cma_controller.composio import ComposioPort, ComposioRejected
from managed_agents_app.cma_controller.custom_tools import (
    MAX_TOOL_BYTES,
    RegisteredTool,
    ToolContext,
    ToolResult,
)

DocumentId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,256}$")]
ChannelId = Annotated[str, StringConstraints(pattern=r"^[CG][A-Z0-9]{2,31}$")]


class GetDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: DocumentId


class InsertText(GetDocument):
    text: str = Field(min_length=1, max_length=12000)


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel: ChannelId
    text: str = Field(min_length=1, max_length=3000)


def document_text(elements: list[Any]) -> str:
    """Read body text in document order, including paragraphs inside tables."""
    parts = []
    for element in elements:
        if "paragraph" in element:
            for item in element["paragraph"]["elements"]:
                if "textRun" in item:
                    parts.append(item["textRun"]["content"])
        elif "table" in element:
            for row in element["table"]["tableRows"]:
                for cell in row["tableCells"]:
                    parts.append(document_text(cell["content"]))
        elif "tableOfContents" in element:
            parts.append(document_text(element["tableOfContents"]["content"]))
    return "".join(parts)


def acme_tools(port: ComposioPort) -> tuple[RegisteredTool, ...]:
    async def docs(args: BaseModel, ctx: ToolContext) -> ToolResult:
        if not isinstance(args, GetDocument) or not ctx.identity or ctx.identity.kind != "member":
            return ToolResult.failure()
        path = "/documents/" + quote(args.document_id, safe="")
        try:
            if isinstance(args, InsertText):
                response = await port.proxy(
                    ctx.identity,
                    "POST",
                    path + ":batchUpdate",
                    {"requests": [{"insertText": {"endOfSegmentLocation": {}, "text": args.text}}]},
                )
            else:
                response = await port.proxy(ctx.identity, "GET", path)
        except ComposioRejected:
            return ToolResult.failure()
        if 400 <= response.status < 500:
            return ToolResult.failure()
        data = response.body
        if (
            not 200 <= response.status < 300
            or not isinstance(data, dict)
            or data.get("documentId") != args.document_id
        ):
            raise ValueError("Unexpected Docs response")
        if isinstance(args, InsertText):
            if data.get("replies") != [{}]:
                raise ValueError("Unconfirmed Docs update")
            return ToolResult(json.dumps({"document_id": args.document_id, "inserted": True}))
        if not isinstance(data.get("title"), str):
            raise ValueError("Missing document title")
        text = json.dumps(
            {
                "document_id": args.document_id,
                "title": data["title"],
                "text": document_text(data["body"]["content"]),
            },
            ensure_ascii=False,
        )
        return ToolResult(text) if len(text.encode()) <= MAX_TOOL_BYTES else ToolResult.failure()

    async def post(args: BaseModel, ctx: ToolContext, *, bot: bool) -> ToolResult:
        if (
            not isinstance(args, SendMessage)
            or not ctx.identity
            or ctx.identity.kind != ("service" if bot else "member")
        ):
            return ToolResult.failure()
        body: dict[str, Any] = {
            "channel": args.channel,
            "text": args.text,
            "unfurl_links": False,
            "unfurl_media": False,
            "mrkdwn": False,
        }
        if bot and ctx.provenance:
            body["text"] += "\n\n" + ctx.provenance
            body["blocks"] = [
                {"type": "section", "text": {"type": "plain_text", "text": args.text}},
                {"type": "context", "elements": [{"type": "plain_text", "text": ctx.provenance}]},
            ]
        try:
            response = await port.proxy(ctx.identity, "POST", "/chat.postMessage", body)
        except ComposioRejected:
            return ToolResult.failure()
        data = response.body
        if 400 <= response.status < 500 or (isinstance(data, dict) and data.get("ok") is False):
            return ToolResult.failure()
        if (
            not 200 <= response.status < 300
            or not isinstance(data, dict)
            or data.get("ok") is not True
            or data.get("channel") != args.channel
            or not isinstance(data.get("ts"), str)
        ):
            raise ValueError("Unconfirmed Slack post")
        return ToolResult(json.dumps({"channel": args.channel, "ts": data["ts"]}))

    async def bot_post(args: BaseModel, ctx: ToolContext) -> ToolResult:
        return await post(args, ctx, bot=True)

    async def member_post(args: BaseModel, ctx: ToolContext) -> ToolResult:
        return await post(args, ctx, bot=False)

    return (
        RegisteredTool("googledocs_get_document", GetDocument, docs, "googledocs"),
        RegisteredTool("googledocs_insert_text", InsertText, docs, "googledocs"),
        RegisteredTool("slackbot_send_message", SendMessage, bot_post, "slackbot"),
        RegisteredTool("slack_send_message", SendMessage, member_post, "slack"),
    )
