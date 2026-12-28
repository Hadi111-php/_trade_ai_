import csv, hashlib, json, os, sqlite3, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import depth_quality_check as Q
import depth_db_import as D

HDR = ["recv_ts_ms", "recv_utc", "symbol", "best_bid", "best_ask", "mid", "spread_bps",
       "bid_depth_5", "ask_depth_5", "imb_5", "bid_depth_15", "ask_depth_15", "imb_15", "raw_json"]

def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(HDR); w.writerows(rows)

def row(ts, bid=100.0, ask=100.1, sym="BTCUSDT"):
    mid = (bid + ask) / 2
    return [ts, "", sym, bid, ask, mid, (ask - bid) / mid * 1e4, 1, 1, 0.0, 1, 1, 0.0, "{}"]

def manifest(path):
    with open(path, "rb") as f:
        h = hashlib.sha256(f.read()).hexdigest()
    with open(path, encoding="utf-8") as f:
        n = sum(1 for _ in f) - 1
    with open(path + ".manifest.json", "w", encoding="utf-8") as f:
        json.dump({"sha256": h, "rows": n}, f)

class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = os.path.join(self.d, "bitunix_depth_BTCUSDT_20261227.csv")
        write_csv(self.p, [row(1000), row(6000), row(6000), row(40000, bid=101, ask=100)])
        manifest(self.p)

    def test_quality_flags_dup_gap_crossed(self):
        r = Q.check_file(self.p, 5.0, 15.0)
        self.assertEqual(r["duplicate_ts"], 1)
        self.assertEqual(r["crossed_book"], 1)
        # ردیف با book متقاطع از گپ‌ها کنار گذاشته می‌شود (شمارش جدا در crossed_book)، پس گپ بزرگی نمی‌ماند
        self.assertEqual(r["gaps_over_max"], 0)
        self.assertEqual(r["status"], "WARN")

    def test_sha_mismatch_is_error(self):
        with open(self.p, "a", encoding="utf-8") as f:
            f.write("\n")  # تغییر فایل بعد از manifest
        r = Q.check_file(self.p, 5.0, 15.0)
        self.assertEqual(r["status"], "ERROR")

    def test_import_idempotent_and_audited(self):
        db = os.path.join(self.d, "t.sqlite3")
        con = sqlite3.connect(db); con.executescript(D.SCHEMA)
        first = D.import_file(con, self.p)
        second = D.import_file(con, self.p)
        self.assertIn("skipped", second)
        n = con.execute("SELECT COUNT(*) FROM depth_snapshots").fetchone()[0]
        self.assertEqual(n, first["rows_inserted"])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM imports").fetchone()[0], 1)
        con.close()

    def test_paper_ledger_is_append_only(self):
        db = os.path.join(self.d, "p.sqlite3")
        con = sqlite3.connect(db)
        con.executescript(open(os.path.join(HERE, "..", "db", "paper_ledger_schema.sql"), encoding="utf-8").read())
        con.execute("INSERT INTO paper_orders(wallet,symbol,side,entry_ts_ms,entry_price,notional_usdt,leverage,fee_bps,slippage_bps,decision_source,rule_version,data_source_file) VALUES('bitunix_paper','BTCUSDT','LONG',1,100,100,5,6,2,'test','v0','f.csv')")
        con.commit()
        with self.assertRaises(sqlite3.DatabaseError):
            con.execute("UPDATE paper_orders SET notional_usdt=1")
        with self.assertRaises(sqlite3.DatabaseError):
            con.execute("DELETE FROM paper_orders")
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("INSERT INTO paper_orders(wallet,symbol,side,entry_ts_ms,entry_price,notional_usdt,leverage,fee_bps,slippage_bps,decision_source,rule_version,data_source_file) VALUES('bitunix_paper','BTCUSDT','LONG',1,100,100,6,6,2,'t','v0','f')")
        con.close()

if __name__ == "__main__":
    unittest.main()
