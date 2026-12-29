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

The API is available at `http://localhost:8000`; interactive API documentation is at `/docs`. The `health` endpoint is public. All other API routes require the bearer token returned by `/api/auth/login`.

The API refuses to enable authentication with an unchanged sample credential: the admin password must be at least 12 characters, the JWT secret at least 32 characters, and both must not start with a recognized placeholder prefix.

## API routes

- `POST /api/auth/login` — checks the initial admin account from the environment.
- `POST /api/databases/tables` — connects to PostgreSQL, MySQL, or SQL Server and lists base tables.
- `POST /api/ssh/host-key` — retrieves the server fingerprint without sending login credentials.
- `POST /api/ssh/connections` — verifies and saves a password- or private-key-based SFTP profile.
- `GET /api/ssh/connections` and `DELETE /api/ssh/connections/{id}` — list or delete saved profiles.
- `GET /api/ssh/connections/{id}/files?path=<remote-path>` — lists a remote directory using that profile's SFTP permissions.
- `POST /api/backups` — queues a selected-table database backup or an SSH file backup and returns a job.
- `GET /api/backups` — lists the most recent in-memory jobs.
- `GET /api/backups/{id}/download` — downloads a completed backup.
- `POST /api/schedules` and `GET /api/schedules` — save and list encrypted hourly or daily backup configurations.
- `PATCH /api/schedules/{id}` and `DELETE /api/schedules/{id}` — pause/resume or remove a schedule.

Jobs and status are held in memory for this starter. Restarting the API clears the job list. Backup artifacts stay in `BACKUP_OUTPUT_DIR` until an operator removes them. Each backup job enforces mode `0700` on that directory so other local users cannot traverse the stored artifacts; deploy it on a filesystem with appropriate owner and access controls.

## Backup formats

- Remote files and directories are stored in a ZIP archive through SFTP. The SSH account controls which remote paths are accessible; symlinks are skipped. Use a restricted SFTP account or server-side chroot when remote access needs to be limited.
- PostgreSQL backups use `pg_dump` in custom format (`.dump`) and require the `pg_dump` executable on the API host. Set `PG_DUMP_BIN` to a custom path if needed.
- MySQL backups use `mysqldump` (`.sql`) and require that executable. Set `MYSQLDUMP_BIN` to a custom path if needed.
- SQL Server backups are selected-table data exports in JSON Lines files inside a ZIP. Each file includes column names and each row as JSON. This is not a full schema, index, constraint, or database backup. `pyodbc` and a compatible Microsoft ODBC driver must be installed on the API host. The export can be large; it streams rows in batches.
- Scheduled backups retain successful artifacts within the configured time window: 1–12 hours for hourly schedules and 1–7 days for daily schedules. Older artifacts are deleted only after a new scheduled backup completes; manual backups are not subject to schedule retention.

SQL Server connections encrypt traffic and validate the server certificate by default. Set `SQLSERVER_TRUST_SERVER_CERTIFICATE=true` only when connecting to a server whose certificate cannot be validated.

Database host, login, and password are supplied per request and are not written to the job record. PostgreSQL and MySQL native tools receive passwords through environment variables rather than command-line arguments. Use TLS/database network controls and restrict access to this API to trusted operators. Configure `CORS_ORIGINS` for the actual frontend origin.

