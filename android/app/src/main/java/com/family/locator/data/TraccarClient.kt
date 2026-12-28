package com.family.locator.data

import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

data class FetchResult(
    val ok: Boolean,
    val members: List<FamilyMember>,
    val message: String
)

object TraccarClient {

    private fun httpGet(urlStr: String, authHeader: String? = null): Pair<Int, String> {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 10000
            readTimeout = 10000
            setRequestProperty("Accept", "application/json")
            if (authHeader != null) {
                setRequestProperty("Authorization", authHeader)
            }
        }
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
        battery: Int
    ): Pair<Boolean, String> {
        val base = PrefsManager.normalizeUrl(gpsUrl)
        if (!PrefsManager.isValidHttpUrl(base)) {
            return false to "请先填写 5055 上报地址"
        }
        return try {
            val encodedId = URLEncoder.encode(deviceId.trim(), "UTF-8")
            val url = "$base/?id=$encodedId&lat=$lat&lon=$lon&batt=$battery"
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
