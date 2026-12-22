@echo off
chcp 65001 >nul
title Futures Scalp Lab - AUTO (offline test)
cd /d "%~dp0"

set PY=python
where python >nul 2>nul || set PY=py

echo ============================================================
echo   Offline test - real CSV fixture (data/btcusdt_1h_bybit.csv), 500 ticks, PAPER only
echo ============================================================
%PY% -m scalplab auto --data csv --csv data/btcusdt_1h_bybit.csv --max-ticks 500 --seed 7
echo.
echo Done. Press any key to close.
pause >nul
