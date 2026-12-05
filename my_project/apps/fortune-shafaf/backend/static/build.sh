#!/usr/bin/env bash
# ساخت باندل فرانت از ماژول‌های ES در static/js/ → static/bundle.js
# چرا؟ چون مرورگرهای قدیمی‌تر/محیط‌های تست، ES module را از فایل محلی اجرا نمی‌کنند
# و یک فایل، کش و بارگذاری سریع‌تری دارد. سورس همچنان ماژولار است.
set -euo pipefail
cd "$(dirname "$0")"
npx --yes esbuild@0.23.1 js/router.js \
  --bundle --format=iife --target=es2019 \
  --outfile=bundle.js "$@"
echo "✅ bundle.js ساخته شد ($(wc -c < bundle.js) بایت)"
