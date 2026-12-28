-- دفتر معاملات کاغذی (PAPER) با ممیزی append-only. هیچ UPDATE/DELETE مجاز نیست.
-- applied_to_live همیشه 0 است؛ مسیر زنده در این نسخه ارسال نمی‌کند.
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS paper_orders(
  id INTEGER PRIMARY KEY,
  wallet TEXT NOT NULL CHECK (wallet IN ('bybit_paper','bitunix_paper')),
  symbol TEXT NOT NULL, side TEXT NOT NULL CHECK (side IN ('LONG','SHORT')),
  entry_ts_ms INTEGER NOT NULL, entry_price REAL NOT NULL,
  exit_ts_ms INTEGER, exit_price REAL,
  notional_usdt REAL NOT NULL, leverage REAL NOT NULL CHECK (leverage <= 5),
  fee_bps REAL NOT NULL, slippage_bps REAL NOT NULL,
  net_pnl_usdt REAL, decision_source TEXT NOT NULL,
  rule_version TEXT NOT NULL, data_source_file TEXT NOT NULL,
  applied_to_live INTEGER NOT NULL DEFAULT 0 CHECK (applied_to_live = 0));
CREATE TABLE IF NOT EXISTS paper_audit(
  id INTEGER PRIMARY KEY, ts_ms INTEGER NOT NULL, event TEXT NOT NULL,
  order_id INTEGER, payload TEXT NOT NULL);
-- قفل‌های append-only: به‌روزرسانی و حذف ممنوع است
CREATE TRIGGER IF NOT EXISTS no_update_orders BEFORE UPDATE ON paper_orders
BEGIN SELECT RAISE(ABORT, 'paper_orders is append-only'); END;
CREATE TRIGGER IF NOT EXISTS no_delete_orders BEFORE DELETE ON paper_orders
BEGIN SELECT RAISE(ABORT, 'paper_orders is append-only'); END;
CREATE TRIGGER IF NOT EXISTS no_update_audit BEFORE UPDATE ON paper_audit
BEGIN SELECT RAISE(ABORT, 'paper_audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS no_delete_audit BEFORE DELETE ON paper_audit
BEGIN SELECT RAISE(ABORT, 'paper_audit is append-only'); END;
