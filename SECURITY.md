# Security

This file records the security review of the DSE Share Analysis Portal: what was checked, what was found and fixed,
how to repeat the checks, how to harden a deployment, and how to report a problem.

Last full review: **2026-12-16** (code at the commit that added this file).

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on the repository page
(<https://github.com/ahmmadhossain/DSE-Share-Analysis-Portal/security/advisories/new>). Include what you found, how to
reproduce it and what an attacker could do with it. You should get an answer within a week.

## Findings of the 2026-12-16 review

| # | Severity | Area | Finding | Status |
|---|----------|------|---------|--------|
| 1 | High | Access control | The web UI and the REST API had no authentication. On a server reachable from the internet (the Oracle deployment publishes port 8501), anyone could upload or download data files, start DSE updates, retrain the model, and read or change the watchlist, trade journal and saved screens. | **Fixed, opt-in**: `UI_PASSWORD` (sign-in page on every UI page) and `API_KEY` (X-API-Key header on every API request). Both default to off, so nothing changes until you set them. **Set both on any public server.** |
| 2 | High | SSRF | `POST /api/v1/data/import-url` downloaded any `https://` URL, and urllib followed redirects to any host or scheme. A caller could make the server request localhost services, the private network or the cloud metadata endpoint (169.254.169.254). | **Fixed**: `services/safe_fetch.py` accepts https only, no credentials in the URL, every resolved address must be public, and each redirect is checked again. Also applies to `DSE_CSV_URL`. `ALLOW_PRIVATE_IMPORT_URLS=true` allows LAN hosts. |
| 3 | High | Dependencies | Known CVEs (pip-audit) in starlette 0.41.3 (via fastapi 0.115.6), python-multipart 0.0.20, streamlit 1.41.1, requests 2.32.3, pillow 11.3.0 (via streamlit) and pytest 8.3.4 (dev only). Several are denial-of-service bugs in request and multipart parsing, which this API exposes. | **Fixed**: fastapi 0.168.1 (starlette 1.x), uvicorn 0.58.0, python-multipart 0.0.34, streamlit 1.68.0, requests 2.34.2, pillow 13.0.0, pytest 9.0.3. pip-audit now reports no known vulnerabilities in any requirements file. |
| 4 | Medium | Denial of service | `.gz` and `.zip` uploads were unpacked with no size limit; a small archive can expand to many GB (decompression bomb) and fill the disk. | **Fixed**: unpacking stops at `MAX_UNPACKED_BYTES` (default 1 GB; the full `dse_data.csv` is ~90 MB) with a 422, and the partial file is removed. |
| 5 | Medium | Exposure | The development `docker-compose.yml` published the unauthenticated API (port 8000) on every network interface. | **Fixed**: published on `127.0.0.1` by default (`BACKEND_BIND`). The UI reaches it over the compose network. |
| 6 | Medium | Base image | `python:3.12.8-slim` was eight patch releases behind. | **Fixed**: `python:3.12.16-slim` in all four Dockerfiles. |
| 7 | Medium | CI/CD | Deploy workflow: `workflow_run` also fires for a pull request from a fork whose branch is named `main`; no SSH host key check; `DEPLOY_PATH` pasted into the remote script. Workflows had the default token scope and actions referenced by movable tags. | **Fixed**: deploy only for a push to this repository; optional `DEPLOY_HOST_FINGERPRINT`; `DEPLOY_PATH` passed as an environment variable; `permissions: contents: read`; actions pinned to commit SHAs. |
| 8 | Low | Containers | Containers could gain privileges through setuid binaries and kept Docker's default Linux capabilities. | **Fixed**: `no-new-privileges` and `cap_drop: [ALL]` on every service (they already ran as uid 1000). |
| 9 | Low | Static analysis | bandit: 11 × B608 (SQL built with f-strings), 4 × B310 (urlopen), 1 × B324 (SHA-1). | **Reviewed**: every f-string SQL interpolates only constant table/column names or `?` placeholders, all values are bound parameters, so no SQL injection. urlopen URLs come from operator settings. The SHA-1 is a de-duplication key (`usedforsecurity=False`). Marked `# nosec` so any new case is flagged. |
| 10 | Info | Secrets | gitleaks over all 139 commits of the history: no secrets. No secret is needed to run the project; `.env` is git- and docker-ignored. | OK |
| 11 | Info | Deserialization | The model is loaded with `joblib.load` (pickle) from `ARTIFACT_DIR`. Only the service's own training writes there and no endpoint accepts a model file. | OK. Never copy a `model.joblib` from an untrusted source into the artifacts volume. |
| 11b | Info | Deserialization | The Top 10 ranking model (added after the review) is stored as a pickle in the `rank_models.artifact` column and loaded with `pickle.loads`. Only `services/ranking/service.py` writes that column; no endpoint accepts a model. Its write/trigger endpoints (`POST /api/v1/ranking/train`, `/run`) are covered by `API_KEY`, and the page's buttons by `UI_PASSWORD`. | OK. Never copy a `dse.db` from an untrusted source. |
| 12 | Info | XSS | No `unsafe_allow_html`, `st.html` or `components.html` anywhere; news text from DSE is shown with Streamlit's escaping. | OK |

### Open items (your decision)

- **Turn on access control on the live server.** On the Oracle VM, add `UI_PASSWORD` and `API_KEY` to `.env` next to
  `docker-compose.oracle.yml` and run `docker compose -f docker-compose.oracle.yml up -d`. Until then the public portal
  stays open to anyone with the address.
- **HTTPS.** The portal is served over plain HTTP on port 8501, so a password would cross the network in clear text.
  Put Caddy in front (see "Optional: a domain name and HTTPS" in `docs/ORACLE_DEPLOY.md`) and then close 8501 to the internet.
- **Rate limiting** is not built in. Heavy jobs are already serialised (one update, one training run at a time) and
  access control stops strangers. If you open the API to others, add limits in the reverse proxy.
- `deploy/install-oracle.sh` is documented as `curl … | bash`. It only comes from this repository over HTTPS, but you can
  download it first, read it, then run it with `bash install-oracle.sh`.

## Security checklist

Status after this review. Re-run the commands in the next section after dependency or deployment changes.

| Area | Check | Status |
|------|-------|--------|
| Injection | All SQL uses `?` parameters; dynamic parts are constants only | ✅ reviewed, bandit-gated |
| Injection | No `eval`, `exec`, `subprocess`, `os.system`, `shell=True`, `yaml.load` | ✅ |
| Input validation | Symbols match `SYMBOL_PATTERN`; numbers, list sizes and names bounded by pydantic/Query limits | ✅ |
| Input validation | Screener `sort_by` limited to an allow-list | ✅ |
| File upload | Size capped by `MAX_UPLOAD_BYTES`, streamed to a temp file, deleted afterwards | ✅ |
| File upload | Archive expansion capped by `MAX_UNPACKED_BYTES` | ✅ fixed |
| File upload | Server-side import reads only the configured `DSE_CSV_PATH`, never a path from the request | ✅ |
| SSRF | User-supplied URLs: https only, public addresses only, redirects re-checked | ✅ fixed |
| Authentication | Optional UI password and API key | ✅ added (opt-in) |
| Secrets | None in code or history (gitleaks); `.env` ignored by git and Docker | ✅ |
| Secrets | Password and key compared in constant time; never logged | ✅ |
| Logging | Access log records method, path, status and time only (no bodies, headers or query strings) | ✅ |
| Error handling | API returns short messages; unexpected errors are logged server-side with a request id | ✅ |
| XSS | No raw HTML rendering in Streamlit | ✅ |
| CSRF | Streamlit XSRF protection on (default); the API takes no cookies | ✅ |
| CORS | No CORS middleware, so browsers on other sites cannot read API responses | ✅ |
| Deserialization | Model pickle only from the service's own artifacts volume | ✅ |
| Dependencies | pip-audit clean on all requirements files; checked in CI and weekly | ✅ fixed |
| Containers | Non-root user (uid 1000), multi-stage builds, no build tools at runtime | ✅ |
| Containers | `no-new-privileges`, all capabilities dropped | ✅ fixed |
| Containers | Base image on the latest Python 3.12 patch | ✅ fixed |
| Network | Dev API on 127.0.0.1; production exposes only the UI port, API on 127.0.0.1 inside the container | ✅ fixed |
| CI/CD | Least-privilege token, SHA-pinned actions, deploy only from pushes to this repository | ✅ fixed |
| CI/CD | Deploy key and host fingerprint stored as GitHub secrets | ⚠️ set `DEPLOY_HOST_FINGERPRINT` |
| Transport | HTTPS in front of the public portal | ⚠️ your decision (see open items) |
| Access | `UI_PASSWORD` / `API_KEY` set on the public server | ⚠️ your decision (see open items) |
| Secrets | `LLM_API_KEY` (AI fund manager) only in the git-ignored `.env`; never logged, never in an error message or `repr`; tests use a fake model | ✅ |
| Cost | AI fund manager: per-run cost, token, step and time caps; one run at a time; `FUND_MANAGER_RUNS_PER_HOUR` rate limit; daily cache | ✅ |
| Prompt injection | Web text (news) cleaned, shortened and labelled untrusted; the model has read-only tools only; picks re-checked against the rule-based engine | ✅ |

## Re-running the checks

All commands run from the repository root. Docker variants need nothing installed but Docker.

```bash
# Known vulnerabilities in dependencies
pip install pip-audit
for f in backend/requirements.txt model_service/requirements.txt frontend/requirements.txt requirements-dev.txt; do pip-audit -r "$f"; done

# Static analysis (medium and high severity fail, as in CI)
pip install bandit
bandit -r backend core model_service frontend scripts --severity-level medium

# Secrets in the whole git history
docker run --rm -v "$PWD:/repo:ro" zricethezav/gitleaks:latest git /repo

# Workflow files
docker run --rm -v "$PWD:/repo:ro" -w /repo rhysd/actionlint:latest

# Tests, including the security tests (tests/test_security.py and the access-control tests in tests/test_api.py)
pip install -r requirements-dev.txt && pytest -q
```

The **Security** workflow (`.github/workflows/security.yml`) runs pip-audit and bandit on every push, every pull
request and every Monday. When pip-audit reports a new CVE, bump the pin to the fixed version, run the tests and open a
pull request.

## Deployment hardening

1. **Set access control** in `.env` (never commit it):

   ```bash
   python3 -c "import secrets; print('UI_PASSWORD=' + secrets.token_urlsafe(16)); print('API_KEY=' + secrets.token_urlsafe(32))" >> .env
   docker compose -f docker-compose.oracle.yml up -d
   ```

   Keep the password in a password manager. The UI asks for it once per browser tab.
2. **Use HTTPS**: point a domain at the VM, run Caddy as a reverse proxy to `localhost:8501`, open 80/443, and then
   remove the 8501 ingress rule from the Oracle security list so the plain-HTTP port is closed.
3. **Keep the API private**: never publish port 8000 on a server. In the development stack set `BACKEND_BIND=0.0.0.0`
   only on a trusted network, and with `API_KEY` set.
4. **SSH**: key-only login (Oracle's default), a deploy key used only by GitHub Actions, and the VM's host key fingerprint
   in the `DEPLOY_HOST_FINGERPRINT` secret
   (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}'` on the VM).
5. **Updates**: `sudo apt-get update && sudo apt-get upgrade` on the VM monthly; merge dependency fixes when the
   Security workflow fails.
6. **Backups**: copy `./data/dse.db` off the VM regularly (stop the container or use `sqlite3 .backup`).
7. **Error details**: on a public server you can hide Python tracebacks from visitors with
   `STREAMLIT_CLIENT_SHOW_ERROR_DETAILS=type` in the container environment.

## Settings that affect security

| Variable | Default | Effect |
|----------|---------|--------|
| `UI_PASSWORD` | empty (off) | Password asked by every page of the web UI |
| `API_KEY` | empty (off) | Required `X-API-Key` header on every API request except `/health` and the docs |
| `ALLOW_PRIVATE_IMPORT_URLS` | `false` | `true` lets URL imports reach private/LAN addresses |
| `MAX_UPLOAD_BYTES` | 300000000 | Largest upload or download |
| `MAX_UNPACKED_BYTES` | 1000000000 | Largest file a `.gz`/`.zip` may unpack to |
| `BACKEND_BIND` | `127.0.0.1` | Interface the development stack publishes the API on |
| `LLM_API_KEY` | empty (off) | Secret key of the model provider for the AI fund manager. Keep it in `.env` only; if it leaks, revoke it in the provider's dashboard |
| `FUND_MANAGER_MAX_COST_USD` | 0.60 | Spending cap per AI fund manager run (one call may overshoot it slightly) |
| `FUND_MANAGER_RUNS_PER_HOUR` | 4 | Rate limit of `POST /api/v1/fund-manager/run`, which spends money |
