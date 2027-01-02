# PAL offline research lab: Termux / Linux

Scope: **offline, historical-only, read-only research.**
No API, no WebSocket, no online connection, no orders, no trading.
HyperFlow and Shadow databases are never written. Heavy runs start only when you type the command.

## What is tested (and what is not)

Tested in the development sandbox (Linux, Python 3.x, with `HOME` set to a scratch directory):

- `install_termux.sh` copies the code, creates `config/local.json`, and runs a smoke check.
- With no CSV data it stops with exit 1 and a clear message.
- With the CSVs copied in, `build-dataset` rebuilds the offline dataset. Its content fingerprint matches the pinned value, and `verify-data` returns OK.
- `status`, `validate` (exit 2 when the HyperFlow raw database is absent, which is intended), `lab-list`, `export-json`, `test-termux`.
- `gen2-dev` refuses without `--execute`.
- The full unit suite and the Termux test file pass.

**Not tested:**

- On a real Termux device. Only a Linux shell with a fake `HOME` was used.
- `ingest` from a real HyperFlow SQLite file. No such file exists in the sandbox. The reader is not verified against real data.
- A full `gen2-dev --execute` run on the Termux copy. It is not run automatically, and it has not been run here.

## 1. Install (once)

Needs Python 3.10+ with `sqlite3`. In Termux: `pkg install python`.

From the repository folder `my_project/apps/pal`:

```sh
bash install_termux.sh
```

This copies the code to `~/futures-scalp-pal`. It never copies data, experiments, reports, logs, archive, or `config/local.json`.

The first run stops with exit 1 until the data is in place. That is expected.

## 2. Put the offline CSVs in place

Copy the 1-minute CSV folder from the repository root:

```sh
mkdir -p ~/futures-scalp-pal/offline_source/data/bitunix_bybit_1m
cp ../../data/bitunix_bybit_1m/*.csv ~/futures-scalp-pal/offline_source/data/bitunix_bybit_1m/
```

Then run the installer again. It should now print `install OK` and `data check`. It exits 1 until the dataset is built (step 3), which is correct.

```sh
cd ~/futures-scalp-pal
bash install_termux.sh
```

## 3. Build and verify the offline dataset (once)

```sh
cd ~/futures-scalp-pal
./run_pal.sh build-dataset
./run_pal.sh verify-data
```

`build-dataset` rebuilds from the CSVs and accepts the result only if its content fingerprint equals the pinned value (`db198a8e…`). Otherwise it discards the build and writes nothing. `verify-data` exits 2 on any missing, unreadable, or mismatched dataset. There is no fallback to an older dataset.

The file sha256 of the dataset is not the gate. It depends on the install path, because the gzip metadata stores the absolute manifest paths.

## 4. Check status

```sh
./run_pal.sh status        # resolved paths, flags, which inputs exist
./run_pal.sh validate      # exit 2 if an input is missing (expected if HyperFlow DB is absent)
./run_pal.sh lab-list      # registered algorithms
./run_pal.sh test-termux   # light Termux checks (about 2 s)
```

Safety flags in `config/local.json` must stay: `online_feeds_enabled: false`, `live_execution_enabled: false`.

## 5. Run the development experiment (explicit command only)

Reads offline historical data (train and validation periods only). Takes minutes. Does not run automatically.

```sh
./run_pal.sh gen2-dev --execute
```

Without `--execute` it refuses.

## 6. Ingest from a SQLite file (explicit command only, read-only)

Only when you have a real HyperFlow raw market database and have identified it as the data source. Set its path in `config/local.json` as the `raw_market_db` value. The reader opens it read-only. This path is **not verified against real data**.

```sh
./run_pal.sh ingest
```

## 7. Export

```sh
./run_pal.sh export-json                  # writes exports/pal_export.json
./run_pal.sh export-json --out FILE.json  # custom file
```

The export is one JSON document built from committed pointers. It is not a copy of the data.

## Failure messages

| Message | Meaning | Action |
|---|---|---|
| `DATASET_MISSING` | dataset not built | `./run_pal.sh build-dataset` |
| `DATASET_FINGERPRINT_MISMATCH` | dataset differs from the pinned value | rebuild from the CSVs; do not edit the pin |
| `DATASET_UNREADABLE` | file is corrupt | rebuild |
| `BUILT_FINGERPRINT_MISMATCH` | a fresh build differs from the pin | build discarded; check the CSVs (`verify-data` checks their sha256) |
| `SOURCE_MISSING` | a manifest CSV is not in `offline_source/data/bitunix_bybit_1m/` | copy the full CSV folder |
| `gen2-dev reads offline historical data` | `--execute` missing | add `--execute` |

## Files

- `install_termux.sh`: installer. Copies code, creates config, runs the data check.
- `run_pal.sh`: runner for all commands above.
- `pal/termux_tools.py`: stdlib helper (`install-copy`, `status`, `verify-data`, `build-dataset`, `export-json`).
- `config/local.example.json`: template config. Copied to `config/local.json` on install.
- `requirements.txt`: no third-party packages.
- `tests/test_termux.py`: Termux checks, 21 tests.
