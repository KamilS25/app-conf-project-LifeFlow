\getenv life_database PGDATABASE
\getenv migration_password MIGRATION_PASSWORD
\getenv runtime_password RUNTIME_PASSWORD
\getenv backup_password BACKUP_PASSWORD

BEGIN;
SELECT pg_advisory_xact_lock(978136034);
SELECT 'CREATE ROLE lifeflow_migrator LOGIN' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifeflow_migrator') \gexec
SELECT 'CREATE ROLE lifeflow_runtime LOGIN' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifeflow_runtime') \gexec
SELECT 'CREATE ROLE lifeflow_backup LOGIN' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lifeflow_backup') \gexec
ALTER ROLE lifeflow_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'migration_password';
ALTER ROLE lifeflow_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'runtime_password';
ALTER ROLE lifeflow_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'backup_password';

REVOKE ALL ON DATABASE :"life_database" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"life_database" TO lifeflow_migrator, lifeflow_runtime, lifeflow_backup;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO lifeflow_migrator;
GRANT USAGE ON SCHEMA public TO lifeflow_runtime, lifeflow_backup;

-- Adopt deployed tables from the previous single-role setup. Table-owned sequences follow their owner.
SELECT format('ALTER TABLE public.%I OWNER TO lifeflow_migrator', tablename)
FROM pg_tables
WHERE schemaname = 'public'
  AND tablename IN ('alembic_version', 'users', 'login_sessions', 'tasks', 'goals', 'finance_transactions', 'auth_attempts', 'account_actions', 'account_mail', 'mfa_credentials', 'deleted_accounts')
  AND tableowner <> 'lifeflow_migrator' \gexec

SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO lifeflow_runtime', tablename)
FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version' \gexec
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO lifeflow_runtime;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO lifeflow_backup;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO lifeflow_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE lifeflow_migrator IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO lifeflow_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE lifeflow_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO lifeflow_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE lifeflow_migrator IN SCHEMA public
  GRANT SELECT ON TABLES TO lifeflow_backup;
ALTER DEFAULT PRIVILEGES FOR ROLE lifeflow_migrator IN SCHEMA public
  GRANT SELECT ON SEQUENCES TO lifeflow_backup;
COMMIT;
