# راهنمای استقرار — فال شفاف

## گزینهٔ ۱: Fly.io (پیشنهادی)

```bash
cd my_project/apps/fortune-shafaf/backend
fly launch --no-deploy --name shafaf --region fra

fly postgres create --name shafaf-db --region fra
fly postgres attach shafaf-db          # DATABASE_URL خودکار ست می‌شود

fly secrets set ADMIN_TOKEN=$(openssl rand -hex 24)
fly secrets set CORS_ORIGINS=https://shafaf.fly.dev

fly deploy
fly open
```

`fly.toml` نمونه:

```toml
app = "shafaf"
primary_region = "fra"

[build]
  dockerfile = "Dockerfile"

[http_service]
  internal_port = 8000
  force_https = true
  auto_stop_machines = "suspend"
  auto_start_machines = true
  min_machines_running = 0

[[http_service.checks]]
  interval = "30s"
  timeout = "5s"
  grace_period = "20s"
  method = "GET"
  path = "/api/health"
```

## گزینهٔ ۲: Render

1. New → **Web Service** از مخزن GitHub.
2. Root Directory: `my_project/apps/fortune-shafaf/backend`
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
5. Health Check Path: `/api/health`
6. Environment:
   - `ADMIN_TOKEN` (اجباری — عوضش کن)
   - `DATABASE_URL` از Postgres add-on
   - اختیاری: `OPENAI_API_KEY` + `AI_PROVIDER=openai`

## گزینهٔ ۳: Railway

```bash
railway init
railway add --plugin postgresql
railway variables set ADMIN_TOKEN=$(openssl rand -hex 24)
railway up
```

Railway با `Dockerfile` موجود به‌طور خودکار بیلد می‌کند.

## گزینهٔ ۴: VPS با Docker Compose

```bash
git clone https://github.com/Hadi111-php/_trade_ai_.git
cd _trade_ai_/my_project/apps/fortune-shafaf
cp .env.example .env && nano .env          # ADMIN_TOKEN و رمز Postgres را عوض کن
docker compose up -d --build
docker compose exec api python scripts/seed.py
```

پشت nginx:

```nginx
server {
    listen 80;
    server_name shafaf.example.com;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

سپس `certbot --nginx -d shafaf.example.com`.

## چک‌لیست قبل از انتشار

- [ ] `ADMIN_TOKEN` پیش‌فرض را عوض کردی
- [ ] `DATABASE_URL` روی Postgres است (نه SQLite)
- [ ] `CORS_ORIGINS` روی دامنهٔ خودت قفل شده
- [ ] `python scripts/seed.py` اجرا شده (۷۸ کارت + ۷ مقاله)
- [ ] `/api/health` جواب می‌دهد و `tarot_cards: 78`
- [ ] بنر «🎲 محتوای سرگرمی» روی موبایل دیده می‌شود
- [ ] فرم گزارش بعد از ثبت، هیچ شناسه‌ای برنمی‌گرداند
- [ ] اگر AI فعال است: یک تست دستی با پرامپت ترسناک → باید پاسخ گاردریل بگیری
- [ ] Plausible (اختیاری) اضافه شده:
      `<script defer data-domain="..." src="https://plausible.io/js/script.js"></script>`
- [ ] بکاپ خودکار دیتابیس (فقط `anon_reports` و `education_posts` ارزش بکاپ دارند)

## مانیتورینگ

- سلامت: `GET /api/health`
- لاگ‌ها: `docker compose logs -f api`
- flagged logs: جدول `ai_logs` (هش پرامپت/پاسخ + پرچم)
- گزارش‌های ناشناس: `GET /api/admin/reports` با هدر `X-Admin-Token`
