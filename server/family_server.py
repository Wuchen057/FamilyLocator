#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FamilyLocator 轻量级定位服务端（专为闲置安卓手机 Termux 优化）
- 零第三方依赖（仅使用 Python 标准库），内存占用约 15~20MB
- 100% 兼容鸿蒙版与安卓版 FamilyLocator App（以及 Traccar Client）
- 5055 端口：接收手机 GPS 与电量上报（OsmAnd 协议）
- 8082 端口：提供 Traccar 兼容 API（含按账号严格隔离查看权限）+ 中文网页管理后台
"""

import base64
import datetime
import html
import json
import os
import sqlite3
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "family_locator.db")
WEB_PORT = int(os.environ.get("WEB_PORT", "8082"))
GPS_PORT = int(os.environ.get("GPS_PORT", "5055"))
ONLINE_TIMEOUT_SEC = 600  # 10 分钟内有上报即视为在线

db_lock = threading.Lock()


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_ts(iso_str: str) -> float:
    if not iso_str:
        return 0.0
    try:
        dt = datetime.datetime.strptime(iso_str, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc
        )
        return dt.timestamp()
    except Exception:
        return 0.0


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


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
                    ("admin@home.com", "123456", "管理员(我)"),
                )
            conn.commit()
        finally:
            conn.close()


def record_position(unique_id: str, lat: float, lon: float, batt: float, speed_knots: float) -> None:
    now_iso = utc_now_iso()
    with db_lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT id FROM devices WHERE unique_id = ?", (unique_id,)
            ).fetchone()
            if row is None:
                cur = conn.execute(
                    "INSERT INTO devices (unique_id, name, last_update) VALUES (?, ?, ?)",
                    (unique_id, unique_id, now_iso),
                )
                device_id = cur.lastrowid
            else:
                device_id = row["id"]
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

            # 每个设备仅保留最近 2000 条轨迹，避免长期运行撑爆旧手机存储
            conn.execute(
                """
                DELETE FROM positions
                WHERE device_id = ?
                  AND id NOT IN (
                      SELECT id FROM positions WHERE device_id = ? ORDER BY id DESC LIMIT 2000
                  )
                """,
                (device_id, device_id),
            )
            conn.commit()
        finally:
            conn.close()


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
                "SELECT * FROM users WHERE lower(email) = lower(?) AND password = ?",
                (email.strip(), password),
            ).fetchone()
            return dict(row) if row else None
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
                    attrs = {}
                    if row["battery"] is not None and row["battery"] >= 0:
                        attrs["batteryLevel"] = round(float(row["battery"]), 1)
                    result.append(
                        {
                            "id": row["id"],
                            "deviceId": row["device_id"],
                            "latitude": row["latitude"],
                            "longitude": row["longitude"],
                            "speed": row["speed"] or 0.0,
                            "fixTime": row["fix_time"],
                            "deviceTime": row["fix_time"],
                            "attributes": attrs,
                        }
                    )
        finally:
            conn.close()
    return result


# ==================== 5055 端口：GPS 定位接收服务 ====================
class GpsHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}][GPS] " + (fmt % args), flush=True)

    def _handle_report(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        if self.command == "POST":
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                body = self.rfile.read(length).decode("utf-8", errors="ignore")
                for k, v in urllib.parse.parse_qs(body).items():
                    params.setdefault(k, v)

        unique_id = (params.get("id") or params.get("deviceid") or [""])[0].strip()
        lat_s = (params.get("lat") or [""])[0].strip()
        lon_s = (params.get("lon") or [""])[0].strip()
        batt_s = (params.get("batt") or ["-1"])[0].strip()
        speed_s = (params.get("speed") or ["0"])[0].strip()

        if not unique_id or not lat_s or not lon_s:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Missing id/lat/lon")
            return

        try:
            lat = float(lat_s)
            lon = float(lon_s)
            batt = float(batt_s) if batt_s else -1.0
            speed = float(speed_s) if speed_s else 0.0
        except ValueError:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Invalid numeric parameter")
            return

        record_position(unique_id, lat, lon, batt, speed)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_GET(self):
        self._handle_report()

    def do_POST(self):
        self._handle_report()


# ==================== 8082 端口：Traccar API + 中文管理后台 ====================
class WebApiHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}][WEB] " + (fmt % args), flush=True)

    def _send_json(self, code: int, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, code: int, text: str):
        data = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _require_auth(self, admin_only: bool = False):
        user = authenticate_basic(self.headers.get("Authorization", ""))
        if not user:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="FamilyLocator"')
            self.end_headers()
            self.wfile.write(b"Unauthorized")
            return None
        if admin_only and not user["is_admin"]:
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"Forbidden: Admin required")
            return None
        return user

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/devices":
            user = self._require_auth()
            if not user:
                return
            devs = get_authorized_devices(user)
            now_ts = time.time()
            payload = []
            for d in devs:
                last_ts = parse_iso_ts(d["last_update"])
                online = (now_ts - last_ts) <= ONLINE_TIMEOUT_SEC if last_ts > 0 else False
                payload.append(
                    {
                        "id": d["id"],
                        "name": d["name"],
                        "uniqueId": d["unique_id"],
                        "status": "online" if online else "offline",
                        "lastUpdate": d["last_update"] or None,
                    }
                )
            self._send_json(200, payload)
            return

        if path == "/api/positions":
            user = self._require_auth()
            if not user:
                return
            devs = get_authorized_devices(user)
            dev_ids = [d["id"] for d in devs]
            self._send_json(200, get_latest_positions_for_ids(dev_ids))
            return

        if path == "/" or path == "/admin":
            user = self._require_auth(admin_only=True)
            if not user:
                return
            self._send_html(200, render_admin_html())
            return

        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        user = self._require_auth(admin_only=True)
        if not user:
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else ""
        form = urllib.parse.parse_qs(body)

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
                        else:
                            conn.execute(
                                "INSERT INTO devices (unique_id, name) VALUES (?, ?)", (uid, name)
                            )
                        conn.commit()
                elif path == "/admin/device/delete":
                    dev_id = (form.get("id") or [""])[0].strip()
                    if dev_id.isdigit():
                        conn.execute("DELETE FROM positions WHERE device_id = ?", (int(dev_id),))
                        conn.execute("DELETE FROM devices WHERE id = ?", (int(dev_id),))
                        conn.commit()
                elif path == "/admin/user/save":
                    email = (form.get("email") or [""])[0].strip()
                    password = (form.get("password") or [""])[0]
                    name = (form.get("name") or [""])[0].strip() or email
                    is_admin = 1 if (form.get("is_admin") or [""])[0] == "1" else 0
                    allowed_list = form.get("allowed") or []
                    allowed_json = json.dumps(allowed_list, ensure_ascii=False)
                    if email and password:
                        existing = conn.execute(
                            "SELECT id FROM users WHERE lower(email) = lower(?)", (email,)
                        ).fetchone()
                        if existing:
                            conn.execute(
                                """
                                UPDATE users
                                SET password = ?, name = ?, is_admin = ?, allowed_unique_ids = ?
                                WHERE id = ?
                                """,
                                (password, name, is_admin, allowed_json, existing["id"]),
                            )
                        else:
                            conn.execute(
                                """
                                INSERT INTO users (email, password, name, is_admin, allowed_unique_ids)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (email, password, name, is_admin, allowed_json),
                            )
                        conn.commit()
                elif path == "/admin/user/delete":
                    uid = (form.get("id") or [""])[0].strip()
                    if uid.isdigit() and int(uid) != user["id"]:
                        conn.execute("DELETE FROM users WHERE id = ?", (int(uid),))
                        conn.commit()
            finally:
                conn.close()

        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()


