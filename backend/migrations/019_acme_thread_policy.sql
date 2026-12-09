-- Pin the policy for new demo threads; NULL selects the existing default.
ALTER TABLE agent_threads ADD COLUMN IF NOT EXISTS initial_policy_digest TEXT;
