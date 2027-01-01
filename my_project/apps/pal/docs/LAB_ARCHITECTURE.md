# PAL — معماری آزمایشگاه الگوریتمی (اصلاح معماری)

وضعیت: **RESEARCH_ONLY / SYNTHETIC ONLY**. هیچ داده‌ی واقعی، اتصال صرافی، اجرای سفارش، یا تغییر در brain، DB موجود، داشبورد یا منبع داده انجام نشده است.

## ۱. تعریف اصلاح‌شده
PAL یک آزمایشگاه الگوریتمی مستقل است. مغزها (brains) الگوریتم‌های مستقل‌اند، نه الزاماً مدل ML. هسته‌ی PAL ثبت، اجرا، ارزیابی و مقایسه‌ی الگوریتم‌ها را انجام می‌دهد؛ افزودن الگوریتم جدید نیازی به تغییر هسته ندارد.

## ۲. نگاشت اجزای هسته به ماژول‌ها
| جزء خواسته‌شده | ماژول | توضیح |
|---|---|---|
| Algorithm Registry | `pal/lab/registry.py`, `algorithms/registry/` | نسخه‌های غیرقابل بازنویسی؛ هر نسخه یک فایل JSON با hash محتوا |
| Algorithm Development Interface / SDK | `pal/lab/sdk.py` | کلاس پایه `Algorithm`، قرارداد سیگنال، اعتبارسنجی پارامتر |
| Algorithm Execution Engine | `pal/lab/execution.py` | اجرای sandbox‌شده روی شبکه‌ی تصمیم؛ خطا ثبت می‌شود؛ سیگنال نامعتبر حذف |
| Data Synchronization Engine | `pal/lab/dataset.py`, `pal/lab/timeline.py` | هم‌زمانی چند صرافی با as-of؛ هر مشاهده زمان صرافی، زمان دریافت و زمان دسترس دارد |
| Feature and Relationship Engine | `pal/lab/features.py` | نسبت، تغییر نسبی، لگاریتم، spread، OLS (beta و residual)، همبستگی، lead-lag |
| Experiment Engine | `pal/lab/experiments.py` | اجرای کامل، ثبت هر اجرا (حتی شکست‌خورده و رد‌شده)، نوشتن یک‌باره |
| Backtesting / Historical Evaluation | `pal/lab/evaluate.py` | ورود/خروج، هزینه‌ی دقیق، پوشش‌نداشتن همپوشانی |
| Metrics and Statistical Validation | `pal/lab/evaluate.py` | net mean، median، t-stat، bootstrap CI، max drawdown |
| Versioning and Experiment Registry | `registry.py` + `experiments.py` | `experiments/lab/` + `index.jsonl` |
| Results Comparison and Reporting | `pal/lab/report.py`, `pal/lab/cli.py` | رتبه‌بندی بر اساس net پس از هزینه؛ نرخ برد فقط اطلاعاتی |

## ۳. قرارداد رکورد الگوریتم
فیلدهای الزامی (اعتبارسنجی fail-closed در `contract.py`):
`algorithm_id`، `name`، `version` (MAJOR.MINOR.PATCH)، `family`، `formula`، `input_variables`، `parameters`، `parameter_ranges`، `signal_conditions`، `invalidation_conditions`، `evaluation_horizons_s`، `required_sources`، `output_schema`، `implementation`، `notes`.

- `implementation` فقط به کلاس‌های کاتالوگ بازبینی‌شده‌ی `pal/lab/builtin.py` اشاره می‌کند. رکورد هرگز کدی را از فایل بارگذاری یا اجرا نمی‌کند.
- منبع `hyperliquid` رد می‌شود (کنار گذاشته شده). منابع مجاز: `bitunix`، `bybit`، `synthetic`.
- فرمول‌های نوشته‌شده توسط کاربر همچنان فقط از طریق DSL امن `pal.formula` می‌روند؛ اجرای پایتون/JS از فایل داده‌شده ممنوع است.

