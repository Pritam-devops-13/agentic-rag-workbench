# Security

This repository targets a single developer's Docker Desktop environment. It is not a production deployment recipe.

Do not publish the existing Git history until its historical database backup is remediated. That backup contained user and session records, encrypted gateway secrets, traces, and spans. Removing the current file or adding an ignore rule does not remove prior versions. Revoke affected sessions, rotate provider and WorkOS credentials and encryption material as appropriate, and either sanitize the history or publish from a reviewed clean history. History changes require owner approval.

Keep `.env`, database dumps, uploaded documents, MLflow traces/artifacts and model files out of Git. The application image uses an allowlisted build context. Generate separate local passwords; do not reuse the throwaway integration-test credentials. WorkOS API keys and the Fernet cookie key are server-side credentials. MLflow's gateway passphrase must remain stable across restarts; rotate it using MLflow's supported migration procedure.

WorkOS verifies identity, email and organization membership; the application's role policy enforces tenant and ownership access. Browser mutations require a CSRF header. Use HTTPS and secure cookies outside loopback. JWT audience checking is conditional on `WORKOS_AUDIENCE`; configure it when your tokens carry an audience. WorkOS availability is needed for membership checks on authenticated requests. Redis quota failures are deliberately fail-open and are not a billing enforcement boundary.

`AUTH_ENABLED=false` grants local administrator behavior. Tenant document APIs still require a verified tenant; the bypass is for chat/agent experimentation. MLflow, Redis, PostgreSQL and monitoring endpoints are operator interfaces without application authentication. Published ports bind to 127.0.0.1, but other users/processes on the host may access them. The Compose database user is privileged enough to create extensions and schemas. MLflow workspaces and SQL tenant predicates are logical isolation, not separate security domains. Uploaded text and conversations can contain personal data; retention and output redaction do not erase historical traces or backups.

Ollama is a host service. If it must listen beyond loopback for Docker access, firewall port 11434 to the Docker host/bridge. Pattern-based guardrails have false positives and false negatives; they are not a complete defense against prompt injection.

For vulnerability reports, use GitHub's private vulnerability reporting feature after the repository owner enables it. Do not include credentials or personal data in public issues. No private reporting address or support SLA has been designated yet.
