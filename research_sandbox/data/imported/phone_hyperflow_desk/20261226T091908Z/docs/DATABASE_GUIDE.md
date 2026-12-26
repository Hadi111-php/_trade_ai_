# راهنمای دیتابیس‌های HyperFlow Desk (نسخهٔ تفکیک‌شده)

این سیستم از **۴ فایل SQLite مستقل** استفاده می‌کند تا دیتای حجیم صرافی‌ها هیچ‌گاه روی سرعت **مغزها، معاملات، داشبوردها، کیف پول‌ها و کاربران** اثر نگذارد و بکاپ‌گیری در چند ثانیه انجام شود.

---

## ۱) نقشهٔ فایل‌های دیتابیس (`hyperflow-desk/data/`)

| فایل | نقش | حجم معمول | حساسیت بکاپ |
|---|---|---|---|
| **`hyperflow.sqlite3`** | **دیتابیس مغزها و سیستم:** وزن‌ها، معاملات، آموزش‌ها، `B3`, `B4`, `WHS`, `EPM`, `RegimeWeightVault`, کاربران، کیف پول‌های `PAPER` و هشدار قیمتی | سبک (`~50–150 MB`) | **بسیار مهم (بکاپ روزانه)** |
| **`market_data.sqlite3`** | **دیتابیس جمع‌آوری دادهٔ صرافی:** `market_ticks`, `observation_events`, `observation_sessions`, `signal_snapshots` | متوسط/بزرگ | مهم برای بک‌تست و آموزش مجدد |
| **`observation_archive.sqlite3`** | **آرشیو خام تاریخی** `observation_events` منتقل‌شده با `tools/archive_obs_events.py` (بدون حذف دیتا!) | بزرگ (`GB`) | قابل انتقال به هارد/VPS برای تحلیل |
| **`brain_c_intel.sqlite3`** | **دادهٔ خام صرافی `Brain_C`:** چرخه‌های L2، basis، فاندینگ، کیفیت داده | `~70+ MB` | مهم برای ممیزی علیّ `ts <= entry_ts` |

---

## ۲) جداول مهم داخل `hyperflow.sqlite3` (دیتابیس مغزها و سیستم)

### الف) مغزها و یادگیری
- **`settings`** (`key`, `value_json`, `updated_at`): تنظیمات سیستم، وزن‌های `FlowBrain` (`flow_brain_weights_300s`), وزن‌های `Brain_C` (`brain_c_w_*`), `b3_synced_trade_ids`, `whs_bootstrap_state`.
- **`flow_feature_stats`**: آمار ویژگی‌های یادگرفته‌شده توسط `Brain 1 / FlowBrain`.
- **`training_samples`**: نمونه‌های بالغ‌شده با برچسب جهت پس از `horizon=300s` (ورودی آموزش `FlowBrain`).
- **`pattern_stats`**: آمار تاریخی الگوهای عمومی.
- **`b3_pattern_weights`** (`pattern_id`, `weight`, `n_trades`, `n_wins`, `net_pnl`, `schema_version`): **وزن‌های فعلی مغز ۳ (`B3` — Bitunix)**.
- **`b3_weight_log`** (`ts`, `pattern_id`, `old_value`, `new_value`, `reason`, `trade_id`, `sample_n`, `source`): تاریخچهٔ کامل و `idempotent` تغییر وزن‌های `B3`.
- **`b4_observations` / `b4_recommendations` / `b4_edge_bank`**: رصدها و توصیه‌های فرادهنده (`Brain 4 Meta`).
- **`bx_weight_log`**: تاریخچهٔ تغییر وزن معیارهای `Brain_C`.

### ب) کتابخانهٔ دائمی `WALL HUNTER SHADOW (WHS)` و `Regime Weight Vault`
- **`whs_patterns`** (`pattern_id`, `family`, `market_regime`, `direction`, `classification`, `validation_status`, `active_version_id`, `signature_json`): ۱۰ متخصص پایه (`BULL_001..005`, `BEAR_001..003`, `RANGE_001`, `TRANS_001`) + کاندیداهای ناشناخته (`UNKNOWN_CAND_*`) و معکوس (`INV_*`).
- **`whs_model_versions`** (`version_id`, `pattern_id`, `version_num`, `weights_json`, `checksum`, `metrics_json`, `validation_status`, `is_approved`): تمام نسخه‌های تاریخی (`v1`, `v2`, …) — **نسخه‌های ردشده هرگز حذف نمی‌شوند**.
- **`whs_outcomes`** (`outcome_uid UNIQUE`, `pattern_id`, `symbol`, `side`, `market_regime`, `gross_pnl_pct`, `fees_pct`, `slippage_pct`, `funding_pct`, `net_pnl_pct`, `entry_ts`, `outcome_ts`): نتایج واقعی `Bitunix Futures`.
- **`whs_events`**: لاگ رویدادها (`UNKNOWN_REGIME_NO_MATCH`, `BACKFILL_CONFLICT_PRESERVED`, `LIVE_OUTCOME_UNMATCHED_PRESERVED`, …).
- **`regime_weight_profiles` / `regime_weight_snapshots`**: پروفایل وزن‌های جداگانه برای هر رژیم بازار (`save / fork / restore`).

