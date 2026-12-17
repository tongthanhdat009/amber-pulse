# VPS deployment

[Design and API contract](../architecture-and-ui-design.md) · [PostgreSQL and SSH setup](vps70-db-ssh-tunnel.md)

Use `/opt/orbit-echo` on vps70. Keep the existing `pg_data` volume. Store the PostgreSQL password, admin key and Gemini key in the server's mode-600 `.env`. The database and API bind to loopback on ports 5432 and 18070. The host's systemd service manages the existing Cloudflare connector and its credentials.

## Gemini access through brain-vps

The API and daily worker default to `GEMINI_MODEL=gemini-3.1-flash-lite`. Set `GEMINI_SSH_HOST` in the VPS `.env` to the verified SSH address of brain-vps. From `/opt/orbit-echo`, run `install -m 0644 deploy/compose.gemini.yml docker-compose.override.yml`. Keep [Dockerfile.ssh](../deploy/Dockerfile.ssh) under `deploy/`. Compose loads [the override](../deploy/compose.gemini.yml) for both the API and cron.

The Docker network resolves `generativelanguage.googleapis.com` to `gemini-ssh`. SSH forwards port 443 to that same hostname from brain-vps. The Gemini SDK verifies Google's TLS certificate end to end. Docker restarts the SSH client on exit, and SSH keepalives detect a lost connection.

The forwarding container reads `id_ed25519` and the pinned `known_hosts` from `/etc/orbit-echo/ssh` on vps70 as UID 17870. The directory is mode 700 and both files are mode 600. On brain-vps, the `optibot-forward` account accepts its dedicated public key from the vps70 address only. The SSH server restricts this account to local forwarding to `generativelanguage.googleapis.com:443` and disables login sessions.

To check the tunnel, run `docker compose ps gemini-ssh`, then ask the YouTube question in [OptiBot](https://optibot.jadt.io.vn) and open **Inspect .md**. The expected article ID is `360051014713`.

## Services and schedule

1. From `/opt/orbit-echo`, run `docker compose build gemini-ssh api job`. Use the same revision for the API and worker. Both apply migrations at startup by default. For an existing installation, run `docker compose run --rm -T job main.py` before replacing the API. Revision `0005` adds part numbers to `article_chunks`. This sync fills them from Gemini metadata and reuses indexed documents. Start the private services with `docker compose up -d db api`.
2. Give each deployment its own File Search store because Gemini searches the entire store. Leave `GEMINI_STORE_NAME` empty to create one on the first sync. Run `docker compose run --rm -T job main.py --prepare` to stage articles. With a configured key, run `docker compose run --rm -T job main.py` twice. A successful full scan (`MAX_ARTICLES=0`) also removes unpublished documents.
3. Run `mkdir -p logs` before installing [deploy/cron](../deploy/cron) as `/etc/cron.d/orbit-echo`. Install [deploy/logrotate](../deploy/logrotate) as `/etc/logrotate.d/orbit-echo`. Use mode 0644 for both files. Cron runs daily at 09:00 on the host (`Asia/Ho_Chi_Minh`, 02:00 UTC). A lock prevents overlapping runs. The one-hour timeout accommodates large updates such as the [17-minute migration](sync-evidence.md). The next worker marks an interrupted run as failed and reconciles indexed chunks. Check `logs/sync.log` for output. If the Gemini key is missing, the job records a failed sync and exits with code 1. Use `--prepare` explicitly to stage Markdown.
4. The published application route for `optibot.jadt.io.vn` points to `http://127.0.0.1:18070`. Leave the Compose `tunnel` profile disabled on this host.
5. Use one Uvicorn worker for the in-memory chat limits. Restarting the process resets the counters. Enter the admin key only in the sync dialog.

For a private preview from PowerShell, forward the host's loopback port.

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:127.0.0.1:18070 vps70
```

Open [OptiBot](http://127.0.0.1:18000). For offline UI fixtures use a separate development SQLite database and `python -m app.db.seed --mode demo`.

## Verify the deployment

1. Check [health](https://optibot.jadt.io.vn/api/health) for `database: "ok"`, `store_configured: true` and `chat_ready: true` after indexing. The [public assistant configuration](https://optibot.jadt.io.vn/api/config/assistant) exposes model, chunk settings, starter questions, article count and readiness. The system prompt stays on the backend. Ask the YouTube question to verify Gemini connectivity.
2. Open **Guide** in the top bar for tours of the workspace, chat, Knowledge Base and Sync Logs. In **Knowledge Base**, check the YouTube article. The worker splits Markdown into 400-word windows with a 60-word overlap by default. Each part maps to one File Search document. **Est. chunks** marks counts awaiting a complete set of published document mappings.
3. Open **Sync Logs** and select the repeat run immediately after successful indexing, such as [#8 after #7](sync-evidence.md). With unchanged sources and all uploads confirmed on the first run, expect `Uploaded: 0` and `Chunks embedded: 0`. An interrupted upload can add a recovered chunk on a later run with zero new uploads. Legacy runs retain `Estimated chunks embedded`.
4. **Copy public log URL** links to the latest completed non-demo run, even if you select an older run. The redacted text also includes up to five completed cron summaries in UTC. [Latest log](https://optibot.jadt.io.vn/api/sync/runs/latest/log)
