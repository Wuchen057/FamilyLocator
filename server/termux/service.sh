#!/usr/bin/env bash
# FamilyLocator Termux 运维管理脚本
# 用法: ./service.sh {start|stop|restart|status|logs|backup}

set -u

# 解析真实路径（兼容软链接 ~/fl）
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
SERVER_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="${FL_CONFIG:-$HOME/family-locator/config.env}"

if [ -f "$CONFIG_FILE" ]; then
  # shellcheck disable=SC1090
  . "$CONFIG_FILE"
fi

RUNTIME_DIR="${RUNTIME_DIR:-$HOME/family-locator}"
DB_PATH="${DB_PATH:-$RUNTIME_DIR/family_locator.db}"
WEB_PORT="${WEB_PORT:-8082}"
GPS_PORT="${GPS_PORT:-5055}"
ENABLE_SAKURA_FRP="${ENABLE_SAKURA_FRP:-1}"
SAKURA_FRP_BIN="${SAKURA_FRP_BIN:-$RUNTIME_DIR/bin/frpc}"
SAKURA_FRP_ARGS="${SAKURA_FRP_ARGS:-}"

LOG_DIR="$RUNTIME_DIR/logs"
RUN_DIR="$RUNTIME_DIR/run"
BACKUP_DIR="$RUNTIME_DIR/backups"

WATCHDOG_PID_FILE="$RUN_DIR/watchdog.pid"
SERVER_PID_FILE="$RUN_DIR/server.pid"
FRP_PID_FILE="$RUN_DIR/frpc.pid"

WATCHDOG_LOG="$LOG_DIR/watchdog.log"
SERVER_LOG="$LOG_DIR/server.log"
FRP_LOG="$LOG_DIR/frpc.log"

PYTHON_BIN="$(command -v python3 || command -v python || true)"

is_running() {
  local pf="$1"
  if [ -f "$pf" ]; then
    local pid
    pid="$(cat "$pf" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

get_lan_ip() {
  local ip_addr=""
  if [ -n "$PYTHON_BIN" ]; then
    ip_addr="$("$PYTHON_BIN" -c "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('223.5.5.5', 80)); print(s.getsockname()[0]); s.close()" 2>/dev/null || true)"
  fi
  if [ -z "$ip_addr" ] && command -v ip >/dev/null 2>&1; then
    ip_addr="$(ip -4 addr show wlan0 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n 1)"
  fi
  if [ -z "$ip_addr" ] && command -v ifconfig >/dev/null 2>&1; then
    ip_addr="$(ifconfig wlan0 2>/dev/null | awk '/inet / {print $2}' | head -n 1)"
  fi
  printf '%s' "$ip_addr"
}

cmd_start() {
  mkdir -p "$LOG_DIR" "$RUN_DIR" "$BACKUP_DIR"

  if is_running "$WATCHDOG_PID_FILE"; then
    echo "FamilyLocator 看门狗已在运行中 (PID $(cat "$WATCHDOG_PID_FILE"))。"
    cmd_status
    return 0
  fi

  if [ -z "$PYTHON_BIN" ]; then
    echo "错误：未安装 python3，请先运行：pkg install python"
    return 1
  fi

  echo "正在启动 FamilyLocator 手机服务端与保活看门狗..."
  nohup bash "$SCRIPT_DIR/watchdog.sh" >/dev/null 2>&1 &

  # 等待健康检查就绪
  local ready=0
  for _ in 1 2 3 4 5 6 7 8; do
    sleep 1
    if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 2 "http://127.0.0.1:${WEB_PORT}/api/health" >/dev/null 2>&1; then
      ready=1
      break
    fi
  done

  if [ "$ready" -eq 1 ]; then
    echo "启动成功！"
  else
    echo "服务已拉起，但暂未收到健康检查响应，请执行日志查看确认。"
  fi
  cmd_status
}

cmd_stop() {
  if is_running "$WATCHDOG_PID_FILE"; then
    local wpid
    wpid="$(cat "$WATCHDOG_PID_FILE")"
    echo "正在停止看门狗 (PID $wpid)..."
    kill "$wpid" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      if ! kill -0 "$wpid" 2>/dev/null; then
        break
      fi
      sleep 1
    done
    kill -9 "$wpid" 2>/dev/null || true
  fi

  # 兜底清理子进程
  for pair in "$SERVER_PID_FILE:family_server" "$FRP_PID_FILE:frpc"; do
    pf="${pair%%:*}"
    if is_running "$pf"; then
      kill "$(cat "$pf")" 2>/dev/null || true
      sleep 1
      kill -9 "$(cat "$pf")" 2>/dev/null || true
    fi
    rm -f "$pf"
  done
  rm -f "$WATCHDOG_PID_FILE"

  if command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock 2>/dev/null || true
  fi
  echo "已停止 FamilyLocator 全部后台进程。"
}

