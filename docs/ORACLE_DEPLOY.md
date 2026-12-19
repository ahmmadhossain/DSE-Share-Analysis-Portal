# Deploy on Oracle Cloud Always Free (Singapore, ap-singapore-1)

Bengali version: [ORACLE_DEPLOY_BN.md](ORACLE_DEPLOY_BN.md)

The portal is deployed on an Oracle Cloud Always Free VM: **live at <http://129.221.203.183:8501>**.
This guide reproduces that setup from scratch. Always Free includes an **Ampere A1 (ARM64) VM with up to 4 OCPU and
24 GB RAM** and AMD/Intel shapes; the portal runs on either, and keeps the SQLite database on the VM's persistent disk.

What you will end up with: one Docker container (`dse-portal`) built from `./Dockerfile` and a small nginx proxy
container (`dse-proxy`) in front of it, started with `docker-compose.oracle.yml`, serving the UI on
**http://YOUR_VM_IP:8501**. The proxy adds compression, browser caching, per-visitor rate limits and a "busy" page,
and spreads visitors over several UI processes (see [PERFORMANCE.md](PERFORMANCE.md) for capacity and settings). The database is the file
`~/dse-share-analysis-portal/data/dse.db` on the VM's boot disk. It survives restarts, rebuilds and reboots.
The container restarts by itself after a crash or a reboot (`restart: unless-stopped`, Docker enabled at boot).

Time needed: about 20-30 minutes, most of it waiting for the first build.

---

## 1. Create the VM

1. Sign in at <https://cloud.oracle.com/?region=ap-singapore-1>.
2. Menu ☰ → **Compute → Instances → Create instance**.
3. **Name:** `dse-portal`.
4. **Image and shape → Edit**
   - **Image → Change image → Ubuntu →** *Canonical Ubuntu 24.04* (22.04 and 20.04 also work). Pick the plain one, not "Minimal".
   - **Shape → Change shape → Virtual machine → Ampere → VM.Standard.A1.Flex.**
     Set **2 OCPU / 12 GB** (or the maximum free 4 OCPU / 24 GB). It must show the *Always Free-eligible* label.
5. **Networking:** keep *Create new virtual cloud network* and *Create new public subnet*, and make sure
   **Assign a public IPv4 address** is on.
6. **Add SSH keys → Generate a key pair for me → Save private key** (a file like `ssh-key-2026-12-13.key`).
   Keep it safe: you cannot download it again.
7. **Boot volume:** the default (~47 GB) is plenty (up to 200 GB total is free).
8. **Create.** When the state is *Running*, copy the **Public IP address** from the instance page.

> **"Out of capacity for shape VM.Standard.A1.Flex"?** Singapore's free ARM capacity is often full. Try again a
> few hours later, try 1 OCPU / 6 GB, or pick a different *Fault domain*. Upgrading the account to
> *Pay As You Go* usually removes this error and Always Free resources stay free.
> As a fallback, **VM.Standard.E2.1.Micro** (AMD, 1 GB RAM, under *Specialty and previous generation*) also works:
> the installer adds 2 GB of swap and sets `TRAIN_MAX_BARS=500` automatically.

## 2. Open port 8501 in the Oracle network (VCN security list)

Oracle blocks every port except 22 by default. This step is done in the web console:

1. On the instance page, under **Primary VNIC**, click the **Subnet** link.
2. **Security → Security Lists →** *Default Security List for vcn-…*.
3. **Security rules → Add Ingress Rules:**
   - Source type: **CIDR**, Source CIDR: **0.0.0.0/0**
   - IP Protocol: **TCP**
   - Destination Port Range: **8501**
   - Description: `DSE portal`
4. **Add Ingress Rules.**

