package com.family.locator.data

import android.content.Context
import android.content.SharedPreferences

data class MapProviderOption(
    val id: String,
    val title: String,
    val subtitle: String,
    val tag: String
)

data class FamilyMember(
    val id: Int,
    val uniqueId: String,
    val name: String,
    val online: Boolean,
    val commandOnline: Boolean = false,
    val lat: Double,
    val lon: Double,
    val battery: Int,
    val speedKmh: Double,
    val timeText: String,
    val color: String
)

object AppConstants {
    val MAP_PROVIDERS = listOf(
        MapProviderOption("amap_vec", "高德标准地图", "中文路网清晰，国内推荐", "高德"),
        MapProviderOption("amap_sat", "高德卫星地图", "高清航拍 + 路名叠加", "高德"),
        MapProviderOption("baidu_vec", "百度标准地图", "视网膜高清，地标丰富", "百度"),
        MapProviderOption("baidu_sat", "百度卫星地图", "卫星实景 + 道路标注", "百度")
    )

    val MEMBER_COLORS = listOf(
        "#0A59F7",
        "#FF5A5F",
        "#10B981",
        "#8B5CF6",
        "#F59E0B"
    )

    fun providerShortName(id: String): String {
        val found = MAP_PROVIDERS.firstOrNull { it.id == id }
        return (found?.title ?: "高德标准地图").replace("地图", "")
    }
}

class PrefsManager(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("family_locator_prefs", Context.MODE_PRIVATE)

    var webUrl: String
        get() = prefs.getString("webUrl", "") ?: ""
        set(value) = prefs.edit().putString("webUrl", normalizeUrl(value)).apply()

    var gpsUrl: String
        get() = prefs.getString("gpsUrl", "") ?: ""
        set(value) = prefs.edit().putString("gpsUrl", normalizeUrl(value)).apply()

    var loginEmail: String
        get() = prefs.getString("loginEmail", "") ?: ""
        set(value) = prefs.edit().putString("loginEmail", value.trim()).apply()

    var loginPassword: String
        get() = prefs.getString("loginPassword", "") ?: ""
        set(value) = prefs.edit().putString("loginPassword", value).apply()

    var deviceId: String
        get() = prefs.getString("deviceId", "redmi01") ?: "redmi01"
        set(value) = prefs.edit().putString("deviceId", value.trim().ifEmpty { "redmi01" }).apply()

    var intervalSec: Int
        get() = prefs.getInt("intervalSec", 60)
        set(value) = prefs.edit().putInt("intervalSec", value.coerceAtLeast(15)).apply()

    var mapProvider: String
        get() = prefs.getString("mapProvider", "amap_vec") ?: "amap_vec"
        set(value) = prefs.edit().putString("mapProvider", value).apply()

    var trackingEnabled: Boolean
        get() = prefs.getBoolean("trackingEnabled", false)
        set(value) = prefs.edit().putBoolean("trackingEnabled", value).apply()

    var autoStartTracking: Boolean
        get() = prefs.getBoolean("autoStartTracking", true)
        set(value) = prefs.edit().putBoolean("autoStartTracking", value).apply()

    fun hasValidApiConfig(): Boolean {
        return isValidHttpUrl(webUrl) && loginEmail.isNotBlank() && loginPassword.isNotEmpty()
    }

    companion object {
        fun normalizeUrl(raw: String): String {
            val trimmed = raw.trim().trimEnd('/')
            if (trimmed.isEmpty()) return ""
            if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) return trimmed
            return "http://$trimmed"
        }

        fun isValidHttpUrl(url: String): Boolean {
            return url.startsWith("http://") || url.startsWith("https://")
        }
    }
}
