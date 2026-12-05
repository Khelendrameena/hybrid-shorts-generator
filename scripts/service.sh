#!/usr/bin/env bash
# Hybrid Shorts Generator ko background service ki tarah chalao —
# ek baar start, phir crash ho to apne aap restart (supervisor loop).
# run.sh baar-baar haath se chalane ki zaroorat khatm.
#
#   scripts/service.sh start | stop | status | restart | logs
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PIDFILE="$ROOT/.service.pid"
LOGFILE="$ROOT/service.log"

is_running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }

case "${1:-}" in
  start)
    if is_running; then
      echo "Pehle se chal raha hai (PID $(cat "$PIDFILE"))"
      exit 0
    fi
    setsid nohup bash "$ROOT/scripts/supervisor.sh" >>"$LOGFILE" 2>&1 &
    echo $! >"$PIDFILE"
    echo "Service start ho gaya (PID $(cat "$PIDFILE"))"
    echo "App: http://localhost:3000 — logs: scripts/service.sh logs"
    ;;
  stop)
    if is_running; then
      kill -- -"$(cat "$PIDFILE")" 2>/dev/null || kill "$(cat "$PIDFILE")" 2>/dev/null
      sleep 1
      rm -f "$PIDFILE"
      echo "Service band ho gaya"
    else
      echo "Service chal hi nahi raha"
    fi
    ;;
  status)
    if is_running; then
      echo "Chal raha hai (supervisor PID $(cat "$PIDFILE"))"
      curl -s -o /dev/null http://localhost:8000/ && echo "Backend: OK (localhost:8000)" || echo "Backend: jawab nahi de raha"
      curl -s -o /dev/null http://localhost:3000 && echo "Frontend: OK (localhost:3000)" || echo "Frontend: jawab nahi de raha"
    else
      echo "Band hai — start karne ke liye: scripts/service.sh start"
    fi
    ;;
  restart)
    "$0" stop
    sleep 1
    "$0" start
    ;;
  logs)
    tail -n 100 -f "$LOGFILE"
    ;;
  *)
    echo "Usage: scripts/service.sh start|stop|status|restart|logs"
    exit 1
    ;;
esac
