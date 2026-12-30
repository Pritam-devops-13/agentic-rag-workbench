-- The library is preloaded by docker-compose.monitoring.yml. Creating the
-- extension exposes its statistics views in the application database.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