def render_admin_html() -> str:
    with db_lock:
        conn = get_conn()
        try:
            devices = [dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY id ASC")]
            users = [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id ASC")]
            pos_map = {}
            for d in devices:
                p = conn.execute(
                    "SELECT * FROM positions WHERE device_id = ? ORDER BY id DESC LIMIT 1",
                    (d["id"],),
                ).fetchone()
                if p:
                    pos_map[d["id"]] = dict(p)
        finally:
            conn.close()

    now_ts = time.time()
    dev_rows = []
    for d in devices:
        p = pos_map.get(d["id"])
        last_ts = parse_iso_ts(d["last_update"])
        online = (now_ts - last_ts) <= ONLINE_TIMEOUT_SEC if last_ts > 0 else False
        badge = '<span class="on">在线</span>' if online else '<span class="off">离线</span>'
        coord = f"{p['latitude']:.5f}, {p['longitude']:.5f}" if p else "暂无上报"
        batt = f"{int(p['battery'])}%" if p and p["battery"] >= 0 else "--"
        dev_rows.append(
            f"""
            <tr>
              <td><b>{html.escape(d['name'])}</b></td>
              <td><code>{html.escape(d['unique_id'])}</code></td>
              <td>{badge}</td>
              <td>{batt}</td>
              <td>{coord}</td>
              <td>
                <form method="post" action="/admin/device/delete" style="display:inline" onsubmit="return confirm('确认删除该设备？')">
                  <input type="hidden" name="id" value="{d['id']}" />
                  <button class="btn-del" type="submit">删除</button>
                </form>
              </td>
            </tr>
            """
        )

    checkbox_html = "".join(
        f'<label class="chk"><input type="checkbox" name="allowed" value="{html.escape(d["unique_id"])}" /> {html.escape(d["name"])} ({html.escape(d["unique_id"])})</label>'
        for d in devices
    )

    user_rows = []
    for u in users:
        role = '<span class="admin">管理员（看全部）</span>' if u["is_admin"] else "普通成员"
        try:
            allowed_list = json.loads(u["allowed_unique_ids"] or "[]")
        except Exception:
            allowed_list = []
        scope = "全部设备" if u["is_admin"] else (", ".join(allowed_list) if allowed_list else "未勾选任何设备")
        user_rows.append(
            f"""
            <tr>
              <td><b>{html.escape(u['name'])}</b></td>
              <td><code>{html.escape(u['email'])}</code></td>
              <td>{role}</td>
              <td>{html.escape(scope)}</td>
              <td>
                <form method="post" action="/admin/user/delete" style="display:inline" onsubmit="return confirm('确认删除该账号？')">
                  <input type="hidden" name="id" value="{u['id']}" />
                  <button class="btn-del" type="submit">删除</button>
                </form>
              </td>
            </tr>
            """
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>家庭定位轻量服务端 - 管理后台</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; background:#F3F5F9; margin:0; padding:16px; color:#111827; }}
  .wrap {{ max-width:900px; margin:0 auto; }}
  .card {{ background:#fff; border-radius:16px; padding:18px; margin-bottom:16px; box-shadow:0 4px 16px rgba(0,0,0,0.06); }}
  h1 {{ font-size:20px; margin:0 0 6px; }}
  h2 {{ font-size:16px; margin:0 0 12px; color:#0A59F7; }}
  p.sub {{ color:#6B7280; font-size:13px; margin:0 0 12px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:10px 8px; border-bottom:1px solid #F1F5F9; }}
  th {{ color:#6B7280; font-weight:600; }}
  .on {{ background:#ECFDF5; color:#059669; padding:2px 8px; border-radius:999px; font-size:12px; }}
  .off {{ background:#F3F4F6; color:#6B7280; padding:2px 8px; border-radius:999px; font-size:12px; }}
  .admin {{ background:#EFF6FF; color:#0A59F7; padding:2px 8px; border-radius:999px; font-size:12px; }}
  input[type=text], input[type=password] {{ padding:8px 10px; border:1px solid #D1D5DB; border-radius:8px; font-size:13px; margin:4px 6px 8px 0; }}
  button {{ background:#0A59F7; color:#fff; border:none; border-radius:8px; padding:8px 14px; font-size:13px; cursor:pointer; }}
  .btn-del {{ background:#FEE2E2; color:#DC2626; padding:4px 10px; font-size:12px; }}
  .chk {{ display:inline-block; margin:4px 12px 4px 0; font-size:13px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>家庭定位轻量服务端（手机托管版）</h1>
    <p class="sub">运行状态正常 · 接收端口 <code>{GPS_PORT}</code> · API/后台端口 <code>{WEB_PORT}</code></p>
  </div>

  <div class="card">
    <h2>1. 家庭设备列表</h2>
    <table>
      <tr><th>显示名称</th><th>设备 ID</th><th>状态</th><th>电量</th><th>最新坐标</th><th>操作</th></tr>
      {''.join(dev_rows)}
    </table>
    <form method="post" action="/admin/device/save" style="margin-top:14px">
      <input type="text" name="unique_id" placeholder="设备 ID（如 huawei01）" required />
      <input type="text" name="name" placeholder="显示名称（如 华为(我)）" required />
      <button type="submit">新增 / 修改名称</button>
    </form>
  </div>

  <div class="card">
    <h2>2. 账号与“可见权限隔离”设置</h2>
    <p class="sub">输入已有邮箱可修改密码或重新勾选可见设备；普通成员只能看到你勾选的设备。</p>
    <table>
      <tr><th>成员</th><th>登录邮箱</th><th>角色</th><th>允许查看的设备</th><th>操作</th></tr>
      {''.join(user_rows)}
    </table>
    <form method="post" action="/admin/user/save" style="margin-top:14px">
      <div>
        <input type="text" name="name" placeholder="成员称呼（如 对象 / 妈妈）" required />
        <input type="text" name="email" placeholder="登录邮箱（如 partner@home.com）" required />
        <input type="password" name="password" placeholder="登录密码" required />
        <label class="chk"><input type="checkbox" name="is_admin" value="1" /> 设为管理员（可看全部）</label>
      </div>
      <div style="margin:6px 0 10px">
        <span style="font-size:13px;color:#4B5563">勾选该成员允许查看的设备：</span><br/>
        {checkbox_html}
      </div>
      <button type="submit">保存账号与权限</button>
    </form>
  </div>
</div>
</body>
</html>"""


def main():
    init_db()
    gps_server = ThreadingHTTPServer(("0.0.0.0", GPS_PORT), GpsHandler)
    web_server = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), WebApiHandler)

    t_gps = threading.Thread(target=gps_server.serve_forever, daemon=True)
    t_gps.start()

    print("==========================================", flush=True)
    print(f" FamilyLocator 轻量定位服务端已启动!", flush=True)
    print(f" - 定位上报端口: {GPS_PORT}", flush=True)
    print(f" - API / 管理后台: http://127.0.0.1:{WEB_PORT}", flush=True)
    print(f" - 默认管理员: admin@home.com / 123456", flush=True)
    print("==========================================", flush=True)

    try:
        web_server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在安全关闭服务端...", flush=True)
    finally:
        gps_server.shutdown()
        web_server.shutdown()


if __name__ == "__main__":
    main()