### پ) معاملات و سیگنال‌ها
- **`bx_trades`** (`id`, `signal_id UNIQUE`, `wallet_id`, `brain_id`, `symbol`, `side`, `status`, `position_usdt`, `leverage`, `entry_ts`, `entry_price`, `exit_ts`, `exit_price`, `gross_pnl`, `fee`, `net_pnl`, `outcome`, `exit_reason`, `pattern_key`, `criteria_json`, `evidence_json`): تمام معاملات `ENS` و `B3` روی قیمت `Bitunix Futures`.
- **`trades`** / **`signals`**: معاملات و سیگنال‌های `Hyperliquid PAPER`.

### ت) چندکاربره، کیف پول‌های مجزا و هشدار قیمتی
- **`app_users`**: حساب‌های کاربری (`admin` / `member`) با هش پسورد `scrypt` و مجوزهای `RBAC`.
- **`app_sessions`**: فقط `SHA-256` توکن‌های نشست وب (`Cookie`) و اپ اندروید (`Bearer`).
- **`user_paper_wallets`**: کیف پول‌های مجزای **`PAPER`** هر شخص (`CHECK(mode='PAPER')` و `CHECK(live_enabled=0)`).
- **`price_alerts`**: هشدارهای قیمتی صرافی (`BITUNIX_FUTURES` / `HYPERLIQUID`, `inside_range` / `above` / `below`, `repeat_enabled`).
- **`app_auth_events`**: لاگ ممیزی ورود، خروج، قفل rate-limit و ساخت کاربر/کیف.

---

## ۳) جداول داخل `market_data.sqlite3` / `observation_archive.sqlite3`

- **`market_ticks`**: تیک‌های قیمت و عمق بازار (`symbol`, `ts`, `mark_price`, `mid`, `source`, …).
- **`observation_events`**: رویدادهای ریزدانهٔ مشاهده (مهم‌ترین عامل رشد حجم DB).
- **`observation_sessions`**: جلسات مشاهدهٔ `Brain 3`.
- **`signal_snapshots`**: اسنپ‌شات ورودی لحظهٔ صدور سیگنال.

---

## ۴) ابزارهای نگهداری و مهاجرت

```bash
# انتقال بدون حذف observation_events قدیمی به observation_archive.sqlite3
python3 hyperflow-desk/tools/archive_obs_events.py --keep-hours 12
python3 hyperflow-desk/tools/archive_obs_events.py --keep-hours 12 --apply

# کپی و راستی‌آزمایی ۴ جدول دادهٔ خام به market_data.sqlite3 (بدون حذف از مبدأ)
python3 hyperflow-desk/tools/split_market_db.py
python3 hyperflow-desk/tools/split_market_db.py --apply
# فقط پس از اطمینان از verified_zero_loss=True برای سبک کردن hyperflow.sqlite3:
python3 hyperflow-desk/tools/split_market_db.py --apply --prune-source

# یادگیری جبرانی idempotent برای B3، B4، Brain_C و WHS
python3 hyperflow-desk/tools/sync_learn_from_db.py --dry-run
python3 hyperflow-desk/tools/sync_learn_from_db.py
```

---

## ۵) اتصال هر پروژهٔ خارجی (فقط‌خواندنی، بدون قفل کردن سرور زنده)

از ماژول استاندارد **`hyperflow-desk/core/data_connector.py`** استفاده کنید (همهٔ اتصال‌ها با `?mode=ro` و `PRAGMA query_only=ON` باز می‌شوند):

```python
import sys
sys.path.insert(0, "/path/to/scalp-live/hyperflow-desk")

from core.data_connector import HyperFlowDataReader

with HyperFlowDataReader("/path/to/scalp-live/hyperflow-desk/data") as reader:
    print(reader.inventory())                                  # لیست تمام DBها و جدول‌ها
    print(reader.get_b3_weights())                             # وزن‌های فعلی مغز ۳
    print(reader.get_closed_bx_trades(wallet_id="B3", limit=50))
    print(reader.get_whs_patterns())                           # متخصص‌های WHS
    print(reader.get_market_ticks("BTC", limit=200))           # تیک‌ها (خودکار از market یا brains)
    print(reader.get_brain_c_cycles("ETH", limit=100))         # چرخه‌های Brain_C
    # کوئری سفارشی امن (فقط SELECT / WITH / PRAGMA مجاز است):
    rows = reader.query_readonly(
        "brains",
        "SELECT exit_reason, COUNT(*) AS n, SUM(net_pnl) AS net FROM bx_trades WHERE status='CLOSED' GROUP BY exit_reason",
    )
    print(rows)
```

> **نکتهٔ امنیتی:** هیچ‌گاه فایل‌های `*.sqlite3` یا پسوردها را داخل Git قرار ندهید؛ برای انتقال به VPS، پس از بستن سرور با `Ctrl+C` از `scp`/`rsync` استفاده کنید.
