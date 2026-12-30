package com.family.locator.data

import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.File
import java.io.FileOutputStream
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.atomic.AtomicReference

data class FetchResult(
    val ok: Boolean,
    val members: List<FamilyMember>,
    val message: String
)

data class LocateTargetStatus(
    val deviceId: Int,
    val uniqueId: String,
    val name: String,
    val status: String,
    val listenerOnline: Boolean
)

data class LocateBatchResult(
    val ok: Boolean,
    val batchId: String = "",
    val done: Boolean = true,
    val completedCount: Int = 0,
    val totalCount: Int = 0,
    val targets: List<LocateTargetStatus> = emptyList(),
    val message: String = ""
)

data class DeviceCommandResult(
    val hasCommand: Boolean,
    val action: String = "",
    val requestId: String = "",
    val requestedBy: String = "",
    val error: String = ""
)

data class AppUpdateInfo(
    val ok: Boolean,
    val versionCode: Int = 0,
    val versionName: String = "",
    val changelog: String = "",
    val downloadUrl: String = "",
    val needsAuth: Boolean = false,
    val fileSize: Long = 0L,
    val sha256: String = "",
    val message: String = ""
)

object TraccarClient {

    private fun buildBasicAuth(email: String, password: String): String {
        val token = Base64.encodeToString(
            "${email.trim()}:$password".toByteArray(Charsets.UTF_8),
            Base64.NO_WRAP
        )
        return "Basic $token"
    }

    private fun extractTokenFromGpsUrl(gpsUrl: String): String {
        val clean = gpsUrl.trim().trimEnd('/')
        val idx = clean.indexOf("/r/")
        if (idx >= 0) {
            val part = clean.substring(idx + 3)
            if (part.isNotEmpty() && !part.contains("/")) {
                return part
            }
        }
        return ""
    }

