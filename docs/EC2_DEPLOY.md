# Deploying Echo on AWS EC2 (Free Tier)

AWS EC2 Free Tier (`t2.micro` / `t3.micro`) includes **1 GB RAM**. Running PostgreSQL, MongoDB, FastAPI + FastEmbed, and the Next.js build in Docker requires **swap space** and exposing your EC2 instance's public IP/domain to both the frontend (`NEXT_PUBLIC_API_URL`) and backend CORS (`ECHO_REVIEW_ORIGIN`).

## 1. EC2 Instance & Security Group Checklist

- **AMI:** Ubuntu Server 24.04 LTS / 22.04 LTS or Amazon Linux 2023
- **Storage:** Allocate **20–30 GB gp3** EBS root volume (Free Tier includes up to 30 GB; Docker images + FastEmbed weights need ~8–10 GB)
- **Security Group Inbound Rules:**
  - `22` (SSH) — Your IP
  - `3000` (TCP) — Your IP (or `0.0.0.0/0` for demo access to the Echo UI)
  - `8000` (TCP) — Your IP (or `0.0.0.0/0` so your browser can reach the Echo API)

## 2. Clone & Run the Setup Script

SSH into your EC2 instance, clone the repository, and run the setup script:

```sh
git clone -b final https://github.com/n-ithy-a/old-school.git
cd old-school
bash scripts/ec2-setup.sh
```

What `scripts/ec2-setup.sh` does:
1. Creates and enables a **4 GB swapfile** (`/swapfile`) so builds and FastEmbed don't hit out-of-memory errors on 1 GB RAM.
2. Installs **Docker** and the **Docker Compose v2** plugin (if missing).
3. Auto-detects your EC2 public IPv4 (via IMDSv2, or pass `--host your.domain.com`) and sets `PUBLIC_HOST`, `NEXT_PUBLIC_API_URL`, and `ECHO_REVIEW_ORIGIN` in `.env`.

If Docker was just installed, refresh your group membership before running `docker`:

```sh
newgrp docker
```

## 3. Configure `.env`

Edit `.env` (`nano .env`) and set your API key and at least one workspace review token:

```dotenv
GROQ_API_KEY=gsk_...
ECHO_REVIEW_TOKENS={"my-secret-review-token":{"workspace_id":"demo","groups":[],"admin":true}}
```

> [!IMPORTANT]
> If you change `PUBLIC_HOST` or `NEXT_PUBLIC_API_URL` later, rebuild the frontend container (`docker compose up --build -d frontend`) because Next.js embeds `NEXT_PUBLIC_API_URL` at build time.

## 4. Start the Project

**Option A — Full stack** (includes MongoDB + background sync & GitHub workers):

```sh
docker compose up --build -d
```

**Option B — Low-memory core** (recommended on `t2.micro`/`t3.micro` if you don't need live MongoDB change streams or the GitHub issue worker):

```sh
docker compose up --build -d postgres backend frontend
```

## 5. Create a Workspace & Verify

Check service health:

```sh
docker compose ps
curl -s http://localhost:8000/health
```

Create a workspace matching the `workspace_id` in `ECHO_REVIEW_TOKENS` (or create one and update `ECHO_REVIEW_TOKENS`):

```sh
docker compose exec -T backend python -m app.ingest create-workspace "Demo Company"
```

Then open `http://<YOUR_EC2_PUBLIC_IP>:3000` in your browser and sign in with your review token.
