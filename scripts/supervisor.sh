#!/usr/bin/env bash
# Watchdog loop: run.sh ko chalao, band ho to 5 second me phir chalao.
# scripts/service.sh isi ko background me chalata hai — haath se
# chalane ki cheez nahi hai.
cd "$(dirname "$0")/.." || exit 1
while true; do
  echo "[service] $(date '+%Y-%m-%d %H:%M:%S') — app start ho raha hai"
  bash run.sh
  echo "[service] $(date '+%Y-%m-%d %H:%M:%S') — app band hua, 5s me restart"
  sleep 5
done
