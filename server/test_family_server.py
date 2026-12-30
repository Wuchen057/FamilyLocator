#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FamilyLocator 轻量手机服务端自动化测试"""

import base64
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

import family_server as fs


def basic_auth_header(email: str, password: str) -> str:
    raw = f"{email}:{password}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def http_req(
    url: str,
    method: str = "GET",
    headers: dict = None,
    data: bytes = None,
) -> tuple:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(), dict(e.headers)
        finally:
            e.close()


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_req_no_redirect(
    url: str,
    method: str = "GET",
    headers: dict = None,
    data: bytes = None,
) -> tuple:
    opener = urllib.request.build_opener(NoRedirectHandler())
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(), dict(e.headers)
        finally:
            e.close()


class FamilyServerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_locator.db")

        self._orig_db = fs.DB_PATH
        fs.DB_PATH = self.db_path
        fs.auth_failures.clear()
        fs.recent_events.clear()
        fs.insert_counters.clear()
        with fs.cmd_lock:
            fs.server_stopping = False
            fs.device_conds.clear()
            fs.device_poll_last_seen.clear()
            fs.pending_locate_cmds.clear()
            fs.locate_batches.clear()

        fs.init_db()

        self.web_srv = fs.ReusableThreadingHTTPServer(("127.0.0.1", 0), fs.WebApiHandler)
        self.gps_srv = fs.ReusableThreadingHTTPServer(("127.0.0.1", 0), fs.GpsHandler)
        self.web_port = self.web_srv.server_address[1]
        self.gps_port = self.gps_srv.server_address[1]

        self.t_web = threading.Thread(target=self.web_srv.serve_forever, daemon=True)
        self.t_gps = threading.Thread(target=self.gps_srv.serve_forever, daemon=True)
        self.t_web.start()
        self.t_gps.start()

        self.web_base = f"http://127.0.0.1:{self.web_port}"
        self.gps_base = f"http://127.0.0.1:{self.gps_port}"
        self.admin_auth = {"Authorization": basic_auth_header("admin@home.com", "123456")}

    def tearDown(self):
        fs.wake_all_command_pollers()
        self.web_srv.shutdown()
        self.web_srv.server_close()
        self.gps_srv.shutdown()
        self.gps_srv.server_close()
        fs.DB_PATH = self._orig_db
        self.tmpdir.cleanup()

    def test_health_endpoint(self):
        code, body, _ = http_req(f"{self.web_base}/api/health")
        self.assertEqual(code, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], fs.APP_VERSION)

    def test_legacy_plaintext_password_migration(self):
        # 模拟旧版数据库里的明文密码
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO users (email, password, name, is_admin, allowed_unique_ids) VALUES (?, ?, ?, 0, ?)",
            ("legacy@home.com", "plain_secret", "旧成员", '["huawei01"]'),
        )
        conn.commit()
        conn.close()

        # 重新执行 init_db 应自动升级为加盐哈希
        fs.init_db()
        conn = sqlite3.connect(self.db_path)
        stored = conn.execute(
            "SELECT password FROM users WHERE email = 'legacy@home.com'"
        ).fetchone()[0]
        conn.close()
        self.assertTrue(fs.is_hashed_password(stored))
        self.assertNotEqual(stored, "plain_secret")

        # 用原密码可正常通过 API 鉴权，且仅返回授权设备
        code, body, _ = http_req(
            f"{self.web_base}/api/devices",
            headers={"Authorization": basic_auth_header("legacy@home.com", "plain_secret")},
        )
        self.assertEqual(code, 200)
        devs = json.loads(body.decode("utf-8"))
        self.assertEqual([d["uniqueId"] for d in devs], ["huawei01"])

    def test_single_port_and_legacy_port_gps_reporting(self):
        # 1) 单端口 8082 直接根路径上报（兼容现有未改版 App 填同隧道地址）
        code, body, _ = http_req(
            f"{self.web_base}/?id=huawei01&lat=31.2304&lon=121.4737&batt=88&speed=5.4"
        )
        self.assertEqual(code, 200)
        self.assertEqual(body, b"OK")

        # 2) 单端口 8082 /report POST 上报
        payload = urllib.parse.urlencode(
            {"id": "redmi01", "lat": "39.9042", "lon": "116.4074", "batt": "65"}
        ).encode("utf-8")
        code, _, _ = http_req(f"{self.web_base}/report", method="POST", data=payload)
        self.assertEqual(code, 200)

        # 3) 兼容旧版 5055 端口上报
        code, _, _ = http_req(
            f"{self.gps_base}/?id=vivo01&lat=22.5431&lon=114.0579&batt=92"
        )
        self.assertEqual(code, 200)

        # 4) 非法坐标应被拒绝
        code, _, _ = http_req(f"{self.web_base}/report?id=huawei01&lat=999&lon=121")
        self.assertEqual(code, 400)

        # 验证 /api/positions 返回 3 台设备的最新位置
        code, body, _ = http_req(f"{self.web_base}/api/positions", headers=self.admin_auth)
        self.assertEqual(code, 200)
        positions = json.loads(body.decode("utf-8"))
        self.assertEqual(len(positions), 3)

        # 验证 /api/reports/route 返回历史轨迹
        dev_id = positions[0]["deviceId"]
        code, body, _ = http_req(
            f"{self.web_base}/api/reports/route?deviceId={dev_id}&limit=10",
            headers=self.admin_auth,
        )
        self.assertEqual(code, 200)
        route = json.loads(body.decode("utf-8"))
        self.assertGreaterEqual(len(route), 1)

    def test_report_token_and_csrf_admin_actions(self):
        # 获取 CSRF token
        cfg = fs.get_runtime_settings()
        csrf = cfg["csrf_secret"]
        self.assertTrue(len(csrf) >= 16)

        # 未带 CSRF token 应返回 403
        code, _, _ = http_req_no_redirect(
            f"{self.web_base}/admin/settings/save",
            method="POST",
            headers=self.admin_auth,
            data=urllib.parse.urlencode({"report_token": "sec2026"}).encode("utf-8"),
        )
        self.assertEqual(code, 403)

        # 带正确 CSRF token 启用上报密钥并关闭未知设备自动注册
        form = urllib.parse.urlencode(
            {
                "csrf_token": csrf,
                "report_token": "sec2026",
                "online_timeout_min": "15",
                "max_positions_per_device": "1500",
            }
        ).encode("utf-8")
        code, _, _ = http_req_no_redirect(
            f"{self.web_base}/admin/settings/save",
            method="POST",
            headers=self.admin_auth,
            data=form,
        )
        self.assertEqual(code, 303)

        # 启用密钥后，无密钥上报被拒 401
        code, _, _ = http_req(
            f"{self.web_base}/report?id=huawei01&lat=31.2&lon=121.4&batt=70"
        )
        self.assertEqual(code, 401)

        # 通过 /r/<token>/?id=...（兼容未改版 App）上报成功
        code, _, _ = http_req(
            f"{self.web_base}/r/sec2026/?id=huawei01&lat=31.2&lon=121.4&batt=70"
        )
        self.assertEqual(code, 200)

        # 未知设备因 auto_register_devices=0 被拒 403
        code, _, _ = http_req(
            f"{self.web_base}/r/sec2026/?id=stranger99&lat=31.2&lon=121.4&batt=70"
        )
        self.assertEqual(code, 403)

    def test_admin_page_and_db_backup_download(self):
        code, body, _ = http_req(f"{self.web_base}/", headers=self.admin_auth)
        self.assertEqual(code, 200)
        page = body.decode("utf-8")
        self.assertIn("家庭定位手机服务端", page)
        self.assertIn("安全提醒", page)  # 仍使用 123456 弱密码提醒

        code, db_bytes, _ = http_req(f"{self.web_base}/admin/backup.db", headers=self.admin_auth)
        self.assertEqual(code, 200)
        self.assertTrue(db_bytes.startswith(b"SQLite format 3\x00"))

    def test_auth_rate_limiting(self):
        bad_auth = {"Authorization": basic_auth_header("admin@home.com", "wrongpwd")}
        for _ in range(fs.AUTH_FAIL_MAX_ATTEMPTS):
            code, _, _ = http_req(f"{self.web_base}/api/devices", headers=bad_auth)
            self.assertEqual(code, 401)
        # 达到阈值后返回 429
        code, _, _ = http_req(f"{self.web_base}/api/devices", headers=bad_auth)
        self.assertEqual(code, 429)

    def test_on_demand_locate_long_polling_and_isolation(self):
        # 创建一个只能看到 huawei01 和 redmi01 的普通成员账号（无权看 vivo01）
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO users (email, password, name, is_admin, allowed_unique_ids) VALUES (?, ?, ?, 0, ?)",
            ("partner@home.com", fs.hash_password("pass123"), "对象", '["huawei01", "redmi01"]'),
        )
        conn.commit()
        vivo_id = conn.execute("SELECT id FROM devices WHERE unique_id = 'vivo01'").fetchone()[0]
        huawei_id = conn.execute("SELECT id FROM devices WHERE unique_id = 'huawei01'").fetchone()[0]
        conn.close()

        partner_auth = {"Authorization": basic_auth_header("partner@home.com", "pass123")}

        # 1) 普通成员越权点名 vivo01 应被拒绝 403
        code, _, _ = http_req(
            f"{self.web_base}/api/commands/locate",
            method="POST",
            headers={**partner_auth, "Content-Type": "application/json"},
            data=json.dumps({"deviceId": vivo_id}).encode("utf-8"),
        )
        self.assertEqual(code, 403)

        # 2) 模拟 huawei01 在后台开启长轮询监听
        poller_result = {}

        def _poller():
            c, b, _ = http_req(
                f"{self.web_base}/api/device/command?id=huawei01&wait=8",
                headers=self.admin_auth,
            )
            poller_result["code"] = c
            poller_result["body"] = json.loads(b.decode("utf-8"))

        t = threading.Thread(target=_poller, daemon=True)
        t.start()

        # 等待 poller 注册上线
        for _ in range(30):
            if fs.is_command_listener_online("huawei01"):
                break
            threading.Event().wait(0.05)
        self.assertTrue(fs.is_command_listener_online("huawei01"))

        # 3) 对象点名 huawei01（授权范围内）
        code, body, _ = http_req(
            f"{self.web_base}/api/commands/locate",
            method="POST",
            headers={**partner_auth, "Content-Type": "application/json"},
            data=json.dumps({"deviceId": huawei_id}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        batch = json.loads(body.decode("utf-8"))
        self.assertTrue(batch["ok"])
        batch_id = batch["batchId"]
        self.assertEqual(batch["totalCount"], 1)

        # 长轮询应瞬间被唤醒并拿到 locate 指令
        t.join(timeout=3.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(poller_result["code"], 200)
        self.assertTrue(poller_result["body"]["hasCommand"])
        self.assertEqual(poller_result["body"]["action"], "locate")

        # 4) huawei01 收到指令后立刻上报新坐标，批次状态应自动变为 completed & done=True
        code, _, _ = http_req(
            f"{self.web_base}/report?id=huawei01&lat=30.6586&lon=104.0648&batt=91&speed=2.5"
        )
        self.assertEqual(code, 200)

        code, body, _ = http_req(
            f"{self.web_base}/api/commands/status?batchId={batch_id}",
            headers=partner_auth,
        )
        self.assertEqual(code, 200)
        st = json.loads(body.decode("utf-8"))
        self.assertTrue(st["done"])
        self.assertEqual(st["completedCount"], 1)
        self.assertEqual(st["targets"][0]["status"], "completed")

        # 5) 批量点名所有授权家人（自动排除自己 redmi01）
        code, body, _ = http_req(
            f"{self.web_base}/api/commands/locate",
            method="POST",
            headers={**partner_auth, "Content-Type": "application/json"},
            data=json.dumps({"all": True, "excludeUniqueId": "redmi01"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        all_res = json.loads(body.decode("utf-8"))
        self.assertEqual([x["uniqueId"] for x in all_res["targets"]], ["huawei01"])

    def test_app_update_publish_version_and_download(self):
        cfg = fs.get_runtime_settings()
        csrf = cfg["csrf_secret"]
        boundary = "----FamilyLocatorTestBoundary"
        fake_apk = b"PK\x03\x04FAKE_ANDROID_APK_CONTENT_1234567890"

        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"csrf_token\"\r\n\r\n{csrf}\r\n".encode("utf-8"),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"android_version_code\"\r\n\r\n4\r\n".encode("utf-8"),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"android_version_name\"\r\n\r\n2.4.0\r\n".encode("utf-8"),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"android_changelog\"\r\n\r\n测试在线更新\r\n".encode("utf-8"),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"harmony_version_name\"\r\n\r\n2.4.0\r\n".encode("utf-8"),
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"apk_file\"; filename=\"app-release.apk\"\r\n"
                f"Content-Type: application/vnd.android.package-archive\r\n\r\n"
            ).encode("utf-8")
            + fake_apk
            + b"\r\n",
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
        body_bytes = b"".join(parts)

        code, _, _ = http_req_no_redirect(
            f"{self.web_base}/admin/app/publish",
            method="POST",
            headers={
                **self.admin_auth,
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            data=body_bytes,
        )
        self.assertEqual(code, 303)

        # 查询版本接口
        code, body, _ = http_req(f"{self.web_base}/api/app/version", headers=self.admin_auth)
        self.assertEqual(code, 200)
        info = json.loads(body.decode("utf-8"))
        self.assertTrue(info["ok"])
        self.assertEqual(info["android"]["versionCode"], 4)
        self.assertEqual(info["android"]["versionName"], "2.4.0")
        self.assertTrue(info["android"]["hasLocalApk"])
        self.assertEqual(info["android"]["fileSize"], len(fake_apk))
        self.assertEqual(info["harmony"]["versionName"], "2.4.0")

        # 下载 APK 接口
        code, dl_bytes, _ = http_req(
            f"{self.web_base}/api/app/download/android.apk", headers=self.admin_auth
        )
        self.assertEqual(code, 200)
        self.assertEqual(dl_bytes, fake_apk)


if __name__ == "__main__":
    unittest.main(verbosity=2)
