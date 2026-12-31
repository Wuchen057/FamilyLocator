#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FamilyLocator 轻量级定位服务端（专为闲置安卓手机 Termux + 樱花 FRP 优化）
- 零第三方依赖（仅使用 Python 标准库），内存占用约 15~25MB
- 100% 兼容鸿蒙版与安卓版 FamilyLocator App（以及原版 Traccar Client）
- 单端口合一模式：8082 端口同时支持 GPS 上报 + Traccar 兼容 API + 中文管理后台
  （仅需 1 条樱花 FRP 隧道即可完成全部功能！）
- 向下兼容：默认保留 5055 端口接收 GPS 上报（可通过 GPS_PORT=0 关闭）
- 安全加固：PBKDF2-SHA256 加盐密码哈希（自动迁移旧明文密码）、可选上报 Token、
  CSRF 防护、登录失败频控、自动建设备开关
- 主机监控：支持通过 Termux:API 展示旧手机电量、充电状态、电池温度与磁盘占用
"""

import base64
import collections
import datetime
import gzip
import hashlib
import hmac
import html
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import secrets
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_VERSION = "2.3.0-termux"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "family_locator.db"))
WEB_PORT = int(os.environ.get("WEB_PORT", "8082"))
GPS_PORT = int(os.environ.get("GPS_PORT", "5055"))
BIND_HOST = os.environ.get("BIND_HOST", "0.0.0.0")
LOG_FILE = os.environ.get("LOG_FILE", "")
FRP_LOG_FILE = os.environ.get("FRP_LOG_FILE", "")
MAX_BODY_BYTES = 64 * 1024  # 64KB 防恶意大包撑爆内存
MAX_APK_UPLOAD_BYTES = 40 * 1024 * 1024  # 40MB APK 上传上限

DEFAULT_ONLINE_TIMEOUT_SEC = int(os.environ.get("ONLINE_TIMEOUT_SEC", "600"))
DEFAULT_MAX_POSITIONS_PER_DEV = int(os.environ.get("MAX_POSITIONS_PER_DEVICE", "2000"))
ENV_REPORT_TOKEN = os.environ.get("REPORT_TOKEN", "").strip()

PRUNE_EVERY_N_INSERTS = 20  # 降低旧手机闪存写入频率
PBKDF2_ITERATIONS = 100_000
START_TIME = time.time()

db_lock = threading.Lock()
log_lock = threading.Lock()
recent_events = collections.deque(maxlen=60)
insert_counters = collections.defaultdict(int)

# 简易登录失败频控：{ip: deque[timestamps]}
auth_fail_lock = threading.Lock()
auth_failures = collections.defaultdict(collections.deque)
AUTH_FAIL_WINDOW_SEC = 300
AUTH_FAIL_MAX_ATTEMPTS = 12

# 主机状态缓存（异步采集电池状态，绝不阻塞 HTTP 页面响应）
host_status_lock = threading.Lock()
battery_state_lock = threading.Lock()
battery_state = {"available": False, "reason": "pending"}
battery_refreshing = False
battery_last_attempt = 0.0

# 实时点名（主动定位）指令调度器：基于 Condition 实现毫秒级长轮询唤醒
cmd_lock = threading.Lock()
device_conds = {}  # unique_id -> threading.Condition(cmd_lock)
device_poll_last_seen = {}  # unique_id -> epoch_sec
pending_locate_cmds = {}  # unique_id -> cmd dict
locate_batches = {}  # batch_id -> batch dict
server_stopping = False

LOCATE_CMD_TTL_SEC = 30.0
LOCATE_COOLDOWN_SEC = 12.0
COMMAND_LISTENER_ONLINE_SEC = 45.0
MAX_LONG_POLL_SEC = 25

# ==================== 日志初始化 ====================
logger = logging.getLogger("family_locator")
logger.setLevel(logging.INFO)


def setup_logging() -> None:
    logger.handlers.clear()
    formatter = logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    stream_h = logging.StreamHandler(sys.stdout)
    stream_h.setFormatter(formatter)
    logger.addHandler(stream_h)

    if LOG_FILE:
        os.makedirs(os.path.dirname(os.path.abspath(LOG_FILE)), exist_ok=True)
        file_h = RotatingFileHandler(
            LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_h.setFormatter(formatter)
        logger.addHandler(file_h)


def add_event(kind: str, message: str) -> None:
    ts = datetime.datetime.now().strftime("%m-%d %H:%M:%S")
    with log_lock:
        recent_events.appendleft({"time": ts, "kind": kind, "message": message})


# ==================== 时间与密码工具 ====================
def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_ts(iso_str: str) -> float:
    if not iso_str:
        return 0.0
    normalized = iso_str.strip()
    if "." in normalized:
        head, tail = normalized.split(".", 1)
        if tail.endswith("Z"):
            normalized = head + "Z"
        elif "+" in tail:
            normalized = head + "+" + tail.split("+", 1)[1]
        elif "-" in tail:
            normalized = head + "-" + tail.split("-", 1)[1]
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            dt = datetime.datetime.strptime(normalized, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except Exception:
            continue
    return 0.0


def format_local_time(iso_str: str) -> str:
    ts = parse_iso_ts(iso_str)
    if ts <= 0:
        return "暂无上报"
    local_dt = datetime.datetime.fromtimestamp(ts)
    diff = max(0, int(time.time() - ts))
    if diff < 60:
        rel = "刚刚"
    elif diff < 3600:
        rel = f"{diff // 60}分钟前"
    elif diff < 86400:
        rel = f"{diff // 3600}小时前"
    else:
        rel = f"{diff // 86400}天前"
    return f"{local_dt.strftime('%m-%d %H:%M:%S')} ({rel})"


def format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}天 {hours}小时 {mins}分"
    if hours > 0:
        return f"{hours}小时 {mins}分"
    if mins > 0:
        return f"{mins}分 {secs}秒"
    return f"{secs}秒"


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("ascii"), PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def is_hashed_password(stored: str) -> bool:
    return bool(stored) and stored.startswith("pbkdf2_sha256$")


def verify_password(plain: str, stored: str) -> bool:
    if not stored:
        return False
    if is_hashed_password(stored):
        try:
            _, iter_s, salt, digest_hex = stored.split("$", 3)
            dk = hashlib.pbkdf2_hmac(
                "sha256", plain.encode("utf-8"), salt.encode("ascii"), int(iter_s)
            )
            return hmac.compare_digest(dk.hex(), digest_hex)
        except Exception:
            return False
    # 兼容旧版本明文密码（首次初始化或登录时会自动升级为哈希）
    return hmac.compare_digest(plain, stored)


# ==================== 数据库管理 ====================
def get_conn() -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(DB_PATH))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


def _get_setting_unlocked(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _set_setting_unlocked(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, str(value)),
    )


def get_runtime_settings() -> dict:
    with db_lock:
        conn = get_conn()
        try:
            report_token = _get_setting_unlocked(conn, "report_token", "")
            if ENV_REPORT_TOKEN and not report_token:
                report_token = ENV_REPORT_TOKEN
            online_timeout = int(
                _get_setting_unlocked(conn, "online_timeout_sec", str(DEFAULT_ONLINE_TIMEOUT_SEC))
                or DEFAULT_ONLINE_TIMEOUT_SEC
            )
            max_pos = int(
                _get_setting_unlocked(
                    conn, "max_positions_per_device", str(DEFAULT_MAX_POSITIONS_PER_DEV)
                )
                or DEFAULT_MAX_POSITIONS_PER_DEV
            )
            auto_reg = _get_setting_unlocked(conn, "auto_register_devices", "1") == "1"
            csrf_secret = _get_setting_unlocked(conn, "csrf_secret", "")
            return {
                "report_token": report_token.strip(),
                "online_timeout_sec": max(60, min(86400, online_timeout)),
                "max_positions_per_device": max(100, min(50000, max_pos)),
                "auto_register_devices": auto_reg,
                "csrf_secret": csrf_secret,
            }
        finally:
            conn.close()


def init_db() -> None:
    with db_lock:
        conn = get_conn()
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unique_id TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    last_update TEXT DEFAULT ''
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id INTEGER NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    speed REAL DEFAULT 0,
                    battery REAL DEFAULT -1,
                    fix_time TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_positions_dev_id
                ON positions(device_id, id DESC);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_positions_dev_time
                ON positions(device_id, fix_time);
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    password TEXT NOT NULL,
                    name TEXT NOT NULL,
                    is_admin INTEGER DEFAULT 0,
                    allowed_unique_ids TEXT DEFAULT '[]'
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

            # 初始化默认系统配置
            if not _get_setting_unlocked(conn, "csrf_secret"):
                _set_setting_unlocked(conn, "csrf_secret", secrets.token_hex(24))
            if not _get_setting_unlocked(conn, "online_timeout_sec"):
                _set_setting_unlocked(conn, "online_timeout_sec", str(DEFAULT_ONLINE_TIMEOUT_SEC))
            if not _get_setting_unlocked(conn, "max_positions_per_device"):
                _set_setting_unlocked(
                    conn, "max_positions_per_device", str(DEFAULT_MAX_POSITIONS_PER_DEV)
                )
            if not _get_setting_unlocked(conn, "auto_register_devices"):
                _set_setting_unlocked(conn, "auto_register_devices", "1")
            if ENV_REPORT_TOKEN and not _get_setting_unlocked(conn, "report_token"):
                _set_setting_unlocked(conn, "report_token", ENV_REPORT_TOKEN)

            # 首次运行自动初始化默认 3 台设备与管理员账号
            if conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == 0:
                conn.executemany(
                    "INSERT INTO devices (unique_id, name) VALUES (?, ?)",
                    [
                        ("huawei01", "华为(我)"),
                        ("redmi01", "红米(对象)"),
                        ("vivo01", "vivo(妈妈)"),
                    ],
                )
            if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                conn.execute(
                    """
                    INSERT INTO users (email, password, name, is_admin, allowed_unique_ids)
                    VALUES (?, ?, ?, 1, '[]')
                    """,
                    ("admin@home.com", hash_password("123456"), "管理员(我)"),
                )
            else:
                # 自动将历史明文密码无损升级为加盐哈希
                rows = conn.execute("SELECT id, password FROM users").fetchall()
                upgraded = 0
                for row in rows:
                    if not is_hashed_password(row["password"]):
                        conn.execute(
                            "UPDATE users SET password = ? WHERE id = ?",
                            (hash_password(row["password"]), row["id"]),
                        )
                        upgraded += 1
                if upgraded > 0:
                    logger.info("已自动将 %d 个历史账号密码升级为 PBKDF2-SHA256 哈希存储", upgraded)

            conn.commit()
        finally:
            conn.close()


def has_default_weak_admin_password() -> bool:
    with db_lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT password FROM users WHERE lower(email) = 'admin@home.com' AND is_admin = 1"
            ).fetchone()
            return bool(row and verify_password("123456", row["password"]))
        finally:
            conn.close()


def record_position(
    unique_id: str, lat: float, lon: float, batt: float, speed_knots: float
) -> tuple:
    """记录定位，返回 (ok, status_code, message)"""
    cfg = get_runtime_settings()
    now_iso = utc_now_iso()
    with db_lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT id, name FROM devices WHERE unique_id = ?", (unique_id,)
            ).fetchone()
            if row is None:
                if not cfg["auto_register_devices"]:
                    return False, 403, "Unknown device (auto-register disabled)"
                cur = conn.execute(
                    "INSERT INTO devices (unique_id, name, last_update) VALUES (?, ?, ?)",
                    (unique_id, unique_id, now_iso),
                )
                device_id = cur.lastrowid
                device_name = unique_id
            else:
                device_id = row["id"]
                device_name = row["name"]
                conn.execute(
                    "UPDATE devices SET last_update = ? WHERE id = ?",
                    (now_iso, device_id),
                )

            conn.execute(
                """
                INSERT INTO positions (device_id, latitude, longitude, speed, battery, fix_time)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (device_id, lat, lon, speed_knots, batt, now_iso),
            )

            # 定期清理超出配额的历史记录，降低旧手机闪存擦写
            insert_counters[device_id] += 1
            if insert_counters[device_id] >= PRUNE_EVERY_N_INSERTS:
                insert_counters[device_id] = 0
                limit_n = cfg["max_positions_per_device"]
                conn.execute(
                    """
                    DELETE FROM positions
                    WHERE device_id = ?
                      AND id NOT IN (
                          SELECT id FROM positions WHERE device_id = ? ORDER BY id DESC LIMIT ?
                      )
                    """,
                    (device_id, device_id, limit_n),
                )
                conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            conn.commit()
        finally:
            conn.close()

    mark_locate_command_completed(unique_id)
    batt_str = f"{int(batt)}%" if batt >= 0 else "--"
    add_event("GPS", f"{device_name}({unique_id}) 上报成功 · 电量 {batt_str} · ({lat:.5f}, {lon:.5f})")
    return True, 200, "OK"


