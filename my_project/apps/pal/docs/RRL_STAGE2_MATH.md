# RRL — مرحله ۲: ریاضی و منابع داده برای مجموعه‌های A/B/C/D

وضعیت: **DRAFT — منتظر تأیید کاربر**. فقط مستندسازی. هیچ کد، DB، داده، کانفیگ، brain یا داشبورد تغییر نکرده است.
اسکریپت‌های کمکی فقط در `/tmp` بوده‌اند.

## ۱. قوانین مشترک (از تعریف کاربر)
- هر آمار مقیاس‌دهی (scale) فقط از داده‌ی موجود تا زمان پیش‌بینی استفاده کند؛ هیچ آمار کل‌تاریخچه یا آینده وارد آموزش نشود.
- گروه فیچر با ablation و out-of-sample ثابت می‌شود، نه با سود in-sample.
- همبستگی بالا به‌تنهایی دلیل حذف نیست.
- وضعیت‌های مجاز: `SUSPECTED_LEAKAGE`، `CONFIRMED_LEAKAGE`، `NOT_USED_IN_TRAINING`، `VALID_CAUSAL_FEATURE`، `INSUFFICIENT_EVIDENCE`.

## ۲. نگاشت مجموعه‌ها (پیشنهاد — نیاز به تأیید)
| مجموعه | نام | فیچرها |
|---|---|---|
| A | PRICE_BASED | `ret_1`, `ret_4`, `ret_24`, `ema_gap_norm`, `macd_hist_norm`, `rsi_centered`, `atr_norm`, `bb_z20`, `body_over_atr` |
| B | RATIO_BASED | `imbalance_5`, `imbalance_20`, `wall_imbalance`, `wall_persistence`, `volume_z50` |
| C | RELATIONSHIP_BASED | `funding_scaled`, `oi_1m_scaled`, `oi_5m_scaled` |
| D | HYBRID_BASED | `spoof_trap`, `stop_hunt` (**وضعیت: SUSPECTED_LEAKAGE — فعلاً غیرمجاز**) |

گروه «flow» (E) جای قطعی ندارد؛ پیشنهاد: B و C را به‌جای E نگه داریم تا تعداد گروه‌ها کم بماند. تصمیم باز است.

## ۳. فرمول دقیق فیچرها

### ۳.۱ مجموعه A (منبع: `research_sandbox/evaluation/learn_brains.py::features`، کندل‌های OHLCV)
| فیچر | فرمول | واحد | پنجره / warm-up | ref timestamp | داده‌ی کمینه | NULL/None | علّی؟ | ریسک هم‌خطی |
|---|---|---|---|---|---|---|---|---|
| `macd_hist_norm` | (MACD − signal) / close؛ MACD = EMA12 − EMA26 | بدون واحد | EMA26 + signal EMA9 | close کندل k | ~۳۵+ کندل | کل ردیف حذف | بله (EMA بازگشتی) | با `ema_gap_norm` بالا |
| `ema_gap_norm` | (EMA20 − EMA50) / close | بدون واحد | ۵۰ | close k | ۵۰ | حذف | بله | `ret_24` ۰.۷۴ |
| `rsi_centered` | (RSI14 − 50) / 50، RSI ساده‌شده (Wilder) | [−1,1] | ۱۴ | close k | ۱۵ + guard k≥۲۴ | حذف | بله | `bb_z20` ۰.۸۶، `ret_24` ۰.۸۰ |
| `atr_norm` | ATR14 / close؛ TR با close کندل قبل | بدون واحد | ۱۴ | k | ۱۵ | حذف | بله | — |
| `ret_1` | ln(c_k / c_{k−1}) | log-return | ۱ | close k | ۲ | حذف | بله | `body_over_atr` ۰.۸۸ |
| `ret_4` | ln(c_k / c_{k−4}) | log-return | ۴ | k | ۵ | حذف | بله | — |
| `ret_24` | ln(c_k / c_{k−24}) | log-return | ۲۴ | k | ۲۵ | حذف | بله | با `ema_gap_norm` و `rsi_centered` |
| `body_over_atr` | (c − o) / ATR14 | بدون واحد | ۱۴ | OHLC k | ۱۵ | حذف | بله | با `ret_1` |
| `bb_z20` | (c − SMA20) / STD20 (جمعیت، ddof=0) | بدون واحد | ۲۰ | k | ۲۰ | STD=0 → ۰ | بله | با `rsi_centered` |

**نکته‌ی مهم علّی:** قواعد فیچرها در کد علّی است (هر مقدار فقط از ≤k). اما در `build_brain` آمار normalize (`mu`, `sd`) از **۶۰٪ اول ردیف‌ها** (ثابت) محاسبه می‌شود. این برای RRL آنلاین **مجاز نیست**؛ RRL باید میانگین/انحراف معیار expanding یا rolling و فقط تا زمان پیش‌بینی داشته باشد. (این یک یافته‌ی مستقل است.)

