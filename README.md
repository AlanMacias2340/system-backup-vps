# Backup Console

A backup management application with a React, Vite, and TypeScript frontend and a Python API. It lets an authenticated operator back up selected remote paths over SSH or selected tables from PostgreSQL, MySQL, and SQL Server.

## Project areas

- `frontend/` — Vite single-page application and backup workflow.
- `backend/` — FastAPI application, authentication, SSH/SFTP access, database adapters, and backup jobs.
- `data/backups/` — local destination for generated backup artifacts (kept out of version control). Source files remain on their remote SSH servers or databases.

## Local development

1. Create your local environment file and set a strong initial admin password, signing key, and SSH credential encryption key:

   ```sh
   cp .env.example .env
   ```

   Replace every `REPLACE_...` value. Generate `SSH_CREDENTIALS_KEY` with `python -c 'import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'`. Keep this key private and stable: saved SSH passwords and private keys, saved database passwords, and Google Drive credentials are encrypted with it, and cannot be decrypted if it is lost.

2. Start the API in a Python virtual environment:

   ```sh
   cd backend
   python -m venv .venv
   . .venv/bin/activate
   pip install -r requirements.txt
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```

3. In another terminal, install and start the frontend:

   ```sh
   cd frontend
   npm install
   npm run dev
   ```

   The Vite development server uses `http://localhost:8000` for the API by default. Set `VITE_API_BASE_URL` in `frontend/.env.local` to override it.

## Docker Compose

Compose runs the FastAPI service and an Nginx container that serves the built frontend and proxies `/api` requests. The API is private to the Compose network. Generated artifacts are stored in the persistent `backup_artifacts` volume, and SSH profiles are stored in `ssh_profile_data`.

After configuring `.env`, run `./update.sh` from the project directory to refresh base images and dependencies, build the app, run the backend health test, and start the system. The script leaves the services running in the background. If the configured web port is busy, pass another port, for example `WEB_PORT=8181 ./update.sh`. Use `docker compose logs -f` to watch the services and `docker compose down` to stop them.

1. Copy `.env.example` to `.env`, set the initial admin password and JWT key, and generate `SSH_CREDENTIALS_KEY` as described above. The API does not need local backup source mounts; remote file access is provided through each saved SSH/SFTP connection.

2. Build and start the stack:

   ```sh
   docker compose up --build -d
   ```

   Open `http://127.0.0.1:8080` on the Docker host. The web port binds to loopback by default. For remote access, place a TLS reverse proxy in front of `127.0.0.1:8080`. To use a different local port, set `WEB_PORT` in `.env`.

   The backend connects to databases outside this Compose stack. Enter an IP address or hostname reachable from the backend container. `host.docker.internal` is mapped to the Docker host for databases running directly on that host. Manual and scheduled backups use the same persistent FIFO job queue. Set `BACKUP_WORKERS` to cap simultaneous backup work (default `1`, maximum `16`) and `BACKUP_QUEUE_LIMIT` to cap waiting jobs (default `20`, maximum `1000`). With multiple workers, jobs are claimed in FIFO order but may finish in a different order. Run one API process per profile database.

   For remote filesystem backups, create an SSH profile in the UI with the server host/IP, port, username, and either its password or private key file. The private key is sent to the API over the app connection and saved encrypted in the persistent `ssh_profile_data` volume; `SSH_CREDENTIALS_KEY` in `.env` is required to decrypt it. The default web port binds to loopback; use HTTPS when exposing the UI remotely. The UI shows the server's SSH host-key fingerprint. Verify it with the server administrator over a trusted channel before confirming it; for example, on the server console run `sudo ssh-keygen -lf /etc/ssh/ssh_host_*.pub` and compare the matching SHA256 fingerprint. A fingerprint fetched over the network alone is not independent verification. The saved fingerprint is checked on every SSH connection. The API uses SFTP and does not run remote shell commands. Browsing starts at the SSH account's SFTP root and can select any path that account can access; use a restricted SFTP account or server-side chroot if you need to limit its reach.

## VPS Caddy site

This project can share a Docker network with an existing Caddy container. Set `CADDY_DOCKER_NETWORK` in `.env` to the network attached to that container. The frontend joins that network, and the Caddy site block in `deploy/caddy/Caddyfile.example` proxies to `frontend:80`. Keep `WEB_BIND_ADDRESS=127.0.0.1` and `WEB_PORT=8181` in `.env`. Point both DNS A/AAAA records at the VPS and allow inbound ports 80 and 443; Caddy obtains and renews HTTPS certificates automatically.

Add the site block from the template to the Caddyfile mounted in the existing Caddy container. Replace both example hostnames and preserve the other site blocks. Then connect the frontend to the shared network and reload Caddy:

```sh
docker compose up -d
docker exec <caddy-container> caddy validate --config /etc/caddy/Caddyfile
docker exec <caddy-container> caddy reload --config /etc/caddy/Caddyfile
```

Set `PUBLIC_APP_URL=https://your-domain.example` and `CORS_ORIGINS=https://your-domain.example,https://www.your-domain.example` in `.env`. Register the Google OAuth callback URI using the canonical URL shown under the Google Drive connection settings.

3. View logs or stop the services:

   ```sh
   docker compose logs -f
   docker compose down
   ```

## Scheduled backups and retention

