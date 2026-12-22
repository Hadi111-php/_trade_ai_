import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
RAW_BYBIT_PASTE = os.path.join(ROOT, "data", "raw", "bybit", "user_paste", "btcusdt_linear_1h_200_user_paste.json")
RAW_BITUNIX_PASTE = os.path.join(ROOT, "data", "raw", "bitunix", "user_paste", "btcusdt_futures_1h_user_paste.json")
RAW_BYBIT_MIRROR_1H = os.path.join(ROOT, "data", "raw", "bybit", "github_mirror", "BTCUSDT_LINEAR_1H_from_2021-12-02.csv")
