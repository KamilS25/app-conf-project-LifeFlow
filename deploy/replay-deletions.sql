BEGIN;
CREATE TEMP TABLE erased_accounts (id uuid NOT NULL) ON COMMIT DROP;
\copy erased_accounts FROM pstdin
DELETE FROM tasks WHERE owner_id IN (SELECT id FROM users WHERE account_uuid IN (SELECT id FROM erased_accounts));
DELETE FROM finance_transactions WHERE owner_id IN (SELECT id FROM users WHERE account_uuid IN (SELECT id FROM erased_accounts));
DELETE FROM goals WHERE owner_id IN (SELECT id FROM users WHERE account_uuid IN (SELECT id FROM erased_accounts));
DELETE FROM users WHERE account_uuid IN (SELECT id FROM erased_accounts);
INSERT INTO deleted_accounts (account_uuid, deleted_at)
SELECT DISTINCT id, now() FROM erased_accounts ON CONFLICT DO NOTHING;
-- User sessions and pending links must be reissued after restoration.
TRUNCATE login_sessions, account_actions;
COMMIT;