## ۴. افزودن الگوریتم بدون تغییر هسته
1. کلاس `Algorithm` با `decide(view, params, roles)` بنویسید (فقط از `view` داده بخوانید).
2. کلاس را به کاتالوگ اضافه کنید، رکورد را با فیلدهای بالا بسازید.
3. `python3 -m pal lab register-builtins` (یا برای الگوریتم خارجی: `validate-record` و ثبت).
4. `run` / `sweep` / `replicate` اجرا کنید؛ همه‌ی اجراها ثبت می‌شوند.

## ۵. زمان‌ها (قواعد سخت)
| زمان | معنی |
|---|---|
| `exchange_ts_ms` | زمان ثبت‌شده‌ی صرافی |
| `receive_ts_ms` | زمان دریافت در سیستم |
| `available_ts_ms` = max(exchange, receive) | اولین لحظه‌ای که تصمیم می‌تواند از داده استفاده کند |
| `decision_ts_ms` = t | شبکه‌ی تصمیم؛ فقط `available_ts ≤ t` خوانده می‌شود |
| `execution_ts_ms` | اولین مشاهده‌ی همان صرافی با `available_ts > t` |

ورود: اولین قیمت بعد از t (نه قیمت در لحظه‌ی t و نه open کندلی که سیگنال را ساخته). خروج: اولین قیمت در یا بعد از `entry + horizon`.

## ۶. sandbox و بررسی علّی
- الگوریتم فقط `CausalView` می‌گیرد؛ خواندن قیمت بعد از t خطای `LookaheadError` می‌دهد.
- **بررسی علّی (causal check):** اجرا روی داده‌ی کامل و روی نسخه‌های کوتاه‌شده‌ی داده (در نقاط ۳۵٪ و ۷۰٪). هر تفاوت در سیگنال‌های تصمیم‌های `t ≤ cut` یعنی نشت اطلاعات؛ وضعیت `CAUSAL_VIOLATION`.
- خطا در هر تصمیم ثبت و اجرا ادامه می‌یابد؛ بیش از ۵۰ خطا = `FAILED`.
- **محدودیت‌ها:** بررسی علّی نشت از طریق دستگیره‌ی داده (`view`) را می‌گیرد. دسترسی‌های جانبی (متغیر سراسری، فایل، شبکه) را نمی‌گیرد؛ این‌ها با قواعد SDK و بازبینی کد کنترل می‌شوند، نه با sandbox سطح پردازش.

## ۷. قوانین ارزیابی (`lab_eval_v2_hedged`)
- هزینه‌ی هر پا: کارمزد taker دقیق از `cost_model` (بدون hardcode) × 2 + slippage (5 bps هر طرف) × 2.
- سیگنال‌های جفت/سه‌تایی یک پای مخالف با نوتیونال برابر دارند (`hedge_venue`, `hedge_symbol`). هر پا هزینه‌ی جدا می‌دهد.
- همپوشانی روی همان کلید (پا‌ها) رد می‌شود و شمارش می‌شود.
- رتبه‌بندی: `net_mean_bps` بعد از هزینه، با `n ≥ min_trades` (۳۰). نرخ برد فقط اطلاعاتی است و در رتبه‌بندی نیست.
- نسخه‌ی v1 (single-leg، ۳۶ رکورد اولیه‌ی دمو) حذف نشده و با `evaluation_version` مشخص است (فیلد نبودن = v1).

## ۸. داده و سیاست
- **فقط SYNTHETIC.** هر دیتاست برچسب `SYNTHETIC` دارد. `lab.real_data_enabled=false` است و داده‌ی `REAL` با `PolicyError` رد می‌شود (بدون رکورد، چون اجرای معتبر نیست).
- تولیدکننده‌ی داده (`pal/lab/synthetic.py`) ساختار نقشه‌شده را در بخش `truth` ثبت می‌کند؛ الگوریتم‌ها به آن دسترسی ندارند.
- سه‌صرافی: فقط با دو منبع مجاز (Bitunix، Bybit) الگوریتم‌های سه‌تایی روی داده‌ی واقعی اجرا نمی‌شوند؛ تا منبع سوم مجاز نشود، فقط synthetic.
- کارمزد VENUE_* در کانفیگ فقط برای حسابِ synthetic است (`venue_fee_map_note`).

