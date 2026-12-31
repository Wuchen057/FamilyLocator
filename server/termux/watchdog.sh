#!/usr/bin/env bash
# FamilyLocator Termux 看门狗守护进程
# 负责拉起并监控 family_server.py + 樱花 FRP (frpc)、每日自动备份与电池高温预警

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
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
BIND_HOST="${BIND_HOST:-0.0.0.0}"
REPORT_TOKEN="${REPORT_TOKEN:-}"
ENABLE_SAKURA_FRP="${ENABLE_SAKURA_FRP:-1}"
SAKURA_FRP_BIN="${SAKURA_FRP_BIN:-$RUNTIME_DIR/bin/frpc}"
SAKURA_FRP_ARGS="${SAKURA_FRP_ARGS:-}"
WATCHDOG_INTERVAL="${WATCHDOG_INTERVAL:-30}"
HEALTH_FAIL_THRESHOLD="${HEALTH_FAIL_THRESHOLD:-3}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-7}"
TEMP_ALERT_HIGH="${TEMP_ALERT_HIGH:-45}"
BATTERY_ALERT_LOW="${BATTERY_ALERT_LOW:-20}"

LOG_DIR="$RUNTIME_DIR/logs"
RUN_DIR="$RUNTIME_DIR/run"
BACKUP_DIR="$RUNTIME_DIR/backups"

mkdir -p "$LOG_DIR" "$RUN_DIR" "$BACKUP_DIR"

WATCHDOG_LOG="$LOG_DIR/watchdog.log"
SERVER_LOG="$LOG_DIR/server.log"
FRP_LOG="$LOG_DIR/frpc.log"

WATCHDOG_PID_FILE="$RUN_DIR/watchdog.pid"
SERVER_PID_FILE="$RUN_DIR/server.pid"
FRP_PID_FILE="$RUN_DIR/frpc.pid"

PYTHON_BIN="$(command -v python3 || command -v python || true)"

log() {
  local ts
  ts="$(date '+%Y-%m-%d %H:%M:%S')"
  printf '[%s][WATCHDOG] %s\n' "$ts" "$1" >> "$WATCHDOG_LOG"
}

rotate_if_large() {
  local file="$1"
  local max_bytes="${2:-2097152}" # 默认 2MB
  if [ -f "$file" ]; then
    local size
    size="$(wc -c < "$file" 2>/dev/null || echo 0)"
    if [ "$size" -gt "$max_bytes" ]; then
      mv -f "$file" "${file}.1" 2>/dev/null || true
    fi
  fi
}