After choosing remote files or database tables, save the selection as an hourly or daily schedule, choose its first run time, select local storage or Google Drive, and set the retention window. Schedule titles stay readable in the schedule list. Each scheduled archive uses a lowercase, hyphenated version of the title plus the UTC run time, producing a readable, distinct filename for each backup. The Schedules page shows the latest run’s progress log and lets the operator change the next run date and time. Retention starts at 1 hour or 1 day and can be set up to a maximum of 12 hours for hourly schedules or 7 days for daily schedules. The backend stores schedule state in the persistent profile database and encrypts scheduled database credentials with `SSH_CREDENTIALS_KEY`. SSH schedules reuse the selected saved SSH profile. Google Drive schedules require a connected account and create the selected folder path under that account; backups are uploaded there and retention removes expired Drive files after a newer backup succeeds. Local schedules keep files under `BACKUP_OUTPUT_DIR`. A schedule that became due while the API was down is queued once after restart; any additional missed intervals are coalesced. Queued work survives restart, while jobs interrupted during execution are marked failed for review. Manual backups are not pruned by schedule retention.

The login endpoint throttles repeated failures per client IP. If the app is exposed through a reverse proxy, configure that proxy to rate-limit login attempts as well and use HTTPS. Compose binds the web port to loopback by default and does not publish the API port.

## Google Drive connection

The Storage page lets the operator enter the Google OAuth client ID and client secret, then starts a Google account authorization flow. Enable the Drive API in Google Cloud, create a Web application OAuth client, and register the redirect URI shown on the Storage page. `PUBLIC_APP_URL` stays in the backend environment and is used to build that callback; its Compose default is `http://localhost:8080`. For local Vite development, set `PUBLIC_APP_URL=http://localhost:5173` so the callback passes through Vite's `/api` proxy.

The app requests the narrow `drive.file` scope. The backend encrypts the client secret and offline refresh token with `SSH_CREDENTIALS_KEY`; neither value is kept in browser storage. The OAuth callback and each Storage status check refresh the saved grant and make a minimal Drive API request before reporting the connection as active. Scheduled backups upload through resumable uploads. A typed destination path is created under the connected account when the first backup runs.

To select an existing folder anywhere in the connected account, configure Google Picker. In the same Google Cloud project as the Web application OAuth client:

1. Enable the Google Picker API.
2. Create an API key in APIs & Services → Credentials. Restrict its website origins to the app's origin and `https://docs.google.com/*`; the Picker iframe needs the Google Docs origin. Restrict the key to the Google Picker API and Drive API.
3. Find the numeric project number in IAM & Admin → Settings.
4. Set `GOOGLE_PICKER_API_KEY` and `GOOGLE_CLOUD_PROJECT_NUMBER` in the project `.env`, then restart the backend with `docker compose up -d --build backend`.

Picker uses the existing `drive.file` grant and lets the user grant this app access to the selected folder. The Picker includes Shared Drives, and uploads and retention work with folders selected there. The server returns a fresh short-lived access token only to authenticated app users when they open Picker; it does not save that token. The key is public in browser use, so keep its website and API restrictions enabled. Without Picker configuration, the app still offers a browser for folders already available to this app and accepts typed paths that it can create. Users can paste a Drive folder URL or ID; a folder that has not been granted to the app must first be selected in Picker. See Google's [Picker web guide](https://developers.google.com/workspace/drive/picker/guides/web-picker) for creating and restricting the Picker API key, [OAuth web-server flow](https://developers.google.com/identity/protocols/oauth2/web-server), [Drive scope guide](https://developers.google.com/workspace/drive/api/guides/api-specific-auth), and [app audience guidance](https://support.google.com/cloud/answer/15549945).

For an external OAuth app, Google's Testing publishing status expires authorizations after seven days; move the consent configuration out of Testing before relying on long-running scheduled Drive access.

   `docker compose down` keeps the backup and SSH profile volumes. `docker compose down -v` removes them, including saved SSH profiles and generated artifacts. The backend image includes PostgreSQL and MariaDB dump clients plus Microsoft ODBC Driver 18 for SQL Server; building the images requires access to the package registries.

## Initial admin account

The first admin identity is read from `.env` at API startup. `.env` is ignored by Git. Do not commit credentials, database passwords, generated backups, or a real signing key. For production, terminate HTTPS in a trusted reverse proxy, restrict network access to the API, and rotate the initial password after setting up a persistent identity store.

## Backup access and database support

SSH browsing and backups follow the access granted to the configured SSH/SFTP account. Use a dedicated restricted SFTP account or server-side chroot when remote access needs to be limited. Database and SSH backup output is written under `BACKUP_OUTPUT_DIR`. SSH passwords, keys, and scheduled database connection details are encrypted in the persistent profile database; generated backup files are stored in the backup volume.

Database credentials for one-time connections are sent per request, encrypted in queued job payloads with `SSH_CREDENTIALS_KEY`, and removed from the job record after completion or failure. Saved database profiles keep the password encrypted in the persistent profile database; the authenticated profile list never includes passwords. Full-database mode uses native dumps for PostgreSQL and MySQL. SQL Server exports every discovered base table as JSON Lines data, without schema, indexes, or constraints. PostgreSQL, MySQL, and SQL Server support depends on the corresponding Python driver and, where the selected backup adapter uses native tools, the relevant client utility being installed on the VPS. Confirm the selected database backup format and retention policy before production use.