## ۹. الگوریتم‌های نمونه (SYNTHETIC-tested، اعتبارسنجی‌نشده)
| ID | خانواده | رابطه | ارزیابی |
|---|---|---|---|
| SYN-ALG-01 | ratio | z-score لگاریتم نسبت A/B | جفت، hedged |
| SYN-ALG-02 | spread | باقی‌مانده‌ی OLS (beta) | جفت، hedged (هج نوتیونال برابر، نه beta-weighted) |
| SYN-ALG-03 | lead_lag | A پیشروی B با lag k | تک‌پا روی B |
| SYN-ALG-04 | triangle | باقی‌مانده‌ی OLS روی B و C | سه‌تایی؛ هج فقط روی B (C هج نشده) |
| SYN-ALG-05 | rule | همبستگی + حرکت k-sigma | تک‌پا روی A |
| SYN-ALG-06 | adaptive | EWMA z با نیم‌عمر تطبیقی | جفت، hedged |
| SYN-ALG-07 | ml | رگرسیون لجستیک آنلاین، فقط برچسب‌های حل‌شده | جفت، hedged |

همه‌ی پارامترها در بازه‌ی رکورد تعریف شده‌اند و قابل تنظیم‌اند؛ آستانه‌ها باید با آزمایش کالیبره شوند.

## ۱۰. نتایج آزمایش‌های synthetic (فقط ساختار و خط لوله)
آزمایش replication: هر الگوریتم، سه seed (21، 22، 23)، هر seed ۳۶۰۰ ثانیه، planted در برابر null، با بررسی علّی. گزارش‌ها در `reports/lab/replication_*.md`.

میانگین gross (بps) در ۳ seed، horizon=۶۰ ثانیه:
| الگوریتم | planted | null | net (planted) |
|---|---|---|---|
| SYN-ALG-01 | 12.2 | −2.1 | مثبت در هیچ seed نیست |
| SYN-ALG-02 | 10.9 | −1.4 | ... |
| SYN-ALG-04 | 11.7 | −0.7 | ... |
| SYN-ALG-06 | 13.0 | −1.6 | ... |
| SYN-ALG-07 (ML) | −0.3 | −1.1 | بدون تفاوت با null |
| SYN-ALG-03 | n بسیار کم | | ساختار planted بین A و C است، نه A و B (نقش‌ها مطابق نیست) |
| SYN-ALG-05 | n بسیار کم | | غیرقابل نتیجه‌گیری |

**خوانش:** در داده‌ی نقشه‌شده، الگوریتم‌های جفت/سه‌تایی حدود ۱۰ bps gross بیشتر از null می‌گیرند، اما هزینه‌ی گرد‌سفر جفت‌شده حدود ۴۴ bps است؛ بنابراین net در همه‌ی seedها و horizonهای ۱۰ تا ۳۰۰ ثانیه منفی است. هیچ الگوریتمی در این داده سود خالص پایدار نشان نداد. نتایج horizon=۹۰۰ به دلیل n کم (۲ تا ۹) قابل استناد نیستند.

## ۱۱. محدودیت‌ها و گام‌های بعد
- نتایج فقط synthetic‌اند و اعتبار بازار ندارند.
- سه seed کم است؛ تکرار بیشتر در مرحله‌ی بعد.
- نقش‌های پیش‌فرض SYN-ALG-03 با ساختار planted هم‌خوان نیست (lead بین A و C است). یک اجرای با نقش‌های جابه‌جاشده‌ی مجزا لازم است.
- هزینه‌ی بالای taker؛ بررسی maker/limit fill فقط با مجوز و مشخص‌کردن مدل پرشدن.
- دسترسی به داده‌ی واقعی و منبع سوم: نیاز به مجوز صریح.
