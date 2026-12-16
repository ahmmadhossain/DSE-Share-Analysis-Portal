# Oracle Cloud Always Free-এ ডিপ্লয় (সিঙ্গাপুর, ap-singapore-1)

বিস্তারিত ইংরেজি গাইড: [ORACLE_DEPLOY.md](ORACLE_DEPLOY.md)

পোর্টালটি Oracle Cloud Always Free VM-এ চলছে: **লাইভ লিংক <http://129.221.203.183:8501>**।
এই গাইড অনুসরণ করে একই সেটআপ নতুন করে বানানো যায়। Always Free-এ **Ampere A1 (ARM64) VM, সর্বোচ্চ 4 OCPU ও 24 GB RAM**
বিনামূল্যে পাওয়া যায়, AMD/Intel VM-ও চলে। ডেটাবেস (SQLite) VM-এর ডিস্কে থাকে, তাই রিস্টার্ট বা রিবুটে ডেটা হারায় না।

শেষে পোর্টাল চলবে এখানে: **http://আপনার_VM_IP:8501**

---

## ধাপ ১: VM তৈরি

1. <https://cloud.oracle.com/?region=ap-singapore-1> এ লগইন করুন।
2. মেনু ☰ → **Compute → Instances → Create instance**।
3. **Name:** `dse-portal`
4. **Image and shape → Edit**
   - **Image → Change image → Ubuntu →** *Canonical Ubuntu 24.04* (Minimal নয়)।
   - **Shape → Change shape → Ampere → VM.Standard.A1.Flex**, **2 OCPU / 12 GB** (বা 4 OCPU / 24 GB)।
     *Always Free-eligible* লেখা থাকতে হবে।
5. **Networking:** *Create new virtual cloud network* ও *public subnet* রাখুন, **Assign a public IPv4 address** চালু রাখুন।
6. **Add SSH keys → Generate a key pair for me → Save private key**। `.key` ফাইলটি যত্ন করে রাখুন, পরে আর ডাউনলোড করা যায় না।
7. **Create** চাপুন। *Running* হলে **Public IP address** কপি করুন।

> **"Out of capacity" এরর এলে:** সিঙ্গাপুরে ফ্রি ARM প্রায়ই ভর্তি থাকে। কয়েক ঘণ্টা পর আবার চেষ্টা করুন, 1 OCPU / 6 GB দিন,
> অথবা অ্যাকাউন্ট *Pay As You Go* করুন (Always Free জিনিস তখনও ফ্রি থাকে)।
> বিকল্প: **VM.Standard.E2.1.Micro** (AMD, 1 GB RAM)। ইনস্টলার নিজেই 2 GB swap যোগ করবে।

## ধাপ ২: Oracle নেটওয়ার্কে পোর্ট 8501 খোলা (Security List)

1. Instance পেজে **Primary VNIC** অংশে **Subnet** লিংকে ক্লিক করুন।
2. **Security → Security Lists →** *Default Security List for vcn-…*
3. **Add Ingress Rules:** Source CIDR **0.0.0.0/0**, IP Protocol **TCP**, Destination Port Range **8501**।
4. **Add Ingress Rules** চাপুন।

(VM-এর ভেতরের firewall ইনস্টলার নিজেই খুলে দেবে।)

## ধাপ ৩: SSH দিয়ে VM-এ ঢোকা (Windows PowerShell)

```powershell
cd $HOME\Downloads
icacls .\ssh-key-2026-12-13.key /inheritance:r /grant:r "$($env:USERNAME):(R)"
ssh -i .\ssh-key-2026-12-13.key ubuntu@আপনার_VM_IP
```

প্রথমবার `yes` লিখুন।

### (ঐচ্ছিক) পুরো ঐতিহাসিক ডেটা আগে পাঠানো

ইনস্টলার চালানোর **আগে** আরেকটি PowerShell উইন্ডো থেকে `dse_data.zip` (~26 MB) VM-এ পাঠান:

```powershell
scp -i $HOME\Downloads\ssh-key-2026-12-13.key "D:\path\to\dse_data.zip" ubuntu@আপনার_VM_IP:~/
```

ইনস্টলার ফাইলটি `data/` ফোল্ডারে সরিয়ে নেবে এবং প্রথম চালুতে নিজে ইমপোর্ট করবে।
পরেও করা যায়: পোর্টালের **Data** পেজে zip আপলোড করে।

## ধাপ ৪: এক কমান্ডে ইনস্টল (VM-এর ভেতরে)

```bash
curl -fsSL https://raw.githubusercontent.com/ahmmadhossain/DSE-Share-Analysis-Portal/main/deploy/install-oracle.sh | bash
```

এটি Docker ইনস্টল করে, firewall-এ 8501 খোলে, রিপো clone করে, `dse_data.zip` সাজায় এবং
`docker compose -f docker-compose.oracle.yml up -d --build` চালায়। প্রথম build-এ ৫-১০ মিনিট লাগে। শেষে URL দেখাবে।

ব্রাউজারে খুলুন **http://আপনার_VM_IP:8501**। প্রথমবার ডেটা ইমপোর্টে ১-৩ মিনিট লাগে। লগ দেখতে:

```bash
sudo docker logs -f dse-portal
```

এরপর **Model** পেজে একবার **Retrain** চাপুন।

## দৈনন্দিন কমান্ড (`~/dse-share-analysis-portal` ফোল্ডারে)

| কাজ | কমান্ড |
|---|---|
| অবস্থা দেখা | `sudo docker compose -f docker-compose.oracle.yml ps` |
| লগ | `sudo docker logs -f dse-portal` |
| রিস্টার্ট | `sudo docker compose -f docker-compose.oracle.yml restart` |
| নতুন কোডে আপডেট | ধাপ ৪-এর কমান্ড আবার চালান |
| ডেটাবেস ব্যাকআপ | `sudo docker stop dse-portal && cp data/dse.db ~/dse-backup-$(date +%F).db && sudo docker start dse-portal` |

## রিবুটের পর নিজে চালু হওয়া

কিছু করতে হবে না। Docker বুটে চালু হয়, কন্টেইনারে `restart: unless-stopped` আছে, firewall নিয়মও সেভ করা থাকে।

## পাসওয়ার্ড দিয়ে পোর্টাল সুরক্ষিত করা

পাবলিক IP-তে পোর্টাল সবার জন্য খোলা থাকে: যে কেউ ফাইল ইমপোর্ট, মডেল রিট্রেন বা আপনার ওয়াচলিস্ট/ট্রেড বদলাতে পারে।
VM-এ `.env` ফাইলে একটি UI পাসওয়ার্ড ও API key যোগ করে আবার চালু করুন:

```bash
cd ~/dse-share-analysis-portal
python3 -c "import secrets; print('UI_PASSWORD=' + secrets.token_urlsafe(16)); print('API_KEY=' + secrets.token_urlsafe(32))" >> .env
cat .env        # UI_PASSWORD টি লিখে রাখুন
docker compose -f docker-compose.oracle.yml up -d
```

এরপর প্রতিটি ব্রাউজার ট্যাবে একবার পাসওয়ার্ড চাইবে। পাসওয়ার্ড যেন খোলা টেক্সটে না যায়, সেজন্য HTTPS (Caddy) ব্যবহার করুন।
বিস্তারিত: [SECURITY.md](../SECURITY.md)।

## সমস্যা হলে

- **ব্রাউজারে খুলছে না:** ধাপ ২-এর Ingress Rule ঠিক subnet-এ আছে কি না দেখুন। VM-এ `curl -I localhost:8501` চালালে `200` আসা উচিত।
- **"backend is not reachable":** ডেটা ইমপোর্ট চলছে, `sudo docker logs -f dse-portal` দেখুন।
- **লগে `permission denied … /data`:** `sudo chown -R 1000:1000 ~/dse-share-analysis-portal/data && sudo docker restart dse-portal`