    private fun httpGet(
        urlStr: String,
        authHeader: String? = null,
        readTimeoutMs: Int = 10000,
        connRef: AtomicReference<HttpURLConnection?>? = null
    ): Pair<Int, String> {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 10000
            readTimeout = readTimeoutMs
            setRequestProperty("Accept", "application/json")
            if (authHeader != null) {
                setRequestProperty("Authorization", authHeader)
            }
        }
        connRef?.set(conn)
        return try {
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = if (stream != null) {
                BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use { it.readText() }
            } else {
                ""
            }
            code to body
        } finally {
            connRef?.compareAndSet(conn, null)
            conn.disconnect()
        }
    }

    private fun httpPostJson(
        urlStr: String,
        jsonBody: String,
        authHeader: String? = null
    ): Pair<Int, String> {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 10000
            readTimeout = 10000
            doOutput = true
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
            if (authHeader != null) {
                setRequestProperty("Authorization", authHeader)
            }
        }
        return try {
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use {
                it.write(jsonBody)
                it.flush()
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = if (stream != null) {
                BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use { it.readText() }
            } else {
                ""
            }
            code to body
        } finally {
            conn.disconnect()
        }
    }

    /**
     * 通过 Traccar REST API 拉取当前登录账号“有权查看”的家人设备及最新坐标。
     * 权限隔离由 Traccar 服务端按账号自动控制：
     * 例如对象账号只关联了【我】和【对象】，则服务器只会返回这两台设备，绝不下发妈妈的位置。
     */
    fun fetchAuthorizedMembers(webUrl: String, email: String, password: String): FetchResult {
        val base = PrefsManager.normalizeUrl(webUrl)
        if (!PrefsManager.isValidHttpUrl(base)) {
            return FetchResult(false, emptyList(), "请先填写 8082 服务器地址")
        }
        if (email.isBlank() || password.isEmpty()) {
            return FetchResult(false, emptyList(), "请先填写专属账号和密码")
        }
        return try {
            val token = Base64.encodeToString(
                "${email.trim()}:$password".toByteArray(Charsets.UTF_8),
                Base64.NO_WRAP
            )
            val auth = "Basic $token"

            val (devCode, devBody) = httpGet("$base/api/devices", auth)
            if (devCode == 401) {
                return FetchResult(false, emptyList(), "账号或密码错误（401）")
            }
            if (devCode != 200) {
                return FetchResult(false, emptyList(), "服务器返回 HTTP $devCode")
            }

            val (posCode, posBody) = httpGet("$base/api/positions", auth)
            if (posCode != 200) {
                return FetchResult(false, emptyList(), "拉取坐标失败 HTTP $posCode")
            }

            val devicesArr = JSONArray(devBody)
            val positionsArr = JSONArray(posBody)
            val posMap = HashMap<Int, JSONObject>()
            for (i in 0 until positionsArr.length()) {
                val pos = positionsArr.getJSONObject(i)
                posMap[pos.optInt("deviceId", -1)] = pos
            }

            val members = ArrayList<FamilyMember>()
            for (i in 0 until devicesArr.length()) {
                val dev = devicesArr.getJSONObject(i)
                val id = dev.optInt("id", i)
                val pos = posMap[id]
                val attrs = pos?.optJSONObject("attributes")
                val batt = if (attrs != null && attrs.has("batteryLevel")) {
                    attrs.optDouble("batteryLevel", -1.0).toInt()
                } else {
                    -1
                }
                val speedKnots = pos?.optDouble("speed", 0.0) ?: 0.0
                val timeIso = pos?.optString("fixTime").takeIf { !it.isNullOrBlank() }
                    ?: pos?.optString("deviceTime").takeIf { !it.isNullOrBlank() }
                    ?: dev.optString("lastUpdate", "")

                members.add(
                    FamilyMember(
                        id = id,
                        uniqueId = dev.optString("uniqueId", ""),
                        name = dev.optString("name", "未命名设备"),
                        online = dev.optString("status", "") == "online",
                        commandOnline = dev.optBoolean("commandOnline", false),
                        lat = pos?.optDouble("latitude", 0.0) ?: 0.0,
                        lon = pos?.optDouble("longitude", 0.0) ?: 0.0,
                        battery = batt,
                        speedKmh = speedKnots * 1.852,
                        timeText = formatRelativeTime(timeIso),
                        color = AppConstants.MEMBER_COLORS[i % AppConstants.MEMBER_COLORS.size]
                    )
                )
            }
            FetchResult(true, members, "已同步 ${members.size} 台可见设备")
        } catch (e: Exception) {
            FetchResult(false, emptyList(), e.message ?: "网络连接失败")
        }
    }

    fun reportLocation(
        gpsUrl: String,
        deviceId: String,
        lat: Double,
        lon: Double,
        battery: Int,
        speedKnots: Double = 0.0
    ): Pair<Boolean, String> {
        val base = PrefsManager.normalizeUrl(gpsUrl)
        if (!PrefsManager.isValidHttpUrl(base)) {
            return false to "请先填写 5055 上报地址"
        }
        return try {
            val encodedId = URLEncoder.encode(deviceId.trim(), "UTF-8")
            val speedStr = String.format(Locale.US, "%.2f", speedKnots.coerceAtLeast(0.0))
            val url = "$base/?id=$encodedId&lat=$lat&lon=$lon&batt=$battery&speed=$speedStr"
            val (code, _) = httpGet(url)
            if (code == 200) {
                true to "OK"
            } else {
                false to "HTTP $code"
            }
        } catch (e: Exception) {
            false to (e.message ?: "上报网络异常")
        }
    }

    private fun parseLocateBatch(body: String): LocateBatchResult {
        val obj = JSONObject(body)
        val ok = obj.optBoolean("ok", false)
        val arr = obj.optJSONArray("targets")
        val targets = ArrayList<LocateTargetStatus>()
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val t = arr.getJSONObject(i)
                targets.add(
                    LocateTargetStatus(
                        deviceId = t.optInt("deviceId", -1),
                        uniqueId = t.optString("uniqueId", ""),
                        name = t.optString("name", ""),
                        status = t.optString("status", "pending"),
                        listenerOnline = t.optBoolean("listenerOnline", false)
                    )
                )
            }
        }
        return LocateBatchResult(
            ok = ok,
            batchId = obj.optString("batchId", ""),
            done = obj.optBoolean("done", false),
            completedCount = obj.optInt("completedCount", 0),
            totalCount = obj.optInt("totalCount", targets.size),
            targets = targets,
            message = obj.optString("message", "")
        )
    }

    /**
     * 主动向指定家人（或全部已授权家人）发起实时定位点名请求
     */
    fun requestLocate(
        webUrl: String,
        email: String,
        password: String,
        targetDeviceId: Int? = null,
        excludeUniqueId: String? = null
    ): LocateBatchResult {
        val base = PrefsManager.normalizeUrl(webUrl)
        if (!PrefsManager.isValidHttpUrl(base) || email.isBlank() || password.isEmpty()) {
            return LocateBatchResult(ok = false, message = "请先在「设置」配置服务器与账号")
        }
        return try {
            val req = JSONObject()
            if (targetDeviceId != null && targetDeviceId >= 0) {
                req.put("deviceId", targetDeviceId)
            } else {
                req.put("all", true)
                if (!excludeUniqueId.isNullOrBlank()) {
                    req.put("excludeUniqueId", excludeUniqueId.trim())
                }
            }
            val auth = buildBasicAuth(email, password)
            val (code, body) = httpPostJson("$base/api/commands/locate", req.toString(), auth)
            if (code == 200) {
                parseLocateBatch(body)
            } else if (code == 404) {
                LocateBatchResult(ok = false, message = "服务端版本较旧，请先更新小米9服务端")
            } else if (code == 403) {
                LocateBatchResult(ok = false, message = "无权向该设备发起定位请求")
            } else {
                val errMsg = runCatching { JSONObject(body).optString("message") }.getOrNull()
                LocateBatchResult(ok = false, message = errMsg?.takeIf { it.isNotBlank() } ?: "请求失败 HTTP $code")
            }
        } catch (e: Exception) {
            LocateBatchResult(ok = false, message = e.message ?: "网络连接失败")
        }
    }

    fun fetchLocateStatus(
        webUrl: String,
        email: String,
        password: String,
        batchId: String
    ): LocateBatchResult {
        val base = PrefsManager.normalizeUrl(webUrl)
        if (!PrefsManager.isValidHttpUrl(base) || batchId.isBlank()) {
            return LocateBatchResult(ok = false, message = "无效的批次")
        }
        return try {
            val auth = buildBasicAuth(email, password)
            val encoded = URLEncoder.encode(batchId, "UTF-8")
            val (code, body) = httpGet("$base/api/commands/status?batchId=$encoded", auth)
            if (code == 200) {
                parseLocateBatch(body)
            } else {
                LocateBatchResult(ok = false, message = "HTTP $code")
            }
        } catch (e: Exception) {
            LocateBatchResult(ok = false, message = e.message ?: "网络异常")
        }
    }

    /**
     * 被守护设备后台长轮询拉取实时定位指令（挂起最多 waitSec 秒，有指令瞬间返回）
     */
    fun pollDeviceCommand(
        webUrl: String,
        email: String,
        password: String,
        gpsUrl: String,
        deviceId: String,
        waitSec: Int = 25,
        connRef: AtomicReference<HttpURLConnection?>? = null
    ): DeviceCommandResult {
        val base = PrefsManager.normalizeUrl(webUrl)
        if (!PrefsManager.isValidHttpUrl(base) || deviceId.isBlank()) {
            return DeviceCommandResult(hasCommand = false, error = "未配置服务器地址")
        }
        return try {
            val encodedId = URLEncoder.encode(deviceId.trim(), "UTF-8")
            val token = extractTokenFromGpsUrl(gpsUrl)
            val tokenQuery = if (token.isNotEmpty()) "&token=${URLEncoder.encode(token, "UTF-8")}" else ""
            val url = "$base/api/device/command?id=$encodedId&wait=$waitSec$tokenQuery"
            val auth = if (email.isNotBlank() && password.isNotEmpty()) buildBasicAuth(email, password) else null
            val (code, body) = httpGet(
                urlStr = url,
                authHeader = auth,
                readTimeoutMs = (waitSec + 12) * 1000,
                connRef = connRef
            )
            if (code == 200 && body.isNotBlank()) {
                val obj = JSONObject(body)
                DeviceCommandResult(
                    hasCommand = obj.optBoolean("hasCommand", false),
                    action = obj.optString("action", ""),
                    requestId = obj.optString("requestId", ""),
                    requestedBy = obj.optString("requestedBy", "")
                )
            } else {
                DeviceCommandResult(hasCommand = false, error = "HTTP $code")
            }
        } catch (e: Exception) {
            DeviceCommandResult(hasCommand = false, error = e.message ?: "poll error")
        }
    }

    /**
     * 检查小米 9 服务端发布的最新安卓 App 版本信息
     */
    fun checkAndroidUpdate(
        webUrl: String,
        email: String,
        password: String
    ): AppUpdateInfo {
        val base = PrefsManager.normalizeUrl(webUrl)
        if (!PrefsManager.isValidHttpUrl(base) || email.isBlank() || password.isEmpty()) {
            return AppUpdateInfo(ok = false, message = "请先填写并保存服务器与账号")
        }
        return try {
            val auth = buildBasicAuth(email, password)
            val (code, body) = httpGet("$base/api/app/version", auth)
            if (code == 404) {
                return AppUpdateInfo(ok = false, message = "服务端尚未升级到 v2.3.0，请先更新小米9服务端")
            }
            if (code == 401) {
                return AppUpdateInfo(ok = false, message = "账号或密码错误（401）")
            }
            if (code != 200) {
                return AppUpdateInfo(ok = false, message = "检查更新失败 HTTP $code")
            }
            val root = JSONObject(body)
            val androidObj = root.optJSONObject("android")
                ?: return AppUpdateInfo(ok = false, message = "服务端尚未配置安卓版本信息")
            val vcode = androidObj.optInt("versionCode", 0)
            val vname = androidObj.optString("versionName", "")
            val changelog = androidObj.optString("changelog", "")
            val hasLocal = androidObj.optBoolean("hasLocalApk", false)
            val dlPath = androidObj.optString("downloadPath", "")
            val extUrl = androidObj.optString("downloadUrl", "").trim()
            val fileSize = androidObj.optLong("fileSize", 0L)
            val sha256 = androidObj.optString("sha256", "")

            val finalUrl: String
            val needsAuth: Boolean
            if (hasLocal && dlPath.isNotBlank()) {
                finalUrl = "$base$dlPath"
                needsAuth = true
            } else if (extUrl.isNotBlank()) {
                finalUrl = extUrl
                needsAuth = false
            } else {
                finalUrl = ""
                needsAuth = false
            }

            AppUpdateInfo(
                ok = true,
                versionCode = vcode,
                versionName = vname,
                changelog = changelog,
                downloadUrl = finalUrl,
                needsAuth = needsAuth,
                fileSize = fileSize,
                sha256 = sha256
            )
        } catch (e: Exception) {
            AppUpdateInfo(ok = false, message = e.message ?: "网络连接失败")
        }
    }

    /**
     * 流式下载 APK 文件并校验可选 SHA-256，实时回调下载进度
     */
    fun downloadApkWithProgress(
        downloadUrl: String,
        email: String,
        password: String,
        needsAuth: Boolean,
        destFile: File,
        expectedSha256: String = "",
        onProgress: (downloaded: Long, total: Long) -> Unit
    ): Pair<Boolean, String> {
        val tmpFile = File(destFile.parentFile, destFile.name + ".tmp")
        var conn: HttpURLConnection? = null
        return try {
            destFile.parentFile?.mkdirs()
            if (tmpFile.exists()) tmpFile.delete()

            conn = (URL(downloadUrl).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 15000
                readTimeout = 30000
                instanceFollowRedirects = true
                if (needsAuth && email.isNotBlank() && password.isNotEmpty()) {
                    setRequestProperty("Authorization", buildBasicAuth(email, password))
                }
            }
            val code = conn.responseCode
            if (code !in 200..299) {
                return false to "下载失败 HTTP $code"
            }

            val total = conn.contentLengthLong
            val digest = MessageDigest.getInstance("SHA-256")
            var downloaded = 0L
            var lastEmitMs = 0L

            conn.inputStream.use { input ->
                FileOutputStream(tmpFile).use { output ->
                    val buf = ByteArray(32 * 1024)
                    while (true) {
                        val read = input.read(buf)
                        if (read <= 0) break
                        output.write(buf, 0, read)
                        digest.update(buf, 0, read)
                        downloaded += read
                        val now = System.currentTimeMillis()
                        if (now - lastEmitMs >= 150L || (total > 0 && downloaded >= total)) {
                            lastEmitMs = now
                            onProgress(downloaded, total)
                        }
                    }
                    output.flush()
                }
            }

            if (downloaded < 1024) {
                tmpFile.delete()
                return false to "下载的文件异常过小"
            }

            if (expectedSha256.isNotBlank()) {
                val actualHex = digest.digest().joinToString("") { "%02x".format(it) }
                if (!actualHex.equals(expectedSha256.trim(), ignoreCase = true)) {
                    tmpFile.delete()
                    return false to "安装包 SHA-256 校验失败，请重试"
                }
            }

            if (destFile.exists()) destFile.delete()
            if (!tmpFile.renameTo(destFile)) {
                tmpFile.copyTo(destFile, overwrite = true)
                tmpFile.delete()
            }
            true to "下载完成"
        } catch (e: Exception) {
            runCatching { tmpFile.delete() }
            false to (e.message ?: "下载异常")
        } finally {
            conn?.disconnect()
        }
    }

    fun membersToJson(members: List<FamilyMember>): String {
        val arr = JSONArray()
        for (m in members) {
            val obj = JSONObject()
            obj.put("id", m.id)
            obj.put("uniqueId", m.uniqueId)
            obj.put("name", m.name)
            obj.put("online", m.online)
            obj.put("lat", m.lat)
            obj.put("lon", m.lon)
            obj.put("battery", m.battery)
            obj.put("speedKmh", m.speedKmh)
            obj.put("timeText", m.timeText)
            obj.put("color", m.color)
            arr.put(obj)
        }
        return arr.toString()
    }

    private fun formatRelativeTime(isoStr: String?): String {
        if (isoStr.isNullOrBlank()) return "暂无记录"
        val ts = parseIsoTimestamp(isoStr) ?: return "刚刚"
        val diffSec = ((System.currentTimeMillis() - ts) / 1000L).coerceAtLeast(0L)
        return when {
            diffSec < 60 -> "刚刚"
            diffSec < 3600 -> "${diffSec / 60}分钟前"
            diffSec < 86400 -> "${diffSec / 3600}小时前"
            else -> "${diffSec / 86400}天前"
        }
    }

    private fun parseIsoTimestamp(iso: String): Long? {
        val normalized = iso.replace(Regex("\\.\\d+"), "")
        val patterns = listOf(
            "yyyy-MM-dd'T'HH:mm:ssXXX",
            "yyyy-MM-dd'T'HH:mm:ss'Z'",
            "yyyy-MM-dd'T'HH:mm:ssZ"
        )
        for (p in patterns) {
            try {
                val sdf = SimpleDateFormat(p, Locale.US).apply {
                    timeZone = TimeZone.getTimeZone("UTC")
                }
                val date = sdf.parse(normalized)
                if (date != null) return date.time
            } catch (_: Exception) {
            }
        }
        return null
    }
}