# ==================== 主动实时定位（点名）指令调度 ====================
def _get_device_cond_unlocked(unique_id: str) -> threading.Condition:
    cond = device_conds.get(unique_id)
    if cond is None:
        cond = threading.Condition(cmd_lock)
        device_conds[unique_id] = cond
    return cond


def _prune_old_batches_unlocked(now: float) -> None:
    expired_ids = [
        bid for bid, b in locate_batches.items() if now - b["created_at"] > 300.0
    ]
    for bid in expired_ids:
        locate_batches.pop(bid, None)


def is_command_listener_online(unique_id: str, now: float = None) -> bool:
    ts = now if now is not None else time.time()
    with cmd_lock:
        last_seen = device_poll_last_seen.get(unique_id, 0.0)
    return last_seen > 0.0 and (ts - last_seen) <= COMMAND_LISTENER_ONLINE_SEC


def create_locate_batch(user: dict, target_devices: list) -> dict:
    """为一组已授权目标设备创建或复用实时定位指令，并立即唤醒长轮询通道"""
    now = time.time()
    batch_id = f"req_{secrets.token_hex(6)}"
    entries = []

    with cmd_lock:
        _prune_old_batches_unlocked(now)
        for d in target_devices:
            uid = d["unique_id"]
            listener_online = (
                device_poll_last_seen.get(uid, 0.0) > 0.0
                and (now - device_poll_last_seen.get(uid, 0.0)) <= COMMAND_LISTENER_ONLINE_SEC
            )
            existing = pending_locate_cmds.get(uid)
            reused = False

            if existing and now < existing["expires_at"] and existing["status"] in ("pending", "delivered"):
                cmd = existing
                reused = True
            elif (
                existing
                and existing["status"] == "completed"
                and (now - existing["completed_at"]) < LOCATE_COOLDOWN_SEC
            ):
                cmd = existing
                reused = True
            else:
                cmd = {
                    "request_id": f"cmd_{secrets.token_hex(6)}",
                    "unique_id": uid,
                    "device_id": d["id"],
                    "device_name": d["name"],
                    "requested_by": user["name"],
                    "created_at": now,
                    "expires_at": now + LOCATE_CMD_TTL_SEC,
                    "delivered_at": 0.0,
                    "completed_at": 0.0,
                    "status": "pending",
                }
                pending_locate_cmds[uid] = cmd
                cond = _get_device_cond_unlocked(uid)
                cond.notify_all()

            entries.append(
                {
                    "deviceId": d["id"],
                    "uniqueId": uid,
                    "name": d["name"],
                    "requestId": cmd["request_id"],
                    "cmdRef": cmd,
                    "reused": reused,
                    "listenerOnline": listener_online,
                }
            )

        locate_batches[batch_id] = {
            "batch_id": batch_id,
            "user_id": user["id"],
            "created_at": now,
            "expires_at": now + LOCATE_CMD_TTL_SEC,
            "entries": entries,
        }

    names = "、".join(e["name"] for e in entries)
    add_event("CMD", f"{user['name']} 发起实时定位 → {names}")
    return get_locate_batch_status(batch_id, user)


def get_locate_batch_status(batch_id: str, user: dict):
    now = time.time()
    with cmd_lock:
        batch = locate_batches.get(batch_id)
        if not batch:
            return None
        if not user["is_admin"] and batch["user_id"] != user["id"]:
            return "forbidden"

        targets = []
        completed_count = 0
        active_count = 0
        for e in batch["entries"]:
            cmd = e["cmdRef"]
            st = cmd["status"]
            if st in ("pending", "delivered") and now >= cmd["expires_at"]:
                st = "expired"
                cmd["status"] = "expired"
            if st == "completed":
                completed_count += 1
            elif st in ("pending", "delivered"):
                active_count += 1

            uid = e["uniqueId"]
            listener_online = (
                device_poll_last_seen.get(uid, 0.0) > 0.0
                and (now - device_poll_last_seen.get(uid, 0.0)) <= COMMAND_LISTENER_ONLINE_SEC
            )
            targets.append(
                {
                    "deviceId": e["deviceId"],
                    "uniqueId": uid,
                    "name": e["name"],
                    "requestId": e["requestId"],
                    "status": st,
                    "reused": e["reused"],
                    "listenerOnline": listener_online,
                }
            )

        total = len(targets)
        done = (total == 0) or (active_count == 0) or (now >= batch["expires_at"])
        return {
            "ok": True,
            "batchId": batch_id,
            "done": done,
            "completedCount": completed_count,
            "totalCount": total,
            "targets": targets,
        }


def poll_device_locate_command(unique_id: str, wait_sec: int) -> dict:
    """被守护设备调用的长轮询接口：无指令时挂起最多 wait_sec 秒，有指令瞬间唤醒返回"""
    wait_sec = max(0, min(MAX_LONG_POLL_SEC, wait_sec))
    deadline = time.time() + wait_sec

    with cmd_lock:
        cond = _get_device_cond_unlocked(unique_id)
        while True:
            now = time.time()
            device_poll_last_seen[unique_id] = now

            cmd = pending_locate_cmds.get(unique_id)
            if cmd and cmd["status"] == "pending":
                if now < cmd["expires_at"]:
                    cmd["status"] = "delivered"
                    cmd["delivered_at"] = now
                    return {
                        "hasCommand": True,
                        "action": "locate",
                        "requestId": cmd["request_id"],
                        "requestedBy": cmd["requested_by"],
                    }
                else:
                    cmd["status"] = "expired"

            if server_stopping:
                return {"hasCommand": False}
            remaining = deadline - now
            if remaining <= 0:
                return {"hasCommand": False}
            cond.wait(timeout=remaining)


def mark_locate_command_completed(unique_id: str) -> None:
    """当设备上报新坐标后，自动将该设备的活跃点名指令标记为已完成"""
    now = time.time()
    with cmd_lock:
        cmd = pending_locate_cmds.get(unique_id)
        if cmd and cmd["status"] in ("pending", "delivered") and now <= cmd["expires_at"] + 10.0:
            cmd["status"] = "completed"
            cmd["completed_at"] = now