### ۳.۲ مجموعه B/C/E (منبع: `flow_brain.py::extract_features`، snapshot لحظه‌ای)
| فیچر | فرمول | واحد | منبع | ref timestamp | داده‌ی کمینه | NULL/None | علّی؟ | ریسک |
|---|---|---|---|---|---|---|---|---|
| `imbalance_5` | clip(snapshot.imbalance_5) | نسبت [−1,1] | دفتر سفارش Hyperliquid | ts snapshot | ۱ snapshot | `_safe_float` → ۰ | بله (لحظه‌ای) | با `imbalance_20` ۰.۶۸۷ |
| `imbalance_20` | clip(snapshot.imbalance_20) | [−1,1] | همان | ts | ۱ | ۰ | بله | همان |
| `wall_imbalance` | (W_bid − W_ask) / (W_bid + W_ask)؛ وزن دیوار = size × min(1, 0.25 + age/16)، فقط age ≥ ۶ s | [−1,1] | walls | ts | دیوار پایدار | ۰ اگر وزن کل ۰ | بله | — |
| `wall_persistence` | Σ(w·min(1,age/30)) / Σw | [0,1] | walls | ts | دیوار پایدار | ۰ | بله | — |
| `funding_scaled` | clip(funding_rate × ۱۰۰۰) | per-mille | کش مشتقات (Hyperliquid) | زمان کش؛ ممکن است قدیمی باشد | ۱ مقدار | ۰ | بله (گذشته) — کش قدیمی | stage-1 stat ۰.۹۶۸ (معنی نامشخص) |
| `oi_1m_scaled` | clip(oi_change_1m / ۲) | % / ۲ | کش OI | ts | — | ۰ | بله | ۰.۴۴ با `oi_5m_scaled` (همبستگی) |
| `oi_5m_scaled` | clip(oi_change_5m / ۵) | % / ۵ | کش OI | ts | — | ۰ | بله | ۰.۴۴ با `oi_1m_scaled` (همبستگی) |
| `spoof_trap` | ۱ اگر `risk_flags` شامل SPOOF_TRAP یا هر `wall_events.status=SPOOF_TRAP` | binary | trace بخش ۴ | ts snapshot | — | ۰ | (بخش ۴) | — |
| `stop_hunt` | ۱ اگر `risk_flags` شامل STOP_HUNT | binary | trace بخش ۴ | ts snapshot | — | ۰ | (بخش ۴) | — |

> stage-1 برای `funding_scaled`، `oi_1m_scaled`، `oi_5m_scaled` آمار ۰.۹۶۸، ۰.۹۴۱، ۰.۹۶۶ ثبت کرده، اما این اعداد **همبستگی نیستند** و معنی دقیق آن‌ها (مثلاً سهم غیرصفر یا سهم یک مقدار) در stage-1 ثبت نشده. تنها همبستگی ثبت‌شده‌ی OI، `oi_1m`~`oi_5m` = ۰.۴۴ است. معنی این آمار قبل از ablation باید بررسی شود.

## ۴. trace وضعیت `spoof_trap` و `stop_hunt`

### ۴.۱ زنجیره‌ی تولید (کد خوانده‌شده، اجرا نشده)
1. `hyperliquid_stream.py` L161–230: `WallTracker`. دیوار ناپدید شونده با عمر < ۶ s = `SPOOF_TRAP`، در غیر این صورت `PULLED`. `event_ts = now` (زمان snapshot). پنجره‌ی رویداد ۶۰ s گذشته‌نگر (L233).
2. `hyperliquid_stream.py` L290–315 و L521–524: `wall_events` با `parse_l2_book(..., now=snapshot.ts)` به همان snapshot الصاق می‌شود.
3. `runtime.py` L2505–2530: `risk_flags` روی **همان** dict snapshot، قبل از `insert_tick` (L2540) و قبل از `brain.enqueue(snapshot)` (L2696) تنظیم می‌شود.
   - STOP_HUNT = |price_change_1m_pct| ≥ `stop_hunt_fast_move_pct` (0.20) **و** `oi_change_1m < 0`. تغییر ۱m گذشته‌نگر است (`previous_price`).
4. `flow_brain.py::enqueue` (L671–692): `features = extract_features(snapshot)`، سپس `db.add_training_sample(ts=snapshot["ts"], features=...)` (db.py ~L1177). ردیف با `status=PENDING` ذخیره می‌شود.

### ۴.۲ ترتیب زمانی و استفاده از اطلاعات آینده
- ts ردیف آموزشی = ts همان snapshot که flag روی آن تنظیم شده. **ترتیب علّی در کد تأیید شد.**
- برچسب (label) از قیمت بعدی (`price_at_or_after`) در `process_matured` محاسبه می‌شود؛ flag‌ها از آن استفاده نمی‌کنند. **هیچ مسیر آشکار اطلاعات آینده در تولید flag پیدا نشد.**
- داده‌ی کهنه: کش مشتقات (`oi`, `funding`) ممکن است قدیمی باشد؛ این «گذشته» است، نه «آینده».