is_pid_running() {
  local pid_file="$1"
  if [ -f "$pid_file" ]; then
    local pid
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

stop_pid_file() {
  local pid_file="$1"
  local name="$2"
  if [ -f "$pid_file" ]; then
    local pid
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      log "正在停止 $name (PID $pid)..."
      kill "$pid" 2>/dev/null || true
      for _ in 1 2 3 4 5; do
        if ! kill -0 "$pid" 2>/dev/null; then
          break
        fi
        sleep 1
      done
      if kill -0 "$pid" 2>/dev/null; then
        kill -9 "$pid" 2>/dev/null || true
      fi
    fi
    rm -f "$pid_file"
  fi
}

start_server() {
  if [ -z "$PYTHON_BIN" ]; then
    log "错误：未找到 python3，请先执行 pkg install python"
    return 1
  fi
  stop_pid_file "$SERVER_PID_FILE" "family_server"
  log "启动 family_server.py (WEB_PORT=$WEB_PORT, GPS_PORT=$GPS_PORT)..."
  DB_PATH="$DB_PATH" \
  WEB_PORT="$WEB_PORT" \
  GPS_PORT="$GPS_PORT" \
  BIND_HOST="$BIND_HOST" \
  REPORT_TOKEN="$REPORT_TOKEN" \
  LOG_FILE="$SERVER_LOG" \
  FRP_LOG_FILE="$FRP_LOG" \
    "$PYTHON_BIN" "$SERVER_DIR/family_server.py" >> "$SERVER_LOG" 2>&1 &
  echo $! > "$SERVER_PID_FILE"
  log "family_server.py 已启动 (PID $!)"
}

start_frp() {
  if [ "$ENABLE_SAKURA_FRP" != "1" ]; then
    return 0
  fi
  if [ -z "$SAKURA_FRP_ARGS" ]; then
    return 0
  fi
  if [ ! -x "$SAKURA_FRP_BIN" ]; then
    log "提示：已启用樱花 FRP，但未找到可执行文件 $SAKURA_FRP_BIN"
    return 1
  fi
  stop_pid_file "$FRP_PID_FILE" "frpc"
  rotate_if_large "$FRP_LOG" 2097152
  log "启动樱花 FRP ($SAKURA_FRP_BIN)..."
  # shellcheck disable=SC2086
  "$SAKURA_FRP_BIN" $SAKURA_FRP_ARGS >> "$FRP_LOG" 2>&1 &
  echo $! > "$FRP_PID_FILE"
  log "樱花 FRP 已启动 (PID $!)"
}

check_internet() {
  if [ -n "$PYTHON_BIN" ]; then
    "$PYTHON_BIN" -c "import socket; s=socket.create_connection(('223.5.5.5', 53), timeout=3); s.close()" >/dev/null 2>&1
    return $?
  fi
  if command -v ping >/dev/null 2>&1; then
    ping -c 1 -W 2 223.5.5.5 >/dev/null 2>&1
    return $?
  fi
  return 0
}

is_frp_log_stuck() {
  if [ ! -f "$FRP_LOG" ]; then
    return 1
  fi
  # 检查最近 12 行日志：若全为连接/登录错误且无成功提示，判定为僵死
  local recent
  recent="$(tail -n 12 "$FRP_LOG" 2>/dev/null || true)"
  if [ -z "$recent" ]; then
    return 1
  fi
  if printf '%s\n' "$recent" | grep -qiE 'start proxy success|隧道启动成功|login to server success'; then
    return 1
  fi
  local err_cnt
  err_cnt="$(printf '%s\n' "$recent" | grep -ciE 'error|failed|timeout|eof|refused|broken pipe|disconnected|连接失败|错误' || echo 0)"
  [ "$err_cnt" -ge 5 ]
}

check_health() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 5 "http://127.0.0.1:${WEB_PORT}/api/health" >/dev/null 2>&1
    return $?
  fi
  if [ -n "$PYTHON_BIN" ]; then
    "$PYTHON_BIN" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${WEB_PORT}/api/health', timeout=5).read()" >/dev/null 2>&1
    return $?
  fi
  return 0
}

run_daily_backup() {
  local today backup_file
  today="$(date '+%Y%m%d')"
  backup_file="$BACKUP_DIR/family_locator_${today}.db"
  if [ -f "$backup_file" ] || [ ! -f "$DB_PATH" ] || [ -z "$PYTHON_BIN" ]; then
    return 0
  fi
  if "$PYTHON_BIN" -c "
import sqlite3
src = sqlite3.connect('$DB_PATH', timeout=15)
dst = sqlite3.connect('$backup_file')
src.backup(dst)
dst.close()
src.close()
" 2>/dev/null; then
    log "每日数据库自动备份成功：$backup_file"
    find "$BACKUP_DIR" -name 'family_locator_*.db' -type f -mtime +"$BACKUP_KEEP_DAYS" -delete 2>/dev/null || true
  else
    log "每日数据库自动备份失败"
    rm -f "$backup_file" 2>/dev/null || true
  fi
}

check_battery_alert() {
  if ! command -v termux-battery-status >/dev/null 2>&1 || [ -z "$PYTHON_BIN" ]; then
    return 0
  fi
  local info
  if command -v timeout >/dev/null 2>&1; then
    info="$(timeout -k 1 3 termux-battery-status 2>/dev/null || true)"
  else
    info="$(termux-battery-status 2>/dev/null || true)"
  fi
  if [ -z "$info" ]; then
    return 0
  fi
  local msg
  msg="$("$PYTHON_BIN" - "$info" "$TEMP_ALERT_HIGH" "$BATTERY_ALERT_LOW" <<'PY'
import json, sys
try:
    d = json.loads(sys.argv[1])
    high_t = float(sys.argv[2])
    low_b = float(sys.argv[3])
    temp = d.get("temperature")
    pct = d.get("percentage")
    plugged = d.get("plugged", "")
    alerts = []
    if isinstance(temp, (int, float)) and temp >= high_t:
        alerts.append(f"电池温度过高({temp:.1f}°C)，建议检查散热或暂停充电")
    if isinstance(pct, (int, float)) and pct <= low_b and plugged == "UNPLUGGED":
        alerts.append(f"服务器手机电量低({pct}%)且未充电")
    print("；".join(alerts))
except Exception:
    pass
PY
)"
  if [ -n "$msg" ]; then
    log "主机健康预警：$msg"
    if command -v termux-notification >/dev/null 2>&1; then
      termux-notification \
        --id "family-locator-health" \
        --title "家庭定位服务器预警" \
        --content "$msg" \
        --priority high 2>/dev/null || true
    fi
  fi
}

