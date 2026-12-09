# Acme customer Doc

A Slack member asks for a summary of Acme’s rollout. The member can read the Doc. The bot can publish the summary to the private account channel. The thread owner can choose to post elsewhere under their own Slack identity.

The example policy uses synthetic IDs. The Doc is `acme-rollout-doc`, the account channel is `CACCTACME`, and the wider sales channel in the tests is `CSALESALL`. The configured account channel represents the Doc’s intended audience. Changing sharing in Google Drive does not update the policy. [Policy](appa.toml)

| Context | Action | Account | Decision |
| --- | --- | --- | --- |
| A | Read the rollout Doc | Service | Deny |
| A | Read the rollout Doc | Member | Allow and narrow the audience to the account channel |
| A | Post to the account channel | Bot | Allow with attribution |
| A | Post to sales | Bot | Deny |
| A | Post to sales | Member | Ask the owner through authority `me` |
| A | Append to the rollout Doc | Member | Ask the owner through authority `me` |
| B, fresh | Post to sales | Bot | Allow without attribution |

Each tool uses `select = "granted"`. Service appears first for the read. Only the member has the matching document grant. The scheduler persists the selected connection before evaluation, and the bot denial ends that invocation. Posting as the member requires a separate call and an `as-me` ruling on its exact arguments.

The policy lists `googledocs_get_document` under `[host_remedies].accept_narrowing`. This lets the helper accept a single native offer to narrow the audience, recheck the exact Doc read and persist the checkpoint. On a bot post, the host matches canonical Doc calls and delivered results against member execution and admitted-result digests from that context. Repeated reads of one Doc yield one source. With a Doc titled *Acme’s rollout doc* and an owner named Alex, the separate plain-text Slack context block reads

> Summarized from Acme’s rollout doc via Alex’s access.

An owner without a stored display name appears as “the thread owner”. DSQL stores routing metadata and digests. The document title and text come from canonical CMA history.

## Provider requests

The host sends `POST /api/v3.1/tools/execute/proxy` with the selected `user_id`, `connected_account_id`, `method`, `endpoint` and `body`. Composio reports the Docs toolkit base as `https://docs.googleapis.com/v1` and both Slack toolkit bases as `https://slack.com/api`.

| Tool | Toolkit | Relative operation and body |
| --- | --- | --- |
| `googledocs_get_document` | `googledocs` | `GET /documents/{document_id}`, `null` |
| `googledocs_insert_text` | `googledocs` | `POST /documents/{document_id}:batchUpdate`, one `insertText` with `endOfSegmentLocation: {}` and the reviewed text |
| `slackbot_send_message` | `slackbot` | `POST /chat.postMessage`, channel and text with Markdown and unfurling disabled. After a member read, a section carries the summary and a context block carries the attribution. The accessibility fallback includes both. |
| `slack_send_message` | `slack` | `POST /chat.postMessage`, channel and reviewed text with Markdown and unfurling disabled |

The tools read bounded body text from the default Docs tab and append at the end of that body. Slack requires an affirmative `ok` plus the requested channel and a timestamp. Bot and member connections use separate auth configs. [Composio proxy](https://docs.composio.dev/reference/sdk-reference/typescript/tools) · [Google Docs requests](https://developers.google.com/workspace/docs/api/reference/rest/v1/documents/request)

## Try it locally

```sh
npm run build:openappa
uv run --directory backend pytest tests/test_acme_customer_doc.py
npm run e2e -- --grep 'private Acme room'
```

The Slack ingress supplies the configured Doc and account-channel IDs with the owner’s request so a summary prompt can refer to Acme by name. Use a Slack channel mention to identify a different destination.

The local Slack recorder accepts a signed mention in synthetic workspace `T001`, channel `CACCTACME`. The browser test opens that conversation on Web, checks the member review, rejects a second Slack member and approves once despite duplicate delivery. The PostgreSQL tests exercise the scheduler and verify each proxy request. [Native tests](../../backend/tests/test_acme_customer_doc.py) · [Scheduler tests](../../backend/tests/integration/test_acme_customer_doc_postgres.py) · [Surface test](../../e2e/acme-customer-doc.spec.ts)

## Dev configuration

Set the optional Terraform object `acme_demo` to the verified `team_id`, private `channel_id` and seeded `document_id`. Register the owner’s Docs and Slack connections and the workspace service’s Slack bot connection with their respective toolkit slugs. Apply migrations 016 and 019 before updating the Lambdas and deploy the classic agent’s tool definitions with the coordinated release. Verify membership and posting rights in both channels before enabling the binding.

An authorized first Slack message in the designated room pins the rendered policy digest to its new application thread. Web access, retries and later turns use that binding. Linking an existing thread retains its original policy. Changing the configured policy or removing its configuration holds calls in a previously pinned conversation. Start a new thread for a new policy.

Address the app’s ingress bot when starting the conversation. The separate Composio-managed bot publishes the summary. Both bots need access to the private room. For API-only acceptance, the test member’s Slack app and bot metadata must match the pair trusted by ingress. A successful Composio member post proves outbound access only.


Provision the three Composio connections with consent from their account holders. Set `COMPOSIO_API_KEY` in the deployment environment for secret synchronization. The scheduler reads the key when `acme_demo` is configured. Register the connection IDs against the deployment database with the existing administrator CLI. Use the verified application principal that owns the thread for both member connections.

```sh
uv run --directory backend python -m managed_agents_app.operations connection-register \
  --kind member --principal-id "$THREAD_OWNER_PRINCIPAL" --toolkit googledocs \
  --composio-user-id "$MEMBER_OWNER" --connected-account-id "$MEMBER_DOCS_CONNECTION"
uv run --directory backend python -m managed_agents_app.operations connection-register \
  --kind member --principal-id "$THREAD_OWNER_PRINCIPAL" --toolkit slack \
  --composio-user-id "$MEMBER_OWNER" --connected-account-id "$MEMBER_SLACK_CONNECTION"
uv run --directory backend python -m managed_agents_app.operations connection-register \
  --kind service --toolkit slackbot --composio-user-id "$SERVICE_OWNER" \
  --connected-account-id "$BOT_SLACK_CONNECTION"
```
