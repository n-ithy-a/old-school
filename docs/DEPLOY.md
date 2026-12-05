# EC2 deployment

Target: Ubuntu 24.04 at `13.234.32.226`, with Docker Compose, 8 GB RAM and 4 GB swap. The host has no GPU; it serves the prepared snapshot and is not used for live corpus extraction. The production Compose file publishes only the web app on port 3000 and API on port 8000. PostgreSQL and MongoDB stay on the internal Compose network.

## Package on Windows

From PowerShell, run the requested archive command:

```powershell
tar -czf C:\Hackathon\echo.tgz --exclude=node_modules --exclude=.next --exclude=.venv --exclude=.git --exclude=__pycache__ -C C:\Hackathon old-school
```

The archive includes `.env`, `dataset/`, `demo/snapshot.sql`, and `backend/.cache/llm/`. It contains the Groq key and review tokens from `.env`; store and transfer it as a secret, and do not share it or commit it.

## Upload and start on EC2

Upload the archive from Windows:

```powershell
scp -i C:\Users\Vichu\.ssh\ECHO.pem C:\Hackathon\echo.tgz ubuntu@13.234.32.226:~/
```

SSH to the server, unpack it, set the public host and database password in `.env`, then run setup:

```bash
tar -xzf echo.tgz
cd old-school
nano .env
# Set PUBLIC_HOST=13.234.32.226 and choose a strong POSTGRES_PASSWORD.
bash deploy/setup.sh
```

`PUBLIC_HOST` configures both the browser's API URL at frontend build time and the backend CORS/review origin. `deploy/setup.sh` builds and starts services, waits for health, runs migrations, restores `demo/snapshot.sql` only when the database has no workspaces, checks the Groq key and configured models, and prints the app URL. It is safe to re-run: an initialized database is preserved.

The SQL dump and `backend/.cache/llm/` are a paired demo snapshot: the SQL contains the workspace state, and the separately bundled disk cache contains successful model responses. A fresh host with no cache directory can still boot, but the first uncached Ask may call Groq.

## Change the Groq key

Edit `.env` on the server and replace `GROQ_API_KEY`, then recreate only the API container. This reads the new key without rebuilding the image or deleting data:

```bash
docker compose -f docker-compose.prod.yml up -d --force-recreate backend
```

No key rotation is performed by Echo. Ask returns source citations if the key is invalid or the daily limit is reached.

## GitHub issues webhook

GitHub must reach the API from the internet, so the webhook uses the EC2 public address, not `localhost`: Payload URL `http://<PUBLIC_HOST>:8000/webhooks/github` (the instance's public IP or DNS name; port 8000 must be open in the security group), content type `application/json`, secret = `GITHUB_WEBHOOK_SECRET`, events **Issues** and **Issue comments**. After setting `GITHUB_TOKEN`, `GITHUB_REPO` and `GITHUB_WEBHOOK_SECRET` in `.env`, recreate the API and the sync worker, then sync once:

```bash
docker compose -f docker-compose.prod.yml up -d --force-recreate backend github-sync
docker compose -f docker-compose.prod.yml exec -T backend python -m app.ingest github --workspace WORKSPACE_ID
```

The public IP changes when the instance is stopped and started; update the webhook URL then. GitHub's "Recent Deliveries" tab shows 202 for accepted events and 401 for a secret mismatch. Without the webhook, `github-sync` still picks up changes every `GITHUB_SYNC_MINUTES`.

## Update after code changes

Re-run the Windows packaging and upload commands above, then on EC2:

```bash
cd old-school
bash deploy/setup.sh
```

The same `.env` and existing Docker volumes remain on the extracted host directory. Keep any replacement archive private because it contains `.env`.

## Stop the demo

Stop or terminate the EC2 instance in the AWS EC2 console. Review EBS volumes separately if you want the database to persist after instance termination.

## Local production Compose check

For a localhost dry run, set `PUBLIC_HOST=localhost` and `POSTGRES_PASSWORD` in `.env`, then run `docker compose -f docker-compose.prod.yml up -d --build`. Verify the pages at `http://localhost:3000`, `http://localhost:8000/health`, and `http://localhost:8000/health/llm`. `bash deploy/setup.sh` restores the SQL and uses the bundled cache when the production database is empty.
