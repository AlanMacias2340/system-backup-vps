# Backend

FastAPI service for the backup manager. It reads `backend/.env` first and then the project root `.env`; shell environment variables take precedence. Relative `BACKUP_OUTPUT_DIR` paths are resolved from the project root.

## Run locally

From the project root, copy `.env.example` to `.env`, replace the admin password and JWT secret, install the API dependencies, then run:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
uvicorn app.main:app --app-dir backend --reload
```

The API is available at `http://localhost:8000`; interactive API documentation is at `/docs`. The `health` endpoint is public. Operational API routes require the bearer token returned by `/api/auth/login`. Google's Drive OAuth callback is public and protected by a one-time server-side state value.

The API refuses to enable authentication with an unchanged sample credential: the admin password must be at least 12 characters, the JWT secret at least 32 characters, and both must not start with a recognized placeholder prefix.

## API routes

- `POST /api/auth/login` — checks the initial admin account from the environment.
- `GET` and `POST /api/databases/connections`, `POST /api/databases/connections/{id}/load`, `PUT` and `DELETE /api/databases/connections/{id}` — list, save, load, update, or delete database connection profiles. The list omits passwords; loading returns its password only to the authenticated operator and disables response caching.
- `POST /api/databases/tables` — connects to PostgreSQL, MySQL, or SQL Server and lists base tables.
- `POST /api/ssh/host-key` — retrieves the server fingerprint without sending login credentials.
- `POST /api/ssh/connections` — verifies and saves a password- or private-key-based SFTP profile.
- `GET /api/ssh/connections` and `DELETE /api/ssh/connections/{id}` — list or delete saved profiles.
- `GET /api/ssh/connections/{id}/files?path=<remote-path>` — lists a remote directory using that profile's SFTP permissions.
- `GET /api/storage/google-drive` — returns Google Drive OAuth configuration and connection status.
- `POST /api/storage/google-drive/configuration` — saves the Google OAuth client ID and encrypted client secret.
- `POST /api/storage/google-drive/authorize` — starts a Google OAuth authorization flow for the authenticated operator.
- `GET /api/storage/google-drive/callback` — receives Google's OAuth response and stores the encrypted refresh token.
- `DELETE /api/storage/google-drive` — removes the saved Google Drive authorization.
- `POST /api/backups` — queues a full-database or selected-table database backup, or an SSH file backup, and returns a job.
- `GET /api/backups` — lists the most recent persisted backup jobs.
- `GET /api/backups/{id}` — returns the current state and recent progress messages for one job.
- `GET /api/backups/{id}/download` — downloads a completed ZIP archive.
- `POST /api/schedules` and `GET /api/schedules` — save and list encrypted hourly or daily backup configurations, including local or Google Drive storage and its destination folder.
- `PATCH /api/schedules/{id}` and `DELETE /api/schedules/{id}` — pause/resume or remove a schedule.

Login tokens are signed JWTs with an expiration set by `ACCESS_TOKEN_MINUTES` (30 minutes in `.env.example`). The frontend clears the session at that time, and the API rejects expired tokens on every authenticated request.

Backup progress is logged as `backup_progress` audit events with a job ID and stage. The authenticated job-status response includes the latest progress message and a short recent progress log for the creation screen.

Manual and scheduled jobs share one persistent FIFO queue in the encrypted profile database. `BACKUP_WORKERS` controls how many jobs can run at once (default `1`, allowed `1`–`16`); `BACKUP_QUEUE_LIMIT` controls how many jobs may wait (default `20`, allowed `1`–`1000`). FIFO controls claim/start order; with multiple workers, completion order can differ. Queued request data is encrypted with `SSH_CREDENTIALS_KEY` and cleared after the job reaches a terminal state. Queued jobs remain queued across an API restart; jobs that were running during a restart are recorded as failed so a partial backup is not silently repeated. Run a single API process against this database. Local backup artifacts stay in `BACKUP_OUTPUT_DIR` until an operator removes them. Each backup job enforces mode `0700` on that directory so other local users cannot traverse the stored artifacts; deploy it on a filesystem with appropriate owner and access controls. Scheduled Google Drive artifacts are stored in the selected Drive folder.

## Backup formats

- Every downloadable backup is a ZIP archive. SSH backups include only the selected file or folder and its contents; selected files appear at the archive root, and selected folders retain their own name without their remote parent path. The SSH account controls which remote paths are accessible; symlinks are skipped. Use a restricted SFTP account or server-side chroot when remote access needs to be limited.
- PostgreSQL backups use `pg_dump` in custom format (`.dump`) inside the ZIP and require the `pg_dump` executable on the API host. Set `PG_DUMP_BIN` to a custom path if needed.
- MySQL backups use `mysqldump` (`.sql`) inside the ZIP and require that executable. Set `MYSQLDUMP_BIN` to a custom path if needed.
- PostgreSQL and MySQL full-database mode include the whole database (or the requested PostgreSQL schema) in the native dump. Selected-table mode includes only the chosen tables.
- SQL Server backups export selected tables, or every discovered base table in full-database mode, as JSON Lines files inside a ZIP. Each file includes column names and each row as JSON. SQL Server output does not include schema, indexes, or constraints and is not a native `.bak` file. `pyodbc` and a compatible Microsoft ODBC driver must be installed on the API host. The export can be large; it streams rows in batches.
- Scheduled backups retain successful artifacts within the configured time window: 1–12 hours for hourly schedules and 1–7 days for daily schedules. Older artifacts are deleted only after a new scheduled backup completes; manual backups are not subject to schedule retention.
- Local schedule destinations are relative folders inside `BACKUP_OUTPUT_DIR`; Google Drive destinations are relative folder paths created in the connected Drive account. Absolute paths and parent-directory traversal are rejected.

SQL Server connections encrypt traffic and validate the server certificate by default. Set `SQLSERVER_TRUST_SERVER_CERTIFICATE=true` only when connecting to a server whose certificate cannot be validated.

One-time database host, login, and password values are supplied per request and are not written to the job record. Saved database profile passwords are encrypted at rest with `SSH_CREDENTIALS_KEY`. PostgreSQL and MySQL native tools receive passwords through environment variables rather than command-line arguments. Use TLS/database network controls and restrict access to this API to trusted operators. Configure `CORS_ORIGINS` for the actual frontend origin.

