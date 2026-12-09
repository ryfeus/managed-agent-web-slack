-- Identity/routing metadata only. Composio retains all provider credentials.
CREATE TABLE IF NOT EXISTS execution_connections (
    connection_id UUID PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('member', 'service')),
    principal_id UUID REFERENCES principals(principal_id),
    toolkit TEXT NOT NULL,
    composio_user_id TEXT NOT NULL,
    connected_account_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'disabled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK ((kind = 'member' AND principal_id IS NOT NULL) OR (kind = 'service' AND principal_id IS NULL)),
    UNIQUE (connected_account_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS execution_connections_member_active ON execution_connections (principal_id, toolkit) WHERE kind = 'member' AND status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS execution_connections_service_active ON execution_connections (toolkit) WHERE kind = 'service' AND status = 'active';
ALTER TABLE cma_tool_executions ADD COLUMN IF NOT EXISTS execute_as TEXT;
ALTER TABLE cma_tool_executions ADD COLUMN IF NOT EXISTS connection_id UUID;