### ۴.۳ مسیر ورود به مدل‌ها
| مصرف‌کننده | وضعیت |
|---|---|
| `FlowBrain` trained weights | **NOT in training**: `TRAINABLE_FEATURES` آن‌ها را حذف می‌کند؛ وزن‌ها در `predict_features` (L330–335) و هنگام load (L286–290) صفر می‌شوند. |
| `pattern_key()` (flow_brain L216–233) | برچسب `ST` / `SH` اضافه می‌کند؛ کلید pattern_stats و blocklist را تغییر می‌دهد. |
| `pattern_stats` / blocklist (db.py) | از نتیجه‌ی **signals/trades** پر می‌شود (`resolve_signal`، `record_trade_flow_exit`)، نه از `training_samples` مستقیم. |
| `trade_engine.py` L798–805، L1013–1022 | گیت ورود سخت: STOP_HUNT برای brain v1 و SPOOF_TRAP مسدود می‌کند. |
| `brain_v2.py` L190–221 | SPOOF_TRAP → حالت SUSPICION. |
| `learn_brains.py`، `run_brains.py`، `tools/run_bitunix_full_train.py`، `termux/retrain_all_brains.py` | **هیچ ارجاعی** به این دو فیچر ندارند. |

### ۴.۴ نتیجه‌ی trace (بخشی)
- **تأیید شده:** هم‌ترتیبی زمانی در کد؛ عدم استفاده از آینده در تولید؛ حذف از وزن‌های FlowBrain؛ عدم ارجاع در trainerهای research.
- **تأیید نشده:** (الف) منبع هر ردیف (`hyperliquid` یا `bitunix`) در `training_samples`؛ (ب) همترازی empirical مقدار ذخیره‌شده با `ts` در فایل؛ (ج) آیا `pattern_key` با ST/SH در داده‌ی آموزشی ذخیره‌شده وارد یک مدل آماری شده یا فقط گیت است.
- **کمی مشکوک:** `spoof_trap` در ۶۷.۵٪ ردیف ۱ است؛ این با پنجره‌ی ۶۰ s و آستانه‌ی ۶ s سازگار است (تعریف گسترده، نه لزوماً نشت).

**وضعیت پیشنهادی:** هر دو `SUSPECTED_LEAKAGE` بمانند، تا (الف) و (ب) بررسی شوند. `CONFIRMED_LEAKAGE` با شواهد فعلی قابل ادعا نیست. `NOT_USED_IN_TRAINING` برای وزن‌های FlowBrain درست است، اما مانع استفاده در RRL نمی‌شود؛ RRL تا causal review کامل نشود، این دو فیچر را ورودی نمی‌کند.

## ۵. یافته‌های دیگر مرحله‌ی ۲
- normalization در `build_brain` با آمار ثابت ۶۰٪ اول: برای RRL نامجاز (بخش ۳.۱).
- فیچرهای `flow` از snapshot لحظه‌ای، علّی‌اند؛ `funding` از کش با واحد per-mille (۰.۰۰۰۱ → ۰.۱) است. واحد `funding_scaled` در stage-1 هنوز کامل بررسی نشده.
- تیک‌های بازار: ۵۵.۹٪ نرخ funding دقیقاً `1.25e-5` دارند (→ `funding_scaled`=۰.۰۱۲۵)، یعنی احتمالاً مقدار پیش‌فرض/کهنه؛ باید در مرحله‌ی ۳ بررسی شود.
- پیش‌نیاز: کمینه‌ی داده‌ی فیچرهای A تقریباً ۵۰ کندل است (EMA50 و vol-SMA50). مقدار دقیق بعد از اندازه‌گیری.

## ۶. آنچه در این مرحله اجرا یا ادعا نشد
- بررسی ۱m-vs-1h با ۰.۰ bps نقل نشده؛ به‌عنوان مشکوک به artifact خودسازگاری، نیاز به اجرای مجدد.
- `pal validate` در این sandbox `ready: false` می‌دهد چون `raw_market.sqlite3` اینجا نیست؛ این با خطای trades-dir قبلی فرق دارد. ۱۰۸ تست PAL پاس شد.

## ۷. تصمیم‌های باز برای کاربر
1. نگاشت A/B/C/D و جای گروه flow (پیشنهاد: B و C).
2. وضعیت `spoof_trap` / `stop_hunt`: ادامه‌ی `SUSPECTED_LEAKAGE` تا بررسی (الف) و (ب)، یا تغییر به `INSUFFICIENT_EVIDENCE`.
3. سیاست داده‌ی گم‌شده: پیشنهاد حذف ردیف (نه صفر کردن) برای فیچرهای A؛ برای فیچرهای flow صفر مشروط به flag کمبود داده.
4. **تعارض منبع داده:** کاربر Hyperliquid را برای PAL کنار گذاشته است، اما فیچرهای flow (B/C و دو ریسک) از stream و کش Hyperliquid می‌آیند. آیا برای RRL استفاده‌ی این منبع مجاز است؟ اگر نه، گروه B/C/D بدون منبع جایگزین قابل اجرا نیست.