cleanup() {
  log "收到停止信号，正在关闭全部托管进程..."
  stop_pid_file "$FRP_PID_FILE" "frpc"
  stop_pid_file "$SERVER_PID_FILE" "family_server"
  rm -f "$WATCHDOG_PID_FILE"
  if command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock 2>/dev/null || true
  fi
  log "看门狗已安全退出。"
  exit 0
}

trap cleanup TERM INT HUP

echo $$ > "$WATCHDOG_PID_FILE"
log "================ 看门狗启动 (PID $$) ================"

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock 2>/dev/null || true
  log "已申请 termux-wake-lock 防休眠锁"
fi

start_server
sleep 2
start_frp

health_fails=0
loop_count=0
frp_warned=0
net_was_down=0
last_frp_restart_ts=0

while true; do
  rotate_if_large "$WATCHDOG_LOG" 1048576

  # 0. 每 2 轮（约 60 秒）执行一次轻量 Wi-Fi 心跳保活，检测断网恢复并补申唤醒锁
  if [ $((loop_count % 2)) -eq 0 ]; then
    if check_internet; then
      if [ "$net_was_down" -eq 1 ]; then
        net_was_down=0
        log "检测到网络从断开状态恢复，主动重启樱花 FRP 以秒级重连..."
        if [ "$ENABLE_SAKURA_FRP" = "1" ] && [ -n "$SAKURA_FRP_ARGS" ]; then
          start_frp || true
          last_frp_restart_ts="$(date +%s)"
        fi
      fi
    else
      if [ "$net_was_down" -eq 0 ]; then
        log "警告：检测到外网连接中断（Wi-Fi 断开或路由器重拨），等待网络恢复..."
      fi
      net_was_down=1
    fi
  fi

  # 1. 监控 family_server.py
  if ! is_pid_running "$SERVER_PID_FILE"; then
    log "检测到 family_server.py 意外退出，正在自动拉起..."
    health_fails=0
    start_server
  else
    if check_health; then
      health_fails=0
    else
      health_fails=$((health_fails + 1))
      log "健康检查失败 ($health_fails/$HEALTH_FAIL_THRESHOLD)"
      if [ "$health_fails" -ge "$HEALTH_FAIL_THRESHOLD" ]; then
        log "连续健康检查失败，自动重启 family_server.py..."
        health_fails=0
        start_server
      fi
    fi
  fi

  # 2. 监控樱花 FRP (frpc)（含节点报错僵死自愈，冷却 180 秒防止频繁重启）
  if [ "$ENABLE_SAKURA_FRP" = "1" ]; then
    if [ -z "$SAKURA_FRP_ARGS" ]; then
      if [ "$frp_warned" -eq 0 ]; then
        log "提示：SAKURA_FRP_ARGS 尚未填写，暂不拉起 frpc（编辑 $CONFIG_FILE 后重启即可）"
        frp_warned=1
      fi
    elif ! is_pid_running "$FRP_PID_FILE"; then
      log "检测到樱花 FRP 未运行，正在自动拉起..."
      start_frp || true
      last_frp_restart_ts="$(date +%s)"
    elif [ "$net_was_down" -eq 0 ] && is_frp_log_stuck; then
      now_ts="$(date +%s)"
      if [ $((now_ts - last_frp_restart_ts)) -ge 180 ]; then
        log "检测到樱花 FRP 日志连续连接异常，自动重启 frpc 尝试自愈..."
        start_frp || true
        last_frp_restart_ts="$now_ts"
      fi
    fi
  fi

  # 3. 定期巡检电池/温度、重申防休眠唤醒锁与每日备份（每 20 轮约 10 分钟检查一次）
  loop_count=$((loop_count + 1))
  if [ $((loop_count % 20)) -eq 1 ]; then
    if command -v termux-wake-lock >/dev/null 2>&1; then
      termux-wake-lock 2>/dev/null || true
    fi
    check_battery_alert
    run_daily_backup
  fi

  sleep "$WATCHDOG_INTERVAL"
done
