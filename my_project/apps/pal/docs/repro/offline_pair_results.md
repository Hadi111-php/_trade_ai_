# Offline BTC Bitunix ↔ Bybit: full results table (generated)

Dataset sha256 (built file): `30ec179c1ca6417c80239425f35e6936c292bd25781503da6483f13134dd0dfc`  
Net = after costs (cm_v1: taker fees + 5 bps/side slippage; funding not modeled). Base cost ≈ 22 bps; hedged cost ≈ 43 bps. Horizons below 60 s are NOT_TESTABLE_YET (1-minute data).

| algorithm | experiment_id | status | arm | horizon_s | n | net mean | net median | 95% CI | gross mean | cost mean | status note |
|---|---|---|---|---|---|---|---|---|---|---|---|
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | base | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | base | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | base | 60 | 8406 | -22.03 | -22.00 | [-22.15, -21.90] | -0.03 | 22.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | base | 180 | 8120 | -22.05 | -22.00 | [-22.29, -21.82] | -0.05 | 22.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | base | 300 | 7732 | -22.18 | -22.09 | [-22.48, -21.90] | -0.18 | 22.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | base | 900 | 5323 | -21.82 | -22.17 | [-22.39, -21.20] | 0.18 | 22.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | hedged | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | hedged | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | hedged | 60 | 8406 | -42.99 | -42.99 | [-43.05, -42.94] | 0.01 | 43.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | hedged | 180 | 8120 | -42.96 | -42.95 | [-43.02, -42.91] | 0.04 | 43.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | hedged | 300 | 7732 | -42.89 | -42.92 | [-42.95, -42.83] | 0.11 | 43.00 | |
| SYN-ALG-01@1.1.0 | EXP-bd9f5fca9a284fa7 | OK | hedged | 900 | 5323 | -42.88 | -42.90 | [-42.95, -42.81] | 0.12 | 43.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | base | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | base | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | base | 60 | 3883 | -21.88 | -22.00 | [-22.07, -21.70] | 0.12 | 22.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | base | 180 | 3810 | -21.84 | -21.98 | [-22.14, -21.56] | 0.16 | 22.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | base | 300 | 3690 | -21.77 | -22.00 | [-22.15, -21.38] | 0.23 | 22.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | base | 900 | 3042 | -21.47 | -21.96 | [-22.26, -20.72] | 0.53 | 22.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | hedged | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | hedged | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | hedged | 60 | 3883 | -42.93 | -43.00 | [-43.03, -42.85] | 0.07 | 43.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | hedged | 180 | 3810 | -42.94 | -42.96 | [-43.02, -42.85] | 0.06 | 43.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | hedged | 300 | 3690 | -42.93 | -42.94 | [-43.06, -42.83] | 0.07 | 43.00 | |
| SYN-ALG-02@1.1.0 | EXP-f086eb76cb894c7e | OK | hedged | 900 | 3042 | -42.84 | -42.93 | [-42.94, -42.73] | 0.16 | 43.00 | |
| SYN-ALG-03@1.1.0 | EXP-b0fb75620baa4855 | NOT_TESTABLE_YET | — | — | — | — | — | — | — | — | roles ['C'] not available in dataset 'offline_btc_bitunix_bybit_2026_08_11'; needs ['A', 'B', 'C'] |
| SYN-ALG-04@1.1.0 | EXP-1355694f9a284c01 | NOT_TESTABLE_YET | — | — | — | — | — | — | — | — | roles ['C'] not available in dataset 'offline_btc_bitunix_bybit_2026_08_11'; needs ['A', 'B', 'C'] |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | base | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | base | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | base | 60 | 14384 | -22.10 | -22.00 | [-22.20, -22.00] | -0.10 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | base | 180 | 12806 | -21.98 | -22.09 | [-22.16, -21.81] | 0.02 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | base | 300 | 11497 | -21.99 | -22.20 | [-22.20, -21.76] | 0.01 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | base | 900 | 6959 | -22.23 | -22.56 | [-22.76, -21.73] | -0.23 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | hedged | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | hedged | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | hedged | 60 | 14384 | -22.10 | -22.00 | [-22.20, -22.00] | -0.10 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | hedged | 180 | 12806 | -21.98 | -22.09 | [-22.16, -21.81] | 0.02 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | hedged | 300 | 11497 | -21.99 | -22.20 | [-22.20, -21.76] | 0.01 | 22.00 | |
| SYN-ALG-05@1.1.0 | EXP-9c1bfbbd5ac64998 | OK | hedged | 900 | 6959 | -22.23 | -22.56 | [-22.76, -21.73] | -0.23 | 22.00 | |
| SYN-ALG-06@1.1.0 | EXP-89e89e7f8800449a | OK | both | — | 0 | — | — | — | — | — | NO_SIGNALS (no trades at these parameters) |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | base | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | base | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | base | 60 | 71685 | -22.04 | -22.00 | [-22.09, -22.00] | -0.04 | 22.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | base | 180 | 39330 | -22.03 | -22.00 | [-22.12, -21.93] | -0.03 | 22.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | base | 300 | 27159 | -22.08 | -22.09 | [-22.24, -21.93] | -0.08 | 22.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | base | 900 | 10659 | -22.00 | -22.00 | [-22.39, -21.60] | 0.00 | 22.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | hedged | 10 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 10s is below data resolution 60s |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | hedged | 30 | — | — | — | — | — | — | NOT_TESTABLE_YET: horizon 30s is below data resolution 60s |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | hedged | 60 | 71685 | -43.00 | -43.00 | [-43.01, -42.98] | 0.00 | 43.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | hedged | 180 | 39330 | -43.00 | -43.00 | [-43.02, -42.98] | 0.00 | 43.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | hedged | 300 | 27159 | -42.98 | -42.99 | [-43.00, -42.95] | 0.02 | 43.00 | |
| SYN-ALG-07@1.2.0 | EXP-22fed2a43b844d01 | OK | hedged | 900 | 10659 | -42.97 | -42.99 | [-43.02, -42.93] | 0.03 | 43.00 | |

## Status summary

| algorithm | status | note |
|---|---|---|
| SYN-ALG-01@1.1.0 | OK | 53874 signals |
| SYN-ALG-02@1.1.0 | OK | 23796 signals |
| SYN-ALG-03@1.1.0 | NOT_TESTABLE_YET | roles ['C'] not available in dataset 'offline_btc_bitunix_bybit_2026_08_11'; needs ['A', 'B', 'C'] |
| SYN-ALG-04@1.1.0 | NOT_TESTABLE_YET | roles ['C'] not available in dataset 'offline_btc_bitunix_bybit_2026_08_11'; needs ['A', 'B', 'C'] |
| SYN-ALG-05@1.1.0 | OK | 96792 signals |
| SYN-ALG-06@1.1.0 | NO_SIGNALS | 0 signals |
| SYN-ALG-07@1.2.0 | OK | 792822 signals |