(The VM's own firewall is opened by the installer in step 4.)

## 3. Connect with SSH

From Windows PowerShell (Windows 10/11 already include `ssh` and `scp`):

```powershell
cd $HOME\Downloads                       # the folder where the .key file is
icacls .\ssh-key-2026-12-13.key /inheritance:r /grant:r "$($env:USERNAME):(R)"   # ssh refuses keys others can read
ssh -i .\ssh-key-2026-12-13.key ubuntu@YOUR_VM_IP
```

Answer `yes` the first time. You are now on the VM (the prompt shows `ubuntu@dse-portal`).

### Optional: copy the historical data first

The portal works without it (it fetches recent trading days from www.dse.com.bd), but to load the full history
upload `dse_data.zip` (~26 MB, the zipped `dse_data.csv`) **before** running the installer.
In a second PowerShell window on your PC:

```powershell
scp -i $HOME\Downloads\ssh-key-2026-12-13.key "D:\path\to\dse_data.zip" ubuntu@YOUR_VM_IP:~/
```

The installer moves `~/dse_data.zip` into the data folder and the portal imports it on first start.
(Other ways, any time later: upload the zip on the portal's **Data** page, or set `DSE_CSV_URL` in `.env` to an
https link to the file.)

## 4. Run the one-shot installer (on the VM)

```bash
curl -fsSL https://raw.githubusercontent.com/ahmmadhossain/DSE-Share-Analysis-Portal/main/deploy/install-oracle.sh | bash
```

It installs Docker and git, opens TCP 8501 in the VM firewall (Oracle's Ubuntu images block it with iptables),
adds swap on small VMs, clones the repo to `~/dse-share-analysis-portal`, writes `.env`, moves `dse_data.zip`
into `data/`, and runs `docker compose -f docker-compose.oracle.yml up -d --build`.
The first build on ARM takes about 5-10 minutes. At the end it prints the URL.

Open **http://YOUR_VM_IP:8501**. The first start imports the historical file (1-3 minutes); follow it with:

```bash
sudo docker logs -f dse-portal        # Ctrl+C to stop watching
```

Then go to the **Model** page and press **Retrain** once, so the AI model trains on the full data.

## 5. Everyday commands

Run these inside `~/dse-share-analysis-portal` (after logging out and back in once, `sudo` is no longer needed for docker):

| Task | Command |
|---|---|
| Status | `docker compose -f docker-compose.oracle.yml ps` |
| Logs | `docker logs -f dse-portal` (proxy: `docker logs -f dse-proxy`) |
| Restart | `docker compose -f docker-compose.oracle.yml restart` |
| Stop | `docker compose -f docker-compose.oracle.yml down` (data is kept) |
| Update to latest code | run the installer command from step 4 again, or `git pull && docker compose -f docker-compose.oracle.yml up -d --build` |
| Back up the database | `sudo docker stop dse-portal && cp data/dse.db ~/dse-backup-$(date +%F).db && sudo docker start dse-portal` |
| Copy a backup to your PC | (PowerShell) `scp -i KEY ubuntu@YOUR_VM_IP:~/dse-backup-*.db .` |

Settings live in `~/dse-share-analysis-portal/.env` (port, `TRAIN_MAX_BARS`, `AUTO_UPDATE_TIME`, `DSE_CSV_URL`, and the
capacity settings `API_WORKERS`, `UI_PROCESSES`, `PROXY_*` described in [PERFORMANCE.md](PERFORMANCE.md)).
After editing it run `docker compose -f docker-compose.oracle.yml up -d`.

## 6. Auto-start after reboot

Nothing to do: the installer enables Docker at boot and the container has `restart: unless-stopped`, and the
firewall rule is saved with `netfilter-persistent`. To check: `sudo reboot`, wait a minute, open the URL again.

## Continuous deployment

`.github/workflows/deploy.yml` can update the VM automatically after every successful CI run on `main`.

1. On your PC, create a key pair just for deployments: `ssh-keygen -t ed25519 -f dse-deploy -N ""`.
2. Append the contents of `dse-deploy.pub` to `~/.ssh/authorized_keys` on the VM.
3. In GitHub, **Settings → Secrets and variables → Actions → New repository secret**, add:
   `DEPLOY_HOST` (the VM's public IP), `DEPLOY_USER` (`ubuntu`), `DEPLOY_SSH_KEY` (the contents of `dse-deploy`),
   `DEPLOY_PATH` (the clone on the VM, e.g. `/home/ubuntu/DSE-Share-Analysis-Portal`).
4. Log out of the VM and in again once after installing, so `ubuntu` can run `docker` without `sudo`.

Until `DEPLOY_HOST` is set the workflow is skipped, so CI stays green.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Browser cannot connect | Check the ingress rule (step 2) is on the subnet the VM uses. On the VM: `sudo iptables -L INPUT -n --line-numbers` must show `ACCEPT … dpt:8501` above any `REJECT`. `curl -I localhost:8501` on the VM should answer `200`. |
| Page loads but "backend not reachable" | The backend is still importing; watch `docker logs -f dse-portal`. |
| `permission denied … /data` in the logs | `sudo chown -R 1000:1000 ~/dse-share-analysis-portal/data && docker restart dse-portal` |
| Build killed / very slow on the 1 GB Micro VM | Check swap with `free -h`; the installer adds 2 GB. Build once, then it is cached. |
| Want to start the data over | `docker compose -f docker-compose.oracle.yml down`, `sudo rm data/dse.db*`, put `dse_data.zip` in `data/`, `up -d`. |

## Protect the portal with a password

A portal on a public IP is open to anyone who finds the address: they could import files, retrain the model or change
your watchlist and trades. On the VM, add a UI password and an API key to `.env` and restart:

```bash
cd ~/dse-share-analysis-portal
python3 -c "import secrets; print('UI_PASSWORD=' + secrets.token_urlsafe(16)); print('API_KEY=' + secrets.token_urlsafe(32))" >> .env
cat .env        # note the UI_PASSWORD
docker compose -f docker-compose.oracle.yml up -d
```

Every page then asks for the password once per browser tab. Add HTTPS (next section) so the password is not sent in
clear text. More hardening steps: [SECURITY.md](../SECURITY.md).

## Optional: a domain name and HTTPS

Point a DNS `A` record at the VM's IP, open ports 80 and 443 the same way as 8501 (steps 2 and the
iptables command in `deploy/install-oracle.sh`), and put a reverse proxy such as Caddy in front of port 8501
(`caddy reverse-proxy --from your.domain --to localhost:8501`), which gets a free TLS certificate by itself.