cmd_status() {
  echo "=========================================="
  echo " FamilyLocator 手机服务端运行状态"
  echo "=========================================="

  if is_running "$WATCHDOG_PID_FILE"; then
    echo "看门狗守护 : 运行中 (PID $(cat "$WATCHDOG_PID_FILE"))"
  else
    echo "看门狗守护 : 未运行"
  fi

  if is_running "$SERVER_PID_FILE"; then
    echo "Python服务端: 运行中 (PID $(cat "$SERVER_PID_FILE"))"
  else
    echo "Python服务端: 未运行"
  fi

  if command -v curl >/dev/null 2>&1; then
    local health
    health="$(curl -fsS --max-time 3 "http://127.0.0.1:${WEB_PORT}/api/health" 2>/dev/null || true)"
    if [ -n "$health" ]; then
      echo "健康探测   : 正常 ($health)"
    else
      echo "健康探测   : 无响应 (端口 $WEB_PORT)"
    fi
  fi

  if [ "$ENABLE_SAKURA_FRP" = "1" ]; then
    if is_running "$FRP_PID_FILE"; then
      echo "樱花 FRP   : 运行中 (PID $(cat "$FRP_PID_FILE"))"
    elif [ -z "$SAKURA_FRP_ARGS" ]; then
      echo "樱花 FRP   : 未配置 SAKURA_FRP_ARGS (请编辑 $CONFIG_FILE)"
    elif [ ! -x "$SAKURA_FRP_BIN" ]; then
      echo "樱花 FRP   : 缺少可执行文件 $SAKURA_FRP_BIN"
    else
      echo "樱花 FRP   : 未运行（请查看日志）"
    fi
  else
    echo "樱花 FRP   : 已禁用 (ENABLE_SAKURA_FRP=0)"
  fi

  local lan_ip
  lan_ip="$(get_lan_ip)"
  if [ -n "$lan_ip" ]; then
    echo "局域网后台 : http://${lan_ip}:${WEB_PORT}"
  else
    echo "本机后台   : http://127.0.0.1:${WEB_PORT}"
  fi
  echo "数据库路径 : $DB_PATH"

  if command -v termux-battery-status >/dev/null 2>&1 && [ -n "$PYTHON_BIN" ]; then
    local binfo
    if command -v timeout >/dev/null 2>&1; then
      binfo="$(timeout -k 1 3 termux-battery-status 2>/dev/null || true)"
    else
      binfo="$(termux-battery-status 2>/dev/null || true)"
    fi
    if [ -n "$binfo" ]; then
      "$PYTHON_BIN" - "$binfo" <<'PY'
import json, sys
try:
    d = json.loads(sys.argv[1])
    print(f"手机电池   : {d.get('percentage', '--')}% | 温度 {d.get('temperature', '--')}°C | {d.get('plugged', '--')}")
except Exception:
    pass
PY
    fi
  fi
  echo "=========================================="
}

cmd_logs() {
  if [ "${1:-}" = "-f" ]; then
    echo "正在实时跟踪日志（按 Ctrl+C 退出）..."
    touch "$WATCHDOG_LOG" "$SERVER_LOG" "$FRP_LOG"
    tail -n 20 -f "$WATCHDOG_LOG" "$SERVER_LOG" "$FRP_LOG"
    return 0
  fi
  for pair in "看门狗日志:$WATCHDOG_LOG" "服务端日志:$SERVER_LOG" "樱花FRP日志:$FRP_LOG"; do
    title="${pair%%:*}"
    file="${pair#*:}"
    echo "---------- $title ($file) ----------"
    if [ -f "$file" ]; then
      tail -n 20 "$file"
    else
      echo "(暂无日志)"
    fi
  done
}

cmd_backup() {
  mkdir -p "$BACKUP_DIR"
  if [ ! -f "$DB_PATH" ]; then
    echo "未找到数据库文件：$DB_PATH"
    return 1
  fi
  if [ -z "$PYTHON_BIN" ]; then
    echo "错误：缺少 python3"
    return 1
  fi
  local ts target
  ts="$(date '+%Y%m%d_%H%M%S')"
  target="$BACKUP_DIR/family_locator_${ts}.db"
  "$PYTHON_BIN" -c "
import sqlite3
src = sqlite3.connect('$DB_PATH', timeout=15)
dst = sqlite3.connect('$target')
src.backup(dst)
dst.close()
src.close()
"
  echo "数据库热备份完成：$target"
}

case "${1:-status}" in
  start)
    cmd_start
    ;;
  stop)
    cmd_stop
    ;;
  restart)
    cmd_stop
    sleep 1
    cmd_start
    ;;
  status)
    cmd_status
    ;;
  logs)
    cmd_logs "${2:-}"
    ;;
  backup)
    cmd_backup
    ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs|logs -f|backup}"
    exit 1
    ;;
esac
