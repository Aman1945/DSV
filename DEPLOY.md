# SABRE Server — Deploy Guide (Oracle Cloud Always Free)

Server aur DB **ek hi VM** par chalenge. 24 GB RAM hai, alag DB server ki
zaroorat nahi.

```
Oracle Always Free VM (Mumbai / Hyderabad region)
├── nginx            :443  → TLS terminate, reverse proxy
├── uvicorn/FastAPI  :8000 → /v1/embed, /v1/search, /v1/scan-logs
├── PostgreSQL       :5432 → scan_logs + gallery_embeddings  (localhost only)
└── models/mobilefacenet.onnx
```

Phone par local SQLite rehta hai (offline-first). Network milne par
`ScanLogService.flush()` logs upar bhej deta hai.

---

## 1. VM banayein

https://www.oracle.com/cloud/free/ par account banayein, phir:

- **Shape:** VM.Standard.A1.Flex — 4 OCPU, 24 GB RAM (Always Free)
- **Image:** Canonical Ubuntu 22.04
- **Region:** Mumbai ya Hyderabad (India latency ke liye)
- SSH key add karein

> "Out of host capacity" error aksar aata hai — ARM ki demand zyada hai.
> Thodi der baad ya doosre availability domain mein retry karein.

**Networking:** VCN → Security List mein ingress rule add karein — TCP 443
(aur 80, sirf certbot ke liye). Port 8000 aur 5432 **bahar mat kholein.**

Ubuntu ka apna firewall bhi khola padta hai:

```bash
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT
sudo netfilter-persistent save
```

## 2. Packages

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip postgresql nginx
```

## 3. Postgres

```bash
sudo -u postgres psql -c "CREATE USER sabre WITH PASSWORD 'STRONG_PASSWORD_HERE';"
sudo -u postgres psql -c "CREATE DATABASE sabre OWNER sabre;"
```

Default config sirf localhost par sunta hai — wahi chahiye, chhedne ki zaroorat nahi.

## 4. App setup

```bash
sudo mkdir -p /opt/sabre && sudo chown ubuntu:ubuntu /opt/sabre
cd /opt/sabre
# db.py, main.py, embedder.py, requirements.txt yahan copy karein
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p models   # models/mobilefacenet.onnx yahan rakhein
```

`.env` banayein (`.env.example` dekhein). Tokens **strong random** hone chahiye:

```bash
python3 -c "import secrets; print('dev_' + secrets.token_urlsafe(32))"
python3 -c "import secrets; print('admin_' + secrets.token_urlsafe(32))"
```

## 5. systemd service

`/etc/systemd/system/sabre.service`:

```ini
[Unit]
Description=SABRE Server
After=network.target postgresql.service

[Service]
User=ubuntu
WorkingDirectory=/opt/sabre
EnvironmentFile=/opt/sabre/.env
ExecStart=/opt/sabre/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000 --workers 2
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now sabre
sudo systemctl status sabre
```

> `--workers 2` rakhein, 4 nahi — har worker apna ONNX session load karta hai
> (RAM + threads). 4 cores par 2 workers × 2 threads sahi balance hai.

## 6. nginx + TLS

`/etc/nginx/sites-available/sabre`:

```nginx
server {
    listen 80;
    server_name sabre.example.com;
    location / { proxy_pass http://127.0.0.1:8000; }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/sabre /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo snap install --classic certbot
sudo certbot --nginx -d sabre.example.com    # TLS + auto-renew
```

TLS ke bina **kabhi** production mein na chalayein — tokens aur biometric data
plain text mein jaayenge.

## 7. Verify

```bash
curl https://sabre.example.com/health
# {"ok":true,"store_scan_images":false}
```

---

## App side (Dart)

1. `scan_log_service.dart` ko `lib/services/` mein daalein
2. `pubspec.yaml` mein `http: ^1.2.0` add karein
3. `baseUrl` aur `deviceToken` set karein (har phone ka apna token)
4. Scan complete hone par call karein — `_runAnalysis` ke andar,
   `_notifyScanComplete(analysis)` ke saath:

```dart
final best = analysis.isEmpty ? null : analysis.faces.first.best;
final user = AuthService.instance.currentUser;
await ScanLogService.instance.record(
  deviceId: await LicenseService.instance.deviceId(),
  operatorEmail: user?.email ?? 'unknown',
  operatorRole: user?.role ?? 'unknown',
  facesDetected: analysis.faceCount,
  scanImageSha256: sha256Hex,          // scan file ka hash
  matchedPhotoId: best?.photoId,
  matchedTitle: best?.title,
  matchPercent: best?.percent,
  matchTier: best?.tier.name,
);
```

5. Login ke baad aur app resume par `ScanLogService.instance.flush()` call
   karein, taaki pending logs chale jaayein.

---

## Logs padhna

```bash
# user-wise ginti
curl -H "Authorization: Bearer $ADMIN_TOKEN" \
  https://sabre.example.com/v1/scan-logs/summary

# ek user ki history
curl -H "Authorization: Bearer $ADMIN_TOKEN" \
  "https://sabre.example.com/v1/scan-logs?operator_email=user@sabre.com&limit=50"

# kisi ek profile par kitne scan match hue
curl -H "Authorization: Bearer $ADMIN_TOKEN" \
  "https://sabre.example.com/v1/scan-logs?matched_photo_id=p1"
```

---

## Backup (zaroori)

```bash
# roz raat 2 baje dump
echo '0 2 * * * pg_dump -U sabre sabre | gzip > /opt/sabre/backups/sabre-$(date +\%F).sql.gz' | crontab -
```

Oracle free tier par koi SLA nahi hai — instance reclaim bhi ho sakta hai.
Backup off-VM rakhein.

---

## Privacy / compliance

- Default `STORE_SCAN_IMAGES=false` — server par sirf SHA-256 hash jaata hai,
  face image nahi. Audit ke liye hash kaafi hai. `true` karne se pehle soch lein.
- Gallery mein Aadhaar / phone / address **mat bhejein** — server ko sirf
  `photo_id` + `title` + embedding chahiye. Baaki PII phone par hi rehne dein.
- Region India mein rakhein, taaki cross-border transfer ka sawaal na uthe.
- Har device ka alag token — leak hone par usi ko revoke karein.
- Aadhaar + biometrics DPDP Act 2023 ke daayre mein aate hain; server par data
  rakhna ek legal zimmedari hai, sirf technical decision nahi.