def wake_all_command_pollers() -> None:
    global server_stopping
    with cmd_lock:
        server_stopping = True
        for cond in device_conds.values():
            cond.notify_all()


def is_ip_rate_limited(ip: str) -> bool:
    now = time.time()
    with auth_fail_lock:
        q = auth_failures[ip]
        while q and now - q[0] > AUTH_FAIL_WINDOW_SEC:
            q.popleft()
        return len(q) >= AUTH_FAIL_MAX_ATTEMPTS


def record_auth_failure(ip: str) -> None:
    now = time.time()
    with auth_fail_lock:
        q = auth_failures[ip]
        while q and now - q[0] > AUTH_FAIL_WINDOW_SEC:
            q.popleft()
        q.append(now)


def clear_auth_failures(ip: str) -> None:
    with auth_fail_lock:
        auth_failures.pop(ip, None)


def authenticate_basic(auth_header: str):
    if not auth_header or not auth_header.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
        if ":" not in decoded:
            return None
        email, password = decoded.split(":", 1)
    except Exception:
        return None

    with db_lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE lower(email) = lower(?)",
                (email.strip(),),
            ).fetchone()
            if not row:
                return None
            if not verify_password(password, row["password"]):
                return None
            return dict(row)
        finally:
            conn.close()


def get_authorized_devices(user: dict):
    with db_lock:
        conn = get_conn()
        try:
            all_devs = [dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY id ASC")]
        finally:
            conn.close()

    if user["is_admin"]:
        return all_devs
    try:
        allowed = set(json.loads(user["allowed_unique_ids"] or "[]"))
    except Exception:
        allowed = set()
    return [d for d in all_devs if d["unique_id"] in allowed]


def format_position_payload(row) -> dict:
    attrs = {}
    if row["battery"] is not None and row["battery"] >= 0:
        attrs["batteryLevel"] = round(float(row["battery"]), 1)
    return {
        "id": row["id"],
        "deviceId": row["device_id"],
        "latitude": row["latitude"],
        "longitude": row["longitude"],
        "speed": row["speed"] or 0.0,
        "fixTime": row["fix_time"],
        "deviceTime": row["fix_time"],
        "attributes": attrs,
    }


def get_latest_positions_for_ids(device_ids: list):
    if not device_ids:
        return []
    result = []
    with db_lock:
        conn = get_conn()
        try:
            for dev_id in device_ids:
                row = conn.execute(
                    "SELECT * FROM positions WHERE device_id = ? ORDER BY id DESC LIMIT 1",
                    (dev_id,),
                ).fetchone()
                if row:
                    result.append(format_position_payload(row))
        finally:
            conn.close()
    return result


def get_route_positions(device_id: int, from_iso: str, to_iso: str, limit: int = 500):
    limit = max(1, min(2000, limit))
    with db_lock:
        conn = get_conn()
        try:
            clauses = ["device_id = ?"]
            args = [device_id]
            if from_iso:
                clauses.append("fix_time >= ?")
                args.append(from_iso)
            if to_iso:
                clauses.append("fix_time <= ?")
                args.append(to_iso)
            sql = (
                "SELECT * FROM positions WHERE "
                + " AND ".join(clauses)
                + " ORDER BY id DESC LIMIT ?"
            )
            args.append(limit)
            rows = conn.execute(sql, args).fetchall()
            rows.reverse()  # 按时间正序返回轨迹
            return [format_position_payload(r) for r in rows]
        finally:
            conn.close()


def get_updates_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "updates")


def get_local_apk_path() -> str:
    return os.path.join(get_updates_dir(), "family-locator-android.apk")


def get_app_release_info() -> dict:
    apk_path = get_local_apk_path()
    has_local = os.path.isfile(apk_path) and os.path.getsize(apk_path) > 0
    file_size = os.path.getsize(apk_path) if has_local else 0
    with db_lock:
        conn = get_conn()
        try:
            vcode_s = _get_setting_unlocked(conn, "android_version_code", "0")
            vname = _get_setting_unlocked(conn, "android_version_name", "")
            changelog = _get_setting_unlocked(conn, "android_changelog", "")
            dl_url = _get_setting_unlocked(conn, "android_download_url", "").strip()
            sha256_s = _get_setting_unlocked(conn, "android_apk_sha256", "")
            updated_at = _get_setting_unlocked(conn, "android_updated_at", "")
            hm_vname = _get_setting_unlocked(conn, "harmony_version_name", "")
            hm_log = _get_setting_unlocked(conn, "harmony_changelog", "")
        finally:
            conn.close()
    vcode = int(vcode_s) if vcode_s.isdigit() else 0
    return {
        "ok": True,
        "android": {
            "versionCode": vcode,
            "versionName": vname,
            "changelog": changelog,
            "downloadPath": "/api/app/download/android.apk" if has_local else "",
            "downloadUrl": dl_url,
            "hasLocalApk": has_local,
            "fileSize": file_size,
            "sha256": sha256_s if has_local else "",
            "updatedAt": updated_at,
        },
        "harmony": {
            "versionName": hm_vname,
            "changelog": hm_log,
        },
    }


def parse_multipart_form_data(content_type: str, raw_body: bytes) -> tuple:
    """零依赖解析 multipart/form-data（兼容 Python 3.8~3.14+，不依赖已移除的 cgi 模块）"""
    boundary = ""
    for part in content_type.split(";"):
        part = part.strip()
        if part.lower().startswith("boundary="):
            boundary = part.split("=", 1)[1].strip().strip('"')
            break
    if not boundary:
        return {}, {}

    delim = ("--" + boundary).encode("latin-1")
    fields = {}
    files = {}
    chunks = raw_body.split(delim)
    for chunk in chunks[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        elif chunk.endswith(b"\n"):
            chunk = chunk[:-1]

        sep_idx = chunk.find(b"\r\n\r\n")
        sep_len = 4
        if sep_idx < 0:
            sep_idx = chunk.find(b"\n\n")
            sep_len = 2
        if sep_idx < 0:
            continue

        header_bytes = chunk[:sep_idx]
        payload = chunk[sep_idx + sep_len :]
        disp_line = ""
        for hline in header_bytes.decode("utf-8", errors="ignore").splitlines():
            if hline.lower().startswith("content-disposition:"):
                disp_line = hline
                break
        if not disp_line:
            continue

        name = ""
        filename = None
        for token in disp_line.split(";"):
            token = token.strip()
            if token.startswith("name="):
                name = token.split("=", 1)[1].strip().strip('"')
            elif token.startswith("filename="):
                filename = token.split("=", 1)[1].strip().strip('"')
        if not name:
            continue

        if filename is not None:
            files[name] = (filename, payload)
        else:
            fields[name] = payload.decode("utf-8", errors="ignore")
    return fields, files


def create_db_backup_bytes() -> bytes:
    """使用 SQLite 在线备份 API 生成一致的快照文件"""
    fd, tmp_path = tempfile.mkstemp(prefix="family_backup_", suffix=".db")
    os.close(fd)
    try:
        with db_lock:
            src = get_conn()
            dst = sqlite3.connect(tmp_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# ==================== 主机（旧手机）健康信息采集 ====================
def _read_rss_mb() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 1)
    except Exception:
        pass
    return -1.0


def _run_cmd_safe(cmd: list, timeout_sec: float = 3.0) -> tuple:
    """带进程组超时强杀的安全子进程调用，防止 shell 子进程残留导致管道永久阻塞"""
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=(os.name != "nt"),
        )
    except FileNotFoundError:
        return None, "not_found"
    except Exception:
        return None, "error"

    try:
        out, _ = proc.communicate(timeout=timeout_sec)
        if proc.returncode == 0:
            return out, "ok"
        return None, "error"
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1)
        except Exception:
            pass
        return None, "timeout"
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return None, "error"


def _check_frpc_running() -> tuple:
    """检测本机是否有樱花 FRP frpc 进程运行（优先纯 Python 扫描 /proc，零阻塞）"""
    if os.path.isdir("/proc"):
        try:
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                try:
                    with open(f"/proc/{entry}/cmdline", "rb") as f:
                        raw = f.read()
                    if not raw:
                        continue
                    cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
                    if "frpc" in cmdline and "family_server" not in cmdline:
                        # 避免在后台页面泄露 -f 后面的樱花访问密钥
                        parts = cmdline.split()
                        safe_cmd = parts[0] if parts else "frpc"
                        return True, f"PID {entry} ({os.path.basename(safe_cmd)})"
                except Exception:
                    continue
            return False, ""
        except Exception:
            pass

    out, status = _run_cmd_safe(["pgrep", "-af", "frpc"], timeout_sec=2.0)
    if status == "ok" and out and out.strip():
        lines = [ln for ln in out.strip().splitlines() if "pgrep" not in ln]
        if lines:
            pid = lines[0].split()[0]
            return True, f"PID {pid} (frpc)"
    return False, ""


def _poll_termux_battery_once() -> dict:
    out, status = _run_cmd_safe(["termux-battery-status"], timeout_sec=3.0)
    if status == "ok" and out and out.strip():
        try:
            data = json.loads(out)
            return {
                "available": True,
                "reason": "ok",
                "percentage": data.get("percentage", -1),
                "status": data.get("status", "UNKNOWN"),
                "plugged": data.get("plugged", "UNKNOWN"),
                "temperature": data.get("temperature", None),
                "health": data.get("health", "UNKNOWN"),
            }
        except Exception:
            return {"available": False, "reason": "error"}
    if status == "not_found":
        return {"available": False, "reason": "not_installed"}
    if status == "timeout":
        return {"available": False, "reason": "timeout"}
    return {"available": False, "reason": "error"}


