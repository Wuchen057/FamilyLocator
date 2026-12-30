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
import android.os.CancellationSignal
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import com.family.locator.MainActivity
import com.family.locator.R
import com.family.locator.data.PrefsManager
import com.family.locator.data.TraccarClient
import java.net.HttpURLConnection
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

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
    private val mainHandler = Handler(Looper.getMainLooper())
    private var lastReportEpochMs: Long = 0L

    private val pollActive = AtomicBoolean(false)
    private val activePollConn = AtomicReference<HttpURLConnection?>(null)
    private var commandPollThread: Thread? = null
    private val onDemandLocating = AtomicBoolean(false)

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
        startCommandPolling()
        return START_STICKY
    }

    private fun startCommandPolling() {
        if (!pollActive.compareAndSet(false, true)) {
            return
        }
        commandPollThread = Thread({
            while (pollActive.get()) {
                val webUrl = prefs.webUrl
                if (!PrefsManager.isValidHttpUrl(webUrl)) {
                    try {
                        Thread.sleep(5000L)
                    } catch (_: InterruptedException) {
                        break
                    }
                    continue
                }
                val cmd = TraccarClient.pollDeviceCommand(
                    webUrl = webUrl,
                    email = prefs.loginEmail,
                    password = prefs.loginPassword,
                    gpsUrl = prefs.gpsUrl,
                    deviceId = prefs.deviceId,
                    waitSec = 25,
                    connRef = activePollConn
                )
                if (!pollActive.get()) break

                if (cmd.hasCommand && cmd.action == "locate") {
                    val who = cmd.requestedBy.ifBlank { "家人" }
                    mainHandler.post { triggerOnDemandLocate(who) }
                } else if (cmd.error.isNotEmpty()) {
                    try {
                        Thread.sleep(5000L)
                    } catch (_: InterruptedException) {
                        break
                    }
                }
            }
        }, "FamilyCommandPoller").apply {
            isDaemon = true
            start()
        }
    }

    private fun stopCommandPolling() {
        pollActive.set(false)
        runCatching { activePollConn.getAndSet(null)?.disconnect() }
        runCatching { commandPollThread?.interrupt() }
        commandPollThread = null
    }

    @SuppressLint("MissingPermission")
    private fun triggerOnDemandLocate(requestedBy: String) {
        if (!onDemandLocating.compareAndSet(false, true)) {
            return
        }
        TrackingState.statusText = "收到 $requestedBy 的实时定位请求，正在定位..."
        TrackingState.notifyChange()
        updateNotification("收到 $requestedBy 定位请求，正在获取实时位置...")

        val reported = AtomicBoolean(false)
        val signals = ArrayList<CancellationSignal>()
        var tempListener: LocationListener? = null

        fun finishWithLocation(loc: Location?, label: String) {
            if (!reported.compareAndSet(false, true)) return
            signals.forEach { runCatching { it.cancel() } }
            tempListener?.let { runCatching { locationManager.removeUpdates(it) } }
            onDemandLocating.set(false)

            val target = loc ?: getBestLastKnownLocation()
            if (target != null) {
                handleLocation(target, force = true, customPrefix = "已响应 $label 实时定位")
            } else {
                TrackingState.statusText = "实时定位未获取到坐标，等待下一次信号"
                TrackingState.notifyChange()
            }
        }

        // 6 秒兜底，确保室内搜星慢时也能快速回传网络/缓存定位
        val fallbackRunnable = Runnable {
            finishWithLocation(getBestLastKnownLocation(), requestedBy)
        }
        mainHandler.postDelayed(fallbackRunnable, 6000L)

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val providers = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
                    .filter { runCatching { locationManager.isProviderEnabled(it) }.getOrDefault(false) }

                if (providers.isEmpty()) {
                    mainHandler.removeCallbacks(fallbackRunnable)
                    finishWithLocation(getBestLastKnownLocation(), requestedBy)
                    return
                }
                for (provider in providers) {
                    val cs = CancellationSignal()
                    signals.add(cs)
                    runCatching {
                        locationManager.getCurrentLocation(
                            provider,
                            cs,
                            mainExecutor
                        ) { loc ->
                            if (loc != null && !reported.get()) {
                                mainHandler.removeCallbacks(fallbackRunnable)
                                finishWithLocation(loc, requestedBy)
                            }
                        }
                    }
                }
            } else {
                val listener = object : LocationListener {
                    override fun onLocationChanged(location: Location) {
                        mainHandler.removeCallbacks(fallbackRunnable)
                        finishWithLocation(location, requestedBy)
                    }

                    @Deprecated("Deprecated in Android Q")
                    override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
                    override fun onProviderEnabled(provider: String) {}
                    override fun onProviderDisabled(provider: String) {}
                }
                tempListener = listener
                if (runCatching { locationManager.isProviderEnabled(LocationManager.NETWORK_PROVIDER) }.getOrDefault(false)) {
                    locationManager.requestLocationUpdates(
                        LocationManager.NETWORK_PROVIDER, 0L, 0f, listener, Looper.getMainLooper()
                    )
                }
                if (runCatching { locationManager.isProviderEnabled(LocationManager.GPS_PROVIDER) }.getOrDefault(false)) {
                    locationManager.requestLocationUpdates(
                        LocationManager.GPS_PROVIDER, 0L, 0f, listener, Looper.getMainLooper()
                    )
                }
            }
        } catch (_: Exception) {
            mainHandler.removeCallbacks(fallbackRunnable)
            finishWithLocation(getBestLastKnownLocation(), requestedBy)
        }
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

    private fun handleLocation(location: Location, force: Boolean, customPrefix: String? = null) {
        val now = System.currentTimeMillis()
        val minGapMs = (prefs.intervalSec.coerceAtLeast(15) * 1000L) - 3000L
        if (!force && now - lastReportEpochMs < minGapMs) {
            return
        }
        lastReportEpochMs = now

        val lat = location.latitude
        val lon = location.longitude
        val speedKnots = if (location.hasSpeed() && location.speed > 0f) location.speed * 1.943844 else 0.0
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
                battery,
                speedKnots
            )
            if (ok) {
                TrackingState.sendCount += 1
                TrackingState.lastTime = timeStr
                TrackingState.statusText = if (customPrefix != null) {
                    "$customPrefix · $timeStr（共 ${TrackingState.sendCount} 次）"
                } else {
                    "后台守护中 · 已上报 ${TrackingState.sendCount} 次"
                }
                updateNotification("家庭定位守护中 · 上次上报 $timeStr · 电量 $battery%")
            } else {
                TrackingState.statusText = "上报失败：$msg"
                updateNotification("上报异常($msg)，将自动重试")
            }
            TrackingState.notifyChange()
        }
    }

    private fun stopTrackingAndSelf() {
        stopCommandPolling()
        runCatching { locationManager.removeUpdates(this) }
        TrackingState.isRunning = false
        TrackingState.statusText = "已停止定位守护"
        prefs.trackingEnabled = false
        TrackingState.notifyChange()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        stopCommandPolling()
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
