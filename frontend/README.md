# Vaultline frontend

The frontend is a client rendered React + TypeScript app built with Vite. It uses React Router for the login and dashboard routes, TanStack Query for API data, and Lucide icons.

## Development

```sh
npm install
cp .env.example .env.local
npm run dev
```

The Vite development server proxies `/api` requests to `http://127.0.0.1:8000`. Set `VITE_API_BASE_URL` when the Python API is hosted elsewhere. Vite environment values are public to browser code; do not put credentials or secrets in them.

## API contract

The client expects the Python API to provide:

- `POST /api/auth/login` with `{ "username", "password" }`, returning `{ "access_token", "token_type", "expires_at" }`. The browser signs out when the token expires; the lifetime is configured with `ACCESS_TOKEN_MINUTES`.
- `POST /api/databases/tables` with `{ "engine", "host", "port", "database", "username", "password", "schema?" }`, returning `{ "tables": [{ "name", "schema?" }] }`.
- `GET /api/backups` returning `{ "jobs": [...] }` (a raw job array is also accepted), plus authenticated `GET /api/backups/{id}` for job status and recent progress messages.
- `POST /api/backups` with `{ "kind": "database", "engine", "host", "port", "database", "username", "password", "schema?", "tables": [{ "name", "schema?" }] }` or `{ "kind": "ssh", "connection_id", "paths": [...] }`.
- `POST /api/schedules` with `{ "name", "storage_type": "local" | "google_drive", "destination_folder", "frequency": "hourly" | "daily", "start_at", "retention_period", "backup": <backup request> }`, plus authenticated `GET`, `PATCH`, and `DELETE /api/schedules` routes for schedule management. `PATCH /api/schedules/{id}` accepts either `{ "enabled": boolean }` or `{ "next_run_at": <timezone-aware ISO datetime> }`. The destination folder is relative to the selected storage. Retention is 1–12 hours for hourly schedules and 1–7 days for daily schedules.
- `POST /api/ssh/host-key` with `{ "host", "port" }`, returning `{ "fingerprint" }`.
- `POST /api/ssh/connections` with `{ "name", "host", "port", "username", "auth_method", "password?", "private_key?", "passphrase?", "host_key_fingerprint" }`, returning saved connection metadata. Browsing starts from the SFTP root and is limited by the SSH account's remote permissions.
- `GET /api/ssh/connections` returning metadata only; `DELETE /api/ssh/connections/{id}` removes a saved profile.
- `GET /api/ssh/connections/{id}/files?path=<remote-path>` returning `{ "current_path", "entries": [...] }`.
- `POST /api/backups` with `{ "kind": "ssh", "connection_id", "paths": [...] }` for saved remote connections.
- `GET /api/backups/{id}/download` for downloading a completed ZIP archive with the bearer token.

The UI sends `postgres`, `mysql`, or `sqlserver` for the `engine` value. Database credentials are held in page memory and included in the table discovery and backup requests; they are not written to frontend storage. The access token is held in `sessionStorage` for the active browser tab and is cleared automatically at its expiration time.

Manual backups remain on the creation page until the job completes, then the browser downloads the ZIP archive automatically. The processing button and recent activity list update from the job's server-reported progress. Scheduled backups can use local storage under `BACKUP_OUTPUT_DIR` or the connected Google Drive account.

For SSH profiles, the UI requires the user to confirm the host-key fingerprint out of band before saving. Passwords, private-key text, and key passphrases are sent only in the profile creation request; they are kept out of React Query and browser storage and cleared from component state after save or cancel. Private-key uploads are read as text in the browser. Supported formats are OpenSSH or PEM private keys for RSA, ECDSA, and Ed25519; PuTTY `.ppk` keys are not supported.

## Production deployment

Serve the frontend and API behind HTTPS, usually through a reverse proxy. Configure `VITE_API_BASE_URL` to the HTTPS API origin when the API is on another host, configure the API's CORS allowlist for the frontend origin, and route unknown frontend paths back to `index.html` for React Router. `VITE_API_BASE_URL` is compiled into browser code and must never contain a secret.