def trigger_battery_refresh_async(min_interval_sec: float = 25.0) -> None:
    """在后台线程异步刷新电池信息，确保 HTTP 页面永远毫秒级返回"""
    global battery_refreshing, battery_last_attempt
    now = time.time()
    with battery_state_lock:
        if battery_refreshing or (now - battery_last_attempt < min_interval_sec):
            return
        battery_refreshing = True
        battery_last_attempt = now

    def _worker():
        global battery_refreshing, battery_state
        try:
            res = _poll_termux_battery_once()
            with battery_state_lock:
                battery_state = res
        finally:
            with battery_state_lock:
                battery_refreshing = False

    threading.Thread(target=_worker, daemon=True).start()


def _read_tail_lines(path: str, max_lines: int = 12) -> list:
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return list(collections.deque(f, maxlen=max_lines))
    except Exception:
        return []


def get_host_status(force: bool = False) -> dict:
    now = time.time()
    trigger_battery_refresh_async(min_interval_sec=5.0 if force else 25.0)
    with battery_state_lock:
        batt_copy = dict(battery_state)

    db_size_kb = round(os.path.getsize(DB_PATH) / 1024.0, 1) if os.path.exists(DB_PATH) else 0.0
    frp_running, frp_cmd = _check_frpc_running()
    return {
        "uptime_sec": int(now - START_TIME),
        "rss_mb": _read_rss_mb(),
        "db_size_kb": db_size_kb,
        "battery": batt_copy,
        "frp_running": frp_running,
        "frp_cmd": frp_cmd,
        "frp_tail": [ln.rstrip("\r\n") for ln in _read_tail_lines(FRP_LOG_FILE, 8)],
    }


# ==================== 公共 GPS 上报处理（供 5055 和 8082 单端口共用） ====================
def extract_gps_token_from_path(path: str) -> tuple:
    """
    解析路径中的上报模式与 Token：
    - /r/<token> 或 /r/<token>/  -> (True, <token>)
    - /report 或 /report/        -> (True, "")
    - 其他                       -> (False, "")
    """
    clean = path.rstrip("/")
    if clean == "/report":
        return True, ""
    if clean.startswith("/r/"):
        token_part = clean[3:]
        if "/" not in token_part and token_part:
            return True, urllib.parse.unquote(token_part)
    return False, ""


def handle_gps_report_request(
    handler: BaseHTTPRequestHandler,
    parsed: urllib.parse.ParseResult,
    path_token: str = "",
) -> None:
    params = urllib.parse.parse_qs(parsed.query)

    if handler.command == "POST":
        length = int(handler.headers.get("Content-Length", "0") or "0")
        if length > MAX_BODY_BYTES:
            handler.send_response(413)
            handler.end_headers()
            handler.wfile.write(b"Payload Too Large")
            return
        if length > 0:
            body = handler.rfile.read(length).decode("utf-8", errors="ignore")
            for k, v in urllib.parse.parse_qs(body).items():
                params.setdefault(k, v)

    # 校验可选上报 Token
    cfg = get_runtime_settings()
    expected_token = cfg["report_token"]
    if expected_token:
        provided_token = (
            path_token
            or (params.get("token") or [""])[0].strip()
            or handler.headers.get("X-Report-Token", "").strip()
        )
        if not provided_token or not hmac.compare_digest(provided_token, expected_token):
            add_event("WARN", f"拒绝未授权 GPS 上报（来源 {handler.client_address[0]}）")
            handler.send_response(401)
            handler.send_header("Content-Type", "text/plain; charset=utf-8")
            handler.end_headers()
            handler.wfile.write(b"Invalid report token")
            return

    unique_id = (params.get("id") or params.get("deviceid") or [""])[0].strip()
    lat_s = (params.get("lat") or [""])[0].strip()
    lon_s = (params.get("lon") or [""])[0].strip()
    batt_s = (params.get("batt") or ["-1"])[0].strip()
    speed_s = (params.get("speed") or ["0"])[0].strip()

    if not unique_id or not lat_s or not lon_s:
        handler.send_response(400)
        handler.end_headers()
        handler.wfile.write(b"Missing id/lat/lon")
        return

    if len(unique_id) > 64:
        handler.send_response(400)
        handler.end_headers()
        handler.wfile.write(b"Invalid device id")
        return

    try:
        lat = float(lat_s)
        lon = float(lon_s)
        batt = float(batt_s) if batt_s else -1.0
        speed = float(speed_s) if speed_s else 0.0
    except ValueError:
        handler.send_response(400)
        handler.end_headers()
        handler.wfile.write(b"Invalid numeric parameter")
        return

    if not (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    ):
        handler.send_response(400)
        handler.end_headers()
        handler.wfile.write(b"Coordinates out of range")
        return

    if not math.isfinite(batt):
        batt = -1.0
    if not math.isfinite(speed):
        speed = 0.0

    ok, code, msg = record_position(unique_id, lat, lon, batt, max(0.0, speed))
    handler.send_response(code)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.end_headers()
    handler.wfile.write(msg.encode("utf-8"))


# ==================== 5055 端口：兼容旧版 GPS 定位接收服务 ====================
class GpsHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("[GPS] %s - " + fmt, self.client_address[0], *args)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        _, path_token = extract_gps_token_from_path(parsed.path)
        handle_gps_report_request(self, parsed, path_token=path_token)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        _, path_token = extract_gps_token_from_path(parsed.path)
        handle_gps_report_request(self, parsed, path_token=path_token)


