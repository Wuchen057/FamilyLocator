package com.family.locator.service

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import com.family.locator.MainActivity
import com.family.locator.R
import com.family.locator.data.PrefsManager
import com.family.locator.data.TraccarClient
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

object TrackingState {
    @Volatile var isRunning: Boolean = false
    @Volatile var statusText: String = "未开启定位守护"
    @Volatile var lastLat: String = "--"
    @Volatile var lastLon: String = "--"
    @Volatile var lastBattery: Int = 0
    @Volatile var lastTime: String = "--"
    @Volatile var sendCount: Int = 0
    var onUpdate: (() -> Unit)? = null

    fun notifyChange() {
        onUpdate?.invoke()
    }
}

class LocationTrackingService : Service(), LocationListener {

    private lateinit var prefs: PrefsManager
    private lateinit var locationManager: LocationManager
    private val ioExecutor = Executors.newSingleThreadExecutor()
    private var lastReportEpochMs: Long = 0L

    override fun onCreate() {
        super.onCreate()
        prefs = PrefsManager(this)
        locationManager = getSystemService(Context.LOCATION_SERVICE) as LocationManager
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopTrackingAndSelf()
            return START_NOT_STICKY
        }

        val notification = buildNotification("后台定位守护中 · 等待首个定位")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }

        TrackingState.isRunning = true
        TrackingState.statusText = "后台守护已启动，正在获取定位..."
        prefs.trackingEnabled = true
        TrackingState.notifyChange()

        startLocationUpdates()
        return START_STICKY
    }

    @SuppressLint("MissingPermission")
    private fun startLocationUpdates() {
        try {
            locationManager.removeUpdates(this)
            val intervalMs = prefs.intervalSec.coerceAtLeast(15) * 1000L

            if (locationManager.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                locationManager.requestLocationUpdates(
                    LocationManager.GPS_PROVIDER,
                    intervalMs,
                    0f,
                    this,
                    Looper.getMainLooper()
                )
            }
            if (locationManager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                locationManager.requestLocationUpdates(
                    LocationManager.NETWORK_PROVIDER,
                    intervalMs,
                    0f,
                    this,
                    Looper.getMainLooper()
                )
            }

            // 尝试立即上报最近一次缓存定位，避免等待太久
            val lastBest = getBestLastKnownLocation()
            if (lastBest != null) {
                handleLocation(lastBest, force = true)
            }
        } catch (e: Exception) {
            TrackingState.statusText = "启动定位失败：${e.message}"
            TrackingState.notifyChange()
        }
    }

    @SuppressLint("MissingPermission")
    private fun getBestLastKnownLocation(): Location? {
        val gps = runCatching { locationManager.getLastKnownLocation(LocationManager.GPS_PROVIDER) }.getOrNull()
        val net = runCatching { locationManager.getLastKnownLocation(LocationManager.NETWORK_PROVIDER) }.getOrNull()
        return when {
            gps != null && net != null -> if (gps.time >= net.time) gps else net
            gps != null -> gps
            else -> net
        }
    }

    override fun onLocationChanged(location: Location) {
        handleLocation(location, force = false)
    }

    @Deprecated("Deprecated in Android Q")
    override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}

    override fun onProviderEnabled(provider: String) {}
    override fun onProviderDisabled(provider: String) {}

    private fun handleLocation(location: Location, force: Boolean) {
        val now = System.currentTimeMillis()
        val minGapMs = (prefs.intervalSec.coerceAtLeast(15) * 1000L) - 3000L
        if (!force && now - lastReportEpochMs < minGapMs) {
            return
        }
        lastReportEpochMs = now

        val lat = location.latitude
        val lon = location.longitude
        val battery = readBatteryPercent(this)
        val timeStr = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())

        TrackingState.lastLat = String.format(Locale.US, "%.6f", lat)
        TrackingState.lastLon = String.format(Locale.US, "%.6f", lon)
        TrackingState.lastBattery = battery

        ioExecutor.execute {
            val (ok, msg) = TraccarClient.reportLocation(
                prefs.gpsUrl,
                prefs.deviceId,
                lat,
                lon,
                battery
            )
            if (ok) {
                TrackingState.sendCount += 1
                TrackingState.lastTime = timeStr
                TrackingState.statusText = "后台守护中 · 已上报 ${TrackingState.sendCount} 次"
                updateNotification("家庭定位守护中 · 上次上报 $timeStr · 电量 $battery%")
            } else {
                TrackingState.statusText = "上报失败：$msg"
                updateNotification("上报异常($msg)，将自动重试")
            }
            TrackingState.notifyChange()
        }
    }

    private fun stopTrackingAndSelf() {
        runCatching { locationManager.removeUpdates(this) }
        TrackingState.isRunning = false
        TrackingState.statusText = "已停止定位守护"
        prefs.trackingEnabled = false
        TrackingState.notifyChange()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        runCatching { locationManager.removeUpdates(this) }
        ioExecutor.shutdownNow()
        TrackingState.isRunning = false
        TrackingState.notifyChange()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "家庭定位后台守护",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "保持应用在锁屏和后台时持续向家人同步位置"
                setShowBadge(false)
            }
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(content: String): Notification {
        val openIntent = Intent(this, MainActivity::class.java)
        val pending = PendingIntent.getActivity(
            this,
            0,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle("家庭定位")
            .setContentText(content)
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(pending)
            .build()
    }

    private fun updateNotification(content: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIFICATION_ID, buildNotification(content))
    }

    companion object {
        const val ACTION_START = "com.family.locator.ACTION_START"
        const val ACTION_STOP = "com.family.locator.ACTION_STOP"
        private const val CHANNEL_ID = "family_locator_tracking"
        private const val NOTIFICATION_ID = 1001

        fun readBatteryPercent(context: Context): Int {
            val bm = context.getSystemService(Context.BATTERY_SERVICE) as? BatteryManager
            val level = bm?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1
            return if (level in 0..100) level else 0
        }

        fun start(context: Context) {
            val intent = Intent(context, LocationTrackingService::class.java).apply {
                action = ACTION_START
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            val intent = Intent(context, LocationTrackingService::class.java).apply {
                action = ACTION_STOP
            }
            context.startService(intent)
        }
    }
}
