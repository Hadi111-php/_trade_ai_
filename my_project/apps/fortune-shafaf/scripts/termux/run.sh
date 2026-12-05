#!/usr/bin/env bash
# =============================================================================
#  run.sh — میان‌بُر مطلق: بدون نیاز به PATH، بدون نیاز به نصب دستورها
#
#     bash scripts/termux/run.sh start
#     bash scripts/termux/run.sh status
#
#  اگر «shafaf: command not found» گرفتی، همیشه این کار می‌کند.
#  مسیر واقعی: همان service.sh است.
# =============================================================================
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
exec bash "$ROOT/scripts/termux/service.sh" "${@:-status}"
