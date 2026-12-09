import { test, expect, login } from './helpers/fixtures';
import { control, drain, state } from './helpers/api';
import { inject, interaction, mention } from './helpers/slack';

test('private Acme room pins member review across Web reload and rejects another Slack member', async ({ page, request }) => {
    const channel = 'CACCTACME';
    await control(request, 'a2a/script', { prompt: 'post as me', events: [
        { id: 'member-sales', type: 'agent.custom_tool_use', name: 'slack_send_message', input: { channel: 'CSALESALL', text: 'Synthetic rollout' } },
        { type: 'session.status_idle', stop_reason: { type: 'requires_action', event_ids: ['member-sales'] } },
    ] });
    await inject(request, mention('post as me', { channel }));
    await expect.poll(async () => {
        await drain(request);
        return (await state(request)).database.cma_input_requests[0]?.review_authority;
    }).toBe('me');
    const pending = await state(request);
    const thread = pending.database.agent_threads[0];
    expect(thread.initial_policy_digest).toMatch(/^[0-9a-f]{64}$/);
    const row = pending.database.cma_input_requests[0];
    const card = pending.slack.messages.find((m: { blocks?: object[] }) =>
        JSON.stringify(m.blocks)?.includes('agent_tool_allow'));
    await login(page, thread.thread_id);
    await page.reload();
    await expect(page.locator('.interrupt-panel')).toContainText('Thread owner account');
    await expect(page.locator('.interrupt-panel')).toContainText('as-me');
    const value = JSON.stringify({ taskId: row.task_id, requestId: row.request_id });
    const action = { ...interaction('agent_tool_allow', card.ts, value), channel: { id: channel } };
    await inject(request, { ...action, user: { id: 'U002' } }, true);
    await drain(request);
    expect((await state(request)).composio_calls).toEqual([]);
    await inject(request, action, true);
    await inject(request, action, true);
    await expect.poll(async () => {
        await drain(request);
        return (await state(request)).composio_calls;
    }).toEqual([['fake-member', 'fake-member-slack', 'POST', '/chat.postMessage']]);
    await expect(page.locator('.interrupt-panel')).toHaveCount(0);
});