# ==================== 8082 端口：单端口 GPS 上报 + Traccar API + 中文管理后台 ====================
class WebApiHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("[WEB] %s - " + fmt, self.client_address[0], *args)

    def _client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return xff or self.client_address[0]

    def _accepts_gzip(self) -> bool:
        return "gzip" in self.headers.get("Accept-Encoding", "").lower()

    def _send_json(self, code: int, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        use_gzip = len(data) >= 1024 and self._accepts_gzip()
        if use_gzip:
            data = gzip.compress(data, compresslevel=6)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _send_html(self, code: int, text: str):
        data = text.encode("utf-8")
        use_gzip = self._accepts_gzip()
        if use_gzip:
            data = gzip.compress(data, compresslevel=6)
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _require_auth(self, admin_only: bool = False):
        ip = self._client_ip()
        if is_ip_rate_limited(ip):
            self.send_response(429)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Too many failed login attempts. Try again later.")
            return None

        auth_header = self.headers.get("Authorization", "")
        user = authenticate_basic(auth_header)
        if not user:
            if auth_header:
                record_auth_failure(ip)
                add_event("AUTH", f"登录验证失败（来源 {ip}）")
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="FamilyLocator"')
            self.end_headers()
            self.wfile.write(b"Unauthorized")
            return None

        clear_auth_failures(ip)
        if admin_only and not user["is_admin"]:
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"Forbidden: Admin required")
            return None
        return user

    def _is_root_gps_query(self, parsed: urllib.parse.ParseResult) -> bool:
        if parsed.path not in ("", "/"):
            return False
        qs = urllib.parse.parse_qs(parsed.query)
        has_id = bool((qs.get("id") or qs.get("deviceid") or [""])[0].strip())
        has_coord = bool((qs.get("lat") or [""])[0].strip() and (qs.get("lon") or [""])[0].strip())
        return has_id and has_coord

    def _redirect_admin(self, flash: str = "") -> None:
        loc = "/"
        if flash:
            loc = "/?msg=" + urllib.parse.quote(flash)
        self.send_response(303)
        self.send_header("Location", loc)
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # 1. 健康检查（供 Termux 看门狗脚本探测）
        if path == "/api/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "version": APP_VERSION,
                    "uptimeSec": int(time.time() - START_TIME),
                    "webPort": WEB_PORT,
                    "gpsPort": GPS_PORT,
                },
            )
            return

        # 2. 单端口 GPS 上报（支持 /report、/r/<token> 以及 /?id=...&lat=...&lon=...）
        is_gps_path, path_token = extract_gps_token_from_path(path)
        if is_gps_path or self._is_root_gps_query(parsed):
            handle_gps_report_request(self, parsed, path_token=path_token)
            return

        # 3. Traccar 兼容设备列表 API
        if path == "/api/devices":
            user = self._require_auth()
            if not user:
                return
            cfg = get_runtime_settings()
            devs = get_authorized_devices(user)
            now_ts = time.time()
            payload = []
            for d in devs:
                last_ts = parse_iso_ts(d["last_update"])
                online = (now_ts - last_ts) <= cfg["online_timeout_sec"] if last_ts > 0 else False
                payload.append(
                    {
                        "id": d["id"],
                        "name": d["name"],
                        "uniqueId": d["unique_id"],
                        "status": "online" if online else "offline",
                        "commandOnline": is_command_listener_online(d["unique_id"], now_ts),
                        "lastUpdate": d["last_update"] or None,
                    }
                )
            self._send_json(200, payload)
            return

        # 3b. 被守护设备长轮询指令接口（支持 Basic Auth 或 REPORT_TOKEN）
        if path == "/api/device/command":
            qs = urllib.parse.parse_qs(parsed.query)
            unique_id = (qs.get("id") or qs.get("deviceid") or [""])[0].strip()
            if not unique_id or len(unique_id) > 64:
                self._send_json(400, {"error": "Missing or invalid id"})
                return

            auth_header = self.headers.get("Authorization", "")
            authed_user = authenticate_basic(auth_header) if auth_header else None
            cfg = get_runtime_settings()
            expected_token = cfg["report_token"]
            if not authed_user and expected_token:
                provided_token = (
                    (qs.get("token") or [""])[0].strip()
                    or self.headers.get("X-Report-Token", "").strip()
                )
                if not provided_token or not hmac.compare_digest(provided_token, expected_token):
                    self._send_json(401, {"error": "Unauthorized command poller"})
                    return

            wait_s = (qs.get("wait") or ["25"])[0].strip()
            wait_sec = int(wait_s) if wait_s.isdigit() else 25
            result = poll_device_locate_command(unique_id, wait_sec)
            self._send_json(200, result)
            return

        # 3c. 查询实时定位点名进度
        if path == "/api/commands/status":
            user = self._require_auth()
            if not user:
                return
            qs = urllib.parse.parse_qs(parsed.query)
            batch_id = (qs.get("batchId") or [""])[0].strip()
            if not batch_id:
                self._send_json(400, {"error": "batchId is required"})
                return
            res = get_locate_batch_status(batch_id, user)
            if res is None:
                self._send_json(404, {"error": "Batch not found"})
                return
            if res == "forbidden":
                self._send_json(403, {"error": "Forbidden"})
                return
            self._send_json(200, res)
            return

        # 4. Traccar 兼容最新定位 API
        if path == "/api/positions":
            user = self._require_auth()
            if not user:
                return
            devs = get_authorized_devices(user)
            dev_ids = [d["id"] for d in devs]
            self._send_json(200, get_latest_positions_for_ids(dev_ids))
            return

        # 5. Traccar 兼容历史轨迹查询 API（为后续轨迹回放打好基础）
        if path == "/api/reports/route":
            user = self._require_auth()
            if not user:
                return
            qs = urllib.parse.parse_qs(parsed.query)
            dev_id_s = (qs.get("deviceId") or [""])[0].strip()
            if not dev_id_s.isdigit():
                self._send_json(400, {"error": "deviceId is required"})
                return
            dev_id = int(dev_id_s)
            devs = get_authorized_devices(user)
            if dev_id not in {d["id"] for d in devs}:
                self._send_json(403, {"error": "Forbidden deviceId"})
                return
            from_iso = (qs.get("from") or [""])[0].strip()
            to_iso = (qs.get("to") or [""])[0].strip()
            limit_s = (qs.get("limit") or ["500"])[0].strip()
            limit = int(limit_s) if limit_s.isdigit() else 500
            self._send_json(200, get_route_positions(dev_id, from_iso, to_iso, limit=limit))
            return

        # 5b. 手机 App 检查最新版本 API（所有已登录家人账号均可调用）
        if path == "/api/app/version":
            user = self._require_auth()
            if not user:
                return
            self._send_json(200, get_app_release_info())
            return

        # 5c. 手机 App 下载托管在旧手机上的安卓 APK（流式分块发送，极低内存占用）
        if path == "/api/app/download/android.apk":
            user = self._require_auth()
            if not user:
                return
            apk_path = get_local_apk_path()
            if not os.path.isfile(apk_path):
                self._send_json(404, {"error": "尚未在服务端上传安卓 APK 安装包"})
                return
            size = os.path.getsize(apk_path)
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Disposition", 'attachment; filename="FamilyLocator-android.apk"')
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(apk_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        # 6. 管理员数据库在线备份下载
        if path == "/admin/backup.db":
            user = self._require_auth(admin_only=True)
            if not user:
                return
            data = create_db_backup_bytes()
            fname = f"family_locator_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        # 7. 中文管理后台页面
        if path in ("/", "/admin"):
            user = self._require_auth(admin_only=True)
            if not user:
                return
            qs = urllib.parse.parse_qs(parsed.query)
            flash = (qs.get("msg") or [""])[0].strip()
            host_header = self.headers.get("Host", f"127.0.0.1:{WEB_PORT}")
            self._send_html(200, render_admin_html(host_header, flash=flash))
            return

        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # 1. 支持 POST 方式单端口上报 GPS
        is_gps_path, path_token = extract_gps_token_from_path(path)
        if is_gps_path or path in ("", "/"):
            handle_gps_report_request(self, parsed, path_token=path_token)
            return

        # 1b. 发起实时定位（点名单台或全部已授权家人设备）
        if path == "/api/commands/locate":
            user = self._require_auth()
            if not user:
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > MAX_BODY_BYTES:
                self._send_json(413, {"ok": False, "message": "Payload Too Large"})
                return
            raw_body = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else ""
            req_data = {}
            if raw_body.strip():
                try:
                    req_data = json.loads(raw_body)
                    if not isinstance(req_data, dict):
                        req_data = {}
                except Exception:
                    qs_body = urllib.parse.parse_qs(raw_body)
                    req_data = {k: v[0] for k, v in qs_body.items() if v}

            auth_devs = get_authorized_devices(user)
            if not auth_devs:
                self._send_json(400, {"ok": False, "message": "当前账号下暂无授权设备"})
                return

            req_dev_id = req_data.get("deviceId")
            req_uid = str(req_data.get("uniqueId") or "").strip()
            exclude_uid = str(req_data.get("excludeUniqueId") or "").strip()

            targets = []
            if req_dev_id is not None and str(req_dev_id).strip() != "":
                try:
                    target_id = int(req_dev_id)
                except ValueError:
                    self._send_json(400, {"ok": False, "message": "无效的 deviceId"})
                    return
                targets = [d for d in auth_devs if d["id"] == target_id]
                if not targets:
                    self._send_json(403, {"ok": False, "message": "无权向该设备发起定位请求"})
                    return
            elif req_uid:
                targets = [d for d in auth_devs if d["unique_id"] == req_uid]
                if not targets:
                    self._send_json(403, {"ok": False, "message": "无权向该设备发起定位请求"})
                    return
            else:
                # 定位所有可见家人（若有其他家人设备则自动跳过发起者本机，仅 1 台时仍允许自测）
                others = [d for d in auth_devs if d["unique_id"] != exclude_uid] if exclude_uid else auth_devs
                targets = others if others else auth_devs

            res = create_locate_batch(user, targets)
            self._send_json(200, res)
            return

        if not path.startswith("/admin/"):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")
            return

        # 2. 管理后台写操作（需管理员权限 + CSRF 校验）
        user = self._require_auth(admin_only=True)
        if not user:
            return

        # 2a. 管理后台发布/上传新版 App APK（支持 multipart/form-data 大文件上传）
        if path == "/admin/app/publish":
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > MAX_APK_UPLOAD_BYTES:
                self.send_response(413)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"APK file too large (max 40MB)")
                return
            ctype = self.headers.get("Content-Type", "")
            raw_body = self.rfile.read(length)
            if "multipart/form-data" in ctype.lower():
                fields, files = parse_multipart_form_data(ctype, raw_body)
            else:
                parsed_form = urllib.parse.parse_qs(raw_body.decode("utf-8", errors="ignore"))
                fields = {k: v[0] for k, v in parsed_form.items() if v}
                files = {}

            cfg = get_runtime_settings()
            csrf_token = fields.get("csrf_token", "").strip()
            if not csrf_token or not hmac.compare_digest(csrf_token, cfg["csrf_secret"]):
                self.send_response(403)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Invalid CSRF token")
                return

            vcode_s = fields.get("android_version_code", "").strip()
            vname = fields.get("android_version_name", "").strip()
            changelog = fields.get("android_changelog", "").strip()
            dl_url = fields.get("android_download_url", "").strip()
            hm_vname = fields.get("harmony_version_name", "").strip()
            hm_log = fields.get("harmony_changelog", "").strip()

            uploaded_sha256 = None
            uploaded_size = 0
            apk_entry = files.get("apk_file")
            if apk_entry and apk_entry[1]:
                apk_filename, apk_bytes = apk_entry
                if len(apk_bytes) < 4 or apk_bytes[:4] != b"PK\x03\x04":
                    self._redirect_admin(flash="上传失败：文件不是有效的 APK（ZIP 格式校验未通过）")
                    return
                updates_dir = get_updates_dir()
                os.makedirs(updates_dir, exist_ok=True)
                target_apk = get_local_apk_path()
                tmp_apk = target_apk + ".tmp"
                with open(tmp_apk, "wb") as f:
                    f.write(apk_bytes)
                os.replace(tmp_apk, target_apk)
                uploaded_sha256 = hashlib.sha256(apk_bytes).hexdigest()
                uploaded_size = len(apk_bytes)
                add_event(
                    "CMD",
                    f"管理员上传新版安卓 APK（{apk_filename or 'android.apk'}，{uploaded_size / (1024 * 1024):.2f} MB）",
                )

            with db_lock:
                conn = get_conn()
                try:
                    if vcode_s.isdigit():
                        _set_setting_unlocked(conn, "android_version_code", vcode_s)
                    if vname:
                        _set_setting_unlocked(conn, "android_version_name", vname)
                    _set_setting_unlocked(conn, "android_changelog", changelog)
                    _set_setting_unlocked(conn, "android_download_url", dl_url)
                    _set_setting_unlocked(conn, "harmony_version_name", hm_vname)
                    _set_setting_unlocked(conn, "harmony_changelog", hm_log)
                    if uploaded_sha256 is not None:
                        _set_setting_unlocked(conn, "android_apk_sha256", uploaded_sha256)
                        _set_setting_unlocked(conn, "android_apk_size", str(uploaded_size))
                        _set_setting_unlocked(conn, "android_updated_at", utc_now_iso())
                    conn.commit()
                finally:
                    conn.close()

            flash_msg = "新版 App 信息已发布"
            if uploaded_sha256 is not None:
                flash_msg = f"新版安卓 APK（v{vname or vcode_s}，{uploaded_size / (1024 * 1024):.2f} MB）已上传并发布！"
            self._redirect_admin(flash=flash_msg)
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > MAX_BODY_BYTES:
            self.send_response(413)
            self.end_headers()
            self.wfile.write(b"Payload Too Large")
            return
        body = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else ""
        form = urllib.parse.parse_qs(body)

        cfg = get_runtime_settings()
        csrf_token = (form.get("csrf_token") or [""])[0].strip()
        if not csrf_token or not hmac.compare_digest(csrf_token, cfg["csrf_secret"]):
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Invalid CSRF token")
            return

        flash = "操作已保存"
        with db_lock:
            conn = get_conn()
            try:
                if path == "/admin/device/save":
                    uid = (form.get("unique_id") or [""])[0].strip()
                    name = (form.get("name") or [""])[0].strip()
                    if uid and name:
                        existing = conn.execute(
                            "SELECT id FROM devices WHERE unique_id = ?", (uid,)
                        ).fetchone()
                        if existing:
                            conn.execute(
                                "UPDATE devices SET name = ? WHERE unique_id = ?", (name, uid)
                            )
                            flash = f"已更新设备「{name}」"
                        else:
                            conn.execute(
                                "INSERT INTO devices (unique_id, name) VALUES (?, ?)", (uid, name)
                            )
                            flash = f"已新增设备「{name}」"
                        conn.commit()
                elif path == "/admin/device/clear":
                    dev_id = (form.get("id") or [""])[0].strip()
                    if dev_id.isdigit():
                        conn.execute("DELETE FROM positions WHERE device_id = ?", (int(dev_id),))
                        conn.commit()
                        flash = "已清空该设备的历史轨迹"
                elif path == "/admin/device/delete":
                    dev_id = (form.get("id") or [""])[0].strip()
                    if dev_id.isdigit():
                        conn.execute("DELETE FROM positions WHERE device_id = ?", (int(dev_id),))
                        conn.execute("DELETE FROM devices WHERE id = ?", (int(dev_id),))
                        conn.commit()
                        flash = "已删除设备及其历史数据"
                elif path == "/admin/user/save":
                    email = (form.get("email") or [""])[0].strip()
                    password = (form.get("password") or [""])[0]
                    name = (form.get("name") or [""])[0].strip() or email
                    is_admin = 1 if (form.get("is_admin") or [""])[0] == "1" else 0
                    allowed_list = form.get("allowed") or []
                    allowed_json = json.dumps(allowed_list, ensure_ascii=False)
                    if email:
                        existing = conn.execute(
                            "SELECT id, password FROM users WHERE lower(email) = lower(?)",
                            (email,),
                        ).fetchone()
                        if existing:
                            new_pwd_hash = (
                                hash_password(password) if password else existing["password"]
                            )
                            conn.execute(
                                """
                                UPDATE users
                                SET password = ?, name = ?, is_admin = ?, allowed_unique_ids = ?
                                WHERE id = ?
                                """,
                                (new_pwd_hash, name, is_admin, allowed_json, existing["id"]),
                            )
                            flash = f"已更新账号「{email}」"
                        elif password:
                            conn.execute(
                                """
                                INSERT INTO users (email, password, name, is_admin, allowed_unique_ids)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (email, hash_password(password), name, is_admin, allowed_json),
                            )
                            flash = f"已创建账号「{email}」"
                        else:
                            flash = "新增账号时必须填写密码"
                        conn.commit()
                elif path == "/admin/user/delete":
                    uid = (form.get("id") or [""])[0].strip()
                    if uid.isdigit() and int(uid) != user["id"]:
                        conn.execute("DELETE FROM users WHERE id = ?", (int(uid),))
                        conn.commit()
                        flash = "已删除账号"
                    else:
                        flash = "不能删除当前正在登录的管理员账号"
                elif path == "/admin/settings/save":
                    token = (form.get("report_token") or [""])[0].strip()
                    timeout_min_s = (form.get("online_timeout_min") or ["10"])[0].strip()
                    max_pos_s = (form.get("max_positions_per_device") or ["2000"])[0].strip()
                    auto_reg = "1" if (form.get("auto_register_devices") or [""])[0] == "1" else "0"

                    timeout_min = int(timeout_min_s) if timeout_min_s.isdigit() else 10
                    timeout_sec = max(60, min(86400, timeout_min * 60))
                    max_pos = int(max_pos_s) if max_pos_s.isdigit() else 2000
                    max_pos = max(100, min(50000, max_pos))

                    _set_setting_unlocked(conn, "report_token", token)
                    _set_setting_unlocked(conn, "online_timeout_sec", str(timeout_sec))
                    _set_setting_unlocked(conn, "max_positions_per_device", str(max_pos))
                    _set_setting_unlocked(conn, "auto_register_devices", auto_reg)
                    conn.commit()
                    flash = "系统安全与托管参数已保存"
            finally:
                conn.close()

        self._redirect_admin(flash=flash)


def _render_battery_card(batt: dict) -> str:
    if not batt.get("available"):
        reason = batt.get("reason", "not_installed")
        if reason == "timeout":
            return (
                '<div class="stat"><div class="stat-k">旧手机电池 / 温度</div>'
                '<div class="stat-v warn-text">Termux:API 超时</div>'
                '<div class="stat-sub">请在 MIUI 给 Termux:API 开自启动与后台弹出界面</div></div>'
            )
        if reason == "pending":
            return (
                '<div class="stat"><div class="stat-k">旧手机电池 / 温度</div>'
                '<div class="stat-v muted">读取中...</div>'
                '<div class="stat-sub">后台正在采集，稍后刷新显示</div></div>'
            )
        return (
            '<div class="stat"><div class="stat-k">旧手机电池 / 温度</div>'
            '<div class="stat-v muted">未安装 Termux:API</div>'
            '<div class="stat-sub">可选安装 termux-api 后显示</div></div>'
        )
    pct = batt.get("percentage", -1)
    temp = batt.get("temperature")
    plugged = batt.get("plugged", "")
    status = batt.get("status", "")

    plug_label = {
        "PLUGGED_AC": "交流充电中",
        "PLUGGED_USB": "USB 充电中",
        "PLUGGED_WIRELESS": "无线充电中",
        "UNPLUGGED": "电池供电中",
    }.get(plugged, status or "未知")

    warn_cls = ""
    if (isinstance(temp, (int, float)) and temp >= 42) or (
        isinstance(pct, (int, float)) and 0 <= pct <= 20 and plugged == "UNPLUGGED"
    ):
        warn_cls = " warn-text"

    temp_str = f"{temp:.1f}°C" if isinstance(temp, (int, float)) else "--"
    pct_str = f"{pct}%" if isinstance(pct, (int, float)) and pct >= 0 else "--"
    return (
        f'<div class="stat"><div class="stat-k">旧手机电池 / 温度</div>'
        f'<div class="stat-v{warn_cls}">{pct_str} · {temp_str}</div>'
        f'<div class="stat-sub">{html.escape(plug_label)}</div></div>'
    )


def render_admin_html(host_header: str, flash: str = "") -> str:
    cfg = get_runtime_settings()
    host_info = get_host_status()
    app_rel = get_app_release_info()
    weak_pwd = has_default_weak_admin_password()

    with db_lock:
        conn = get_conn()
        try:
            devices = [dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY id ASC")]
            users = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id ASC")]
            pos_map = {}
            count_map = {}
            total_positions = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            for d in devices:
                p = conn.execute(
                    "SELECT * FROM positions WHERE device_id = ? ORDER BY id DESC LIMIT 1",
                    (d["id"],),
                ).fetchone()
                if p:
                    pos_map[d["id"]] = dict(p)
                count_map[d["id"]] = conn.execute(
                    "SELECT COUNT(*) FROM positions WHERE device_id = ?", (d["id"],)
                ).fetchone()[0]
        finally:
            conn.close()

    csrf = html.escape(cfg["csrf_secret"])
    now_ts = time.time()
    dev_name_map = {d["unique_id"]: d["name"] for d in devices}

    # 构造复制用的单端口上报示例地址
    base_url = f"http://{host_header}"
    if cfg["report_token"]:
        single_gps_url = f"{base_url}/r/{urllib.parse.quote(cfg['report_token'])}"
    else:
        single_gps_url = f"{base_url}/report"

    dev_rows = []
    for d in devices:
        p = pos_map.get(d["id"])
        last_ts = parse_iso_ts(d["last_update"])
        online = (now_ts - last_ts) <= cfg["online_timeout_sec"] if last_ts > 0 else False
        badge = '<span class="on">在线</span>' if online else '<span class="off">离线</span>'
        coord = f"{p['latitude']:.5f}, {p['longitude']:.5f}" if p else "暂无上报"
        batt = f"{int(p['battery'])}%" if p and p["battery"] >= 0 else "--"
        speed = f"{p['speed'] * 1.852:.0f} km/h" if p and p["speed"] and p["speed"] > 0.5 else "静止"
        last_time = format_local_time(d["last_update"])
        pts = count_map.get(d["id"], 0)
        uid_js = json.dumps(d["unique_id"], ensure_ascii=False)
        name_js = json.dumps(d["name"], ensure_ascii=False)
        dev_rows.append(
            f"""
            <tr>
              <td><b>{html.escape(d['name'])}</b></td>
              <td><code>{html.escape(d['unique_id'])}</code></td>
              <td>{badge}</td>
              <td>{batt}</td>
              <td>{speed}</td>
              <td><code>{coord}</code><div class="mini">{html.escape(last_time)} · {pts}条</div></td>
              <td class="ops">
                <button class="btn-sub" type="button" onclick='fillDevice({uid_js}, {name_js})'>编辑</button>
                <form method="post" action="/admin/device/clear" style="display:inline" onsubmit="return confirm('确认清空该设备历史轨迹？')">
                  <input type="hidden" name="csrf_token" value="{csrf}" />
                  <input type="hidden" name="id" value="{d['id']}" />
                  <button class="btn-sub" type="submit">清轨迹</button>
                </form>
                <form method="post" action="/admin/device/delete" style="display:inline" onsubmit="return confirm('确认删除该设备及历史数据？')">
                  <input type="hidden" name="csrf_token" value="{csrf}" />
                  <input type="hidden" name="id" value="{d['id']}" />
                  <button class="btn-del" type="submit">删除</button>
                </form>
              </td>
            </tr>
            """
        )

    checkbox_html = "".join(
        f'<label class="chk"><input type="checkbox" name="allowed" value="{html.escape(d["unique_id"])}" /> '
        f'{html.escape(d["name"])} ({html.escape(d["unique_id"])})</label>'
        for d in devices
    )

    user_rows = []
    for u in users:
        role = '<span class="admin">管理员（看全部）</span>' if u["is_admin"] else "普通成员"
        try:
            allowed_list = json.loads(u["allowed_unique_ids"] or "[]")
        except Exception:
            allowed_list = []
        if u["is_admin"]:
            scope = "全部设备"
        elif allowed_list:
            scope = "、".join(f"{dev_name_map.get(x, x)}({x})" for x in allowed_list)
        else:
            scope = "未勾选任何设备"

        edit_payload = json.dumps(
            {
                "name": u["name"],
                "email": u["email"],
                "is_admin": bool(u["is_admin"]),
                "allowed": allowed_list,
            },
            ensure_ascii=False,
        )
        user_rows.append(
            f"""
            <tr>
              <td><b>{html.escape(u['name'])}</b></td>
              <td><code>{html.escape(u['email'])}</code></td>
              <td>{role}</td>
              <td>{html.escape(scope)}</td>
              <td class="ops">
                <button class="btn-sub" type="button" onclick='fillUser({edit_payload})'>编辑</button>
                <form method="post" action="/admin/user/delete" style="display:inline" onsubmit="return confirm('确认删除该账号？')">
                  <input type="hidden" name="csrf_token" value="{csrf}" />
                  <input type="hidden" name="id" value="{u['id']}" />
                  <button class="btn-del" type="submit">删除</button>
                </form>
              </td>
            </tr>
            """
        )

    with log_lock:
        ev_list = list(recent_events)[:25]
    if ev_list:
        event_rows = "".join(
            f'<li><span class="ev-t">{html.escape(e["time"])}</span>'
            f'<span class="ev-k ev-{html.escape(e["kind"].lower())}">{html.escape(e["kind"])}</span> '
            f'{html.escape(e["message"])}</li>'
            for e in ev_list
        )
    else:
        event_rows = '<li class="muted">暂无实时活动记录，等待手机上报位置...</li>'

    frp_badge = (
        '<span class="on">运行中</span>'
        if host_info["frp_running"]
        else '<span class="off">未检测到 frpc</span>'
    )
    rss_text = f"{host_info['rss_mb']} MB" if host_info["rss_mb"] >= 0 else "--"
    ports_desc = (
        f"单端口 {WEB_PORT}（已兼容 GPS 上报） + 兼容端口 {GPS_PORT}"
        if GPS_PORT > 0
        else f"纯单端口 {WEB_PORT}（已关闭独立 5055）"
    )
    flash_html = f'<div class="banner ok">{html.escape(flash)}</div>' if flash else ""
    weak_html = (
        '<div class="banner warn">安全提醒：管理员仍在使用默认密码 <code>123456</code>，暴露公网前请立即在下方修改密码！</div>'
        if weak_pwd
        else ""
    )

    frp_tail_html = ""
    if host_info["frp_tail"]:
        frp_tail_html = (
            '<details style="margin-top:10px"><summary class="mini" style="cursor:pointer">查看樱花 FRP 最近日志</summary>'
            '<pre class="log-box">'
            + html.escape("\n".join(host_info["frp_tail"]))
            + "</pre></details>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>家庭定位手机服务端 - 管理后台</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; background:#F3F5F9; margin:0; padding:14px; color:#111827; }}
  .wrap {{ max-width:980px; margin:0 auto; }}
  .card {{ background:#fff; border-radius:16px; padding:18px; margin-bottom:14px; box-shadow:0 4px 16px rgba(0,0,0,0.05); }}
  h1 {{ font-size:20px; margin:0 0 6px; }}
  h2 {{ font-size:16px; margin:0 0 10px; color:#0A59F7; }}
  p.sub {{ color:#6B7280; font-size:13px; margin:0 0 12px; line-height:1.5; }}
  .mini {{ color:#6B7280; font-size:11px; margin-top:2px; }}
  .muted {{ color:#9CA3AF; }}
  .warn-text {{ color:#DC2626 !important; }}
  .banner {{ padding:10px 14px; border-radius:12px; font-size:13px; margin-bottom:12px; }}
  .banner.ok {{ background:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; }}
  .banner.warn {{ background:#FEF2F2; color:#991B1B; border:1px solid #FECACA; }}
  .stats {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:10px; margin-top:12px; }}
  .stat {{ background:#F8FAFC; border:1px solid #E5E7EB; border-radius:12px; padding:12px; }}
  .stat-k {{ font-size:12px; color:#6B7280; }}
  .stat-v {{ font-size:17px; font-weight:700; margin-top:4px; color:#111827; }}
  .stat-sub {{ font-size:11px; color:#6B7280; margin-top:3px; }}
  .table-wrap {{ overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; min-width:600px; }}
  th, td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #F1F5F9; vertical-align:middle; }}
  th {{ color:#6B7280; font-weight:600; }}
  .on {{ background:#ECFDF5; color:#059669; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
  .off {{ background:#F3F4F6; color:#6B7280; padding:2px 8px; border-radius:999px; font-size:12px; }}
  .admin {{ background:#EFF6FF; color:#0A59F7; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; }}
  input[type=text], input[type=password], input[type=number] {{ padding:8px 10px; border:1px solid #D1D5DB; border-radius:8px; font-size:13px; margin:4px 6px 8px 0; }}
  button, a.btn-link {{ background:#0A59F7; color:#fff; border:none; border-radius:8px; padding:8px 14px; font-size:13px; cursor:pointer; text-decoration:none; display:inline-block; }}
  .btn-sub {{ background:#EFF6FF; color:#0A59F7; padding:5px 10px; font-size:12px; margin-right:4px; }}
  .btn-del {{ background:#FEE2E2; color:#DC2626; padding:5px 10px; font-size:12px; }}
  .chk {{ display:inline-block; margin:4px 12px 4px 0; font-size:13px; }}
  .ops {{ white-space:nowrap; }}
  .url-box {{ background:#F8FAFC; border:1px dashed #CBD5E1; border-radius:10px; padding:10px 12px; font-size:12px; line-height:1.7; margin-top:10px; }}
  code {{ background:#F1F5F9; padding:1px 5px; border-radius:4px; font-size:12px; }}
  ul.ev-list {{ list-style:none; padding:0; margin:0; font-size:12px; max-height:220px; overflow-y:auto; }}
  ul.ev-list li {{ padding:6px 0; border-bottom:1px solid #F1F5F9; }}
  .ev-t {{ color:#9CA3AF; margin-right:6px; font-family:monospace; }}
  .ev-k {{ display:inline-block; padding:1px 6px; border-radius:4px; font-size:11px; font-weight:600; }}
  .ev-gps {{ background:#ECFDF5; color:#059669; }}
  .ev-cmd {{ background:#EFF6FF; color:#0A59F7; }}
  .ev-warn, .ev-auth {{ background:#FEF2F2; color:#DC2626; }}
  .log-box {{ background:#0F172A; color:#E2E8F0; padding:10px; border-radius:8px; font-size:11px; overflow-x:auto; white-space:pre-wrap; }}
</style>
</head>
<body>
<div class="wrap">
  {flash_html}
  {weak_html}

  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
      <div>
        <h1>家庭定位手机服务端 <span style="font-size:12px;color:#6B7280;font-weight:400">v{APP_VERSION}</span></h1>
        <p class="sub" style="margin:0">{html.escape(ports_desc)}</p>
      </div>
      <div>
        <a class="btn-link btn-sub" href="/admin/backup.db">下载数据库备份</a>
        <a class="btn-link" href="/">刷新状态</a>
      </div>
    </div>

    <div class="stats">
      <div class="stat">
        <div class="stat-k">连续运行时间</div>
        <div class="stat-v">{html.escape(format_duration(host_info['uptime_sec']))}</div>
        <div class="stat-sub">内存占用 {rss_text}</div>
      </div>
      {_render_battery_card(host_info['battery'])}
      <div class="stat">
        <div class="stat-k">樱花 FRP 隧道进程</div>
        <div class="stat-v">{frp_badge}</div>
        <div class="stat-sub">{html.escape(host_info['frp_cmd'] or '如在其他设备穿透可忽略')}</div>
      </div>
      <div class="stat">
        <div class="stat-k">数据库与轨迹点</div>
        <div class="stat-v">{host_info['db_size_kb']} KB</div>
        <div class="stat-sub">设备 {len(devices)} 台 · 共 {total_positions} 条记录</div>
      </div>
    </div>

    <div class="url-box">
      <b>单隧道（推荐，仅需 1 条樱花 FRP 映射到 {WEB_PORT}）App 填写示例：</b><br/>
      • 8082 服务器地址（同步位置）：<code>{html.escape(base_url)}</code><br/>
      • 5055 定位上报地址（直接复用同隧道）：<code>{html.escape(single_gps_url)}</code>
    </div>
    {frp_tail_html}
  </div>

  <div class="card">
    <h2>1. 家庭设备列表</h2>
    <div class="table-wrap">
      <table>
        <tr><th>显示名称</th><th>设备 ID</th><th>状态</th><th>电量</th><th>速度</th><th>最新坐标 / 时间</th><th>操作</th></tr>
        {''.join(dev_rows)}
      </table>
    </div>
    <form method="post" action="/admin/device/save" style="margin-top:14px">
      <input type="hidden" name="csrf_token" value="{csrf}" />
      <input id="dev_uid" type="text" name="unique_id" placeholder="设备 ID（如 huawei01）" required />
      <input id="dev_name" type="text" name="name" placeholder="显示名称（如 华为(我)）" required />
      <button type="submit">新增 / 修改设备</button>
    </form>
  </div>

  <div class="card">
    <h2>2. 账号与“可见权限隔离”设置</h2>
    <p class="sub">点「编辑」可自动回填该账号信息；修改已有账号权限时若不改密码，密码框留空即可。</p>
    <div class="table-wrap">
      <table>
        <tr><th>成员</th><th>登录邮箱</th><th>角色</th><th>允许查看的设备</th><th>操作</th></tr>
        {''.join(user_rows)}
      </table>
    </div>
    <form method="post" action="/admin/user/save" style="margin-top:14px">
      <input type="hidden" name="csrf_token" value="{csrf}" />
      <div>
        <input id="u_name" type="text" name="name" placeholder="成员称呼（如 对象 / 妈妈）" required />
        <input id="u_email" type="text" name="email" placeholder="登录邮箱（如 partner@home.com）" required />
        <input id="u_pwd" type="password" name="password" placeholder="密码（修改旧账号可留空）" />
        <label class="chk"><input id="u_admin" type="checkbox" name="is_admin" value="1" /> 设为管理员（可看全部）</label>
      </div>
      <div style="margin:6px 0 10px">
        <span style="font-size:13px;color:#4B5563">勾选该成员允许查看的设备：</span><br/>
        {checkbox_html}
      </div>
      <button type="submit">保存账号与权限</button>
    </form>
  </div>

  <div class="card">
    <h2>3. 安全与旧手机托管参数</h2>
    <form method="post" action="/admin/settings/save">
      <input type="hidden" name="csrf_token" value="{csrf}" />
      <div>
        <label class="mini">可选上报密钥（Token，留空则兼容无密钥上报；设置后 App 上报地址改为上方 <code>/r/密钥</code>）：</label><br/>
        <input type="text" name="report_token" value="{html.escape(cfg['report_token'])}" placeholder="留空或输入自定义密钥，如 home2026" style="width:280px" />
      </div>
      <div style="margin-top:4px">
        <label class="chk">离线判定(分钟) <input type="number" name="online_timeout_min" min="1" max="1440" value="{cfg['online_timeout_sec'] // 60}" style="width:80px" /></label>
        <label class="chk">每设备保留轨迹条数 <input type="number" name="max_positions_per_device" min="100" max="50000" value="{cfg['max_positions_per_device']}" style="width:95px" /></label>
        <label class="chk"><input type="checkbox" name="auto_register_devices" value="1" {'checked' if cfg['auto_register_devices'] else ''} /> 允许未知设备 ID 自动注册</label>
      </div>
      <button type="submit" style="margin-top:6px">保存托管参数</button>
    </form>
  </div>

  <div class="card">
    <h2>4. 手机 App 版本发布（应用内一键更新）</h2>
    <p class="sub">从 GitHub Actions 下载新版 <code>app-release.apk</code>（或 <code>app-debug.apk</code>）后上传到这里，红米 / vivo 手机在 App「设置 → 检查并更新 App」即可自动下载安装，无需科学上网。</p>
    <div class="url-box" style="margin-bottom:12px">
      • 当前已发布安卓版：<b>{html.escape(('v' + app_rel['android']['versionName'] + ' (Build ' + str(app_rel['android']['versionCode']) + ')') if app_rel['android']['versionCode'] > 0 else '尚未发布')}</b><br/>
      • 服务器本地 APK：{'<span class="on">已托管</span> ' + f"{app_rel['android']['fileSize'] / (1024 * 1024):.2f} MB · 更新于 {html.escape(format_local_time(app_rel['android']['updatedAt']))}" if app_rel['android']['hasLocalApk'] else '<span class="off">未上传</span>'}
    </div>
    <form method="post" action="/admin/app/publish" enctype="multipart/form-data">
      <input type="hidden" name="csrf_token" value="{csrf}" />
      <div>
        <input type="number" name="android_version_code" min="1" value="{app_rel['android']['versionCode'] or 3}" placeholder="安卓版本号(数字如 3)" style="width:140px" required />
        <input type="text" name="android_version_name" value="{html.escape(app_rel['android']['versionName'] or '2.3.0')}" placeholder="安卓版本名(如 2.3.0)" style="width:150px" required />
        <input type="file" name="apk_file" accept=".apk,application/vnd.android.package-archive" style="font-size:12px;margin:4px 0" />
      </div>
      <div>
        <input type="text" name="android_changelog" value="{html.escape(app_rel['android']['changelog'])}" placeholder="更新说明（如：新增主动实时定位与在线更新）" style="width:100%;max-width:560px" />
      </div>
      <div>
        <input type="text" name="android_download_url" value="{html.escape(app_rel['android']['downloadUrl'])}" placeholder="可选：外部 APK 直链（留空则优先使用上方上传的本地 APK）" style="width:100%;max-width:560px" />
      </div>
      <div style="margin-top:4px">
        <input type="text" name="harmony_version_name" value="{html.escape(app_rel['harmony']['versionName'] or '2.3.0')}" placeholder="鸿蒙最新版本号(如 2.3.0)" style="width:170px" />
        <input type="text" name="harmony_changelog" value="{html.escape(app_rel['harmony']['changelog'])}" placeholder="鸿蒙更新提示（可选）" style="width:100%;max-width:380px" />
      </div>
      <button type="submit" style="margin-top:6px">上传 APK 并发布新版本</button>
    </form>
  </div>

  <div class="card">
    <h2>5. 最近上报与安全日志</h2>
    <ul class="ev-list">{event_rows}</ul>
  </div>
</div>
<script>
function fillDevice(uid, name) {{
  document.getElementById('dev_uid').value = uid;
  document.getElementById('dev_name').value = name;
  document.getElementById('dev_name').focus();
}}
function fillUser(u) {{
  document.getElementById('u_name').value = u.name || '';
  document.getElementById('u_email').value = u.email || '';
  document.getElementById('u_pwd').value = '';
  document.getElementById('u_admin').checked = !!u.is_admin;
  var allowed = new Set(u.allowed || []);
  document.querySelectorAll('input[name="allowed"]').forEach(function(cb) {{
    cb.checked = allowed.has(cb.value);
  }});
  document.getElementById('u_name').focus();
}}
</script>
</body>
</html>"""


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    setup_logging()
    init_db()
    trigger_battery_refresh_async(min_interval_sec=0.0)

    web_server = ReusableThreadingHTTPServer((BIND_HOST, WEB_PORT), WebApiHandler)
    gps_server = None
    if GPS_PORT > 0 and GPS_PORT != WEB_PORT:
        gps_server = ReusableThreadingHTTPServer((BIND_HOST, GPS_PORT), GpsHandler)
        t_gps = threading.Thread(target=gps_server.serve_forever, daemon=True)
        t_gps.start()

    def _shutdown_handler(signum, _frame):
        logger.info("收到退出信号(%s)，正在安全关闭服务端...", signum)
        wake_all_command_pollers()
        threading.Thread(target=web_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown_handler)
    signal.signal(signal.SIGINT, _shutdown_handler)

    logger.info("==========================================")
    logger.info(" FamilyLocator 轻量手机服务端 v%s 已启动!", APP_VERSION)
    logger.info(" - 单端口 Web / API / GPS: http://127.0.0.1:%d", WEB_PORT)
    if gps_server:
        logger.info(" - 兼容独立 GPS 上报端口: %d", GPS_PORT)
    else:
        logger.info(" - 独立 GPS 端口已关闭（使用 %d 单端口模式）", WEB_PORT)
    logger.info(" - 数据库路径: %s", DB_PATH)
    logger.info(" - 默认管理员: admin@home.com / 123456（请及时修改）")
    logger.info("==========================================")

    try:
        web_server.serve_forever()
    except KeyboardInterrupt:
        logger.info("收到中断信号，正在安全关闭服务端...")
    finally:
        wake_all_command_pollers()
        if gps_server:
            gps_server.shutdown()
            gps_server.server_close()
        web_server.server_close()
        logger.info("服务端已安全退出。")


if __name__ == "__main__":
    main()
