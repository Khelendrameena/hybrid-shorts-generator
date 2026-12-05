#!/usr/bin/env bash
# Ek baar ka setup: PC/WSL start hote hi Shorts Generator service
# apne aap chale, taaki roz ka auto upload kabhi miss na ho.
# Pehle systemd (WSL me /etc/wsl.conf me systemd on ho to), warna
# cron @reboot, warna Windows Task Scheduler ke steps print honge.
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "$HOME/.config/systemd/user"
  cat >"$HOME/.config/systemd/user/hybrid-shorts.service" <<EOF
[Unit]
Description=Hybrid AI Shorts Generator (auto mode)
After=network-online.target

[Service]
WorkingDirectory=$ROOT
ExecStart=/bin/bash $ROOT/run.sh
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now hybrid-shorts.service
  echo "✓ systemd user service lag gaya — WSL start hote hi app apne aap chalega."
  echo "  Status dekhne ke liye: systemctl --user status hybrid-shorts"
elif command -v crontab >/dev/null 2>&1; then
  (crontab -l 2>/dev/null | grep -v "hybrid-shorts-generator"; \
   echo "@reboot sleep 10 && bash $ROOT/scripts/service.sh start # hybrid-shorts-generator") | crontab -
  bash "$ROOT/scripts/service.sh" start
  echo "✓ cron @reboot lag gaya, aur service abhi bhi start kar di hai."
  echo "  Note: cron wala rasta WSL khulne par chalega; WSL band to app band."
else
  echo "systemd/cron nahi mila. Windows Task Scheduler se lagao (2 minute):"
  echo "  1. Task Scheduler kholo → Create Basic Task → naam: HybridShorts"
  echo "  2. Trigger: When I log on"
  echo "  3. Action: Start a program → Program: wsl.exe"
  echo "     Arguments: -u root -- bash -lc \"cd $ROOT && bash scripts/service.sh start\""
  echo "  4. Finish. Phir ek baar abhi chala kar test kar lo:"
  echo "     bash scripts/service.sh start"
fi
