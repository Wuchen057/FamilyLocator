package com.family.locator

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.location.Location
import android.location.LocationManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.SwitchCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import com.family.locator.data.AppConstants
import com.family.locator.data.AppUpdateInfo
import com.family.locator.data.FamilyMember
import com.family.locator.data.PrefsManager
import com.family.locator.data.TraccarClient
import com.family.locator.service.LocationTrackingService
import com.family.locator.service.TrackingState
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private lateinit var prefs: PrefsManager
    private val ioExecutor = Executors.newSingleThreadExecutor()
    private val mainHandler = Handler(Looper.getMainLooper())

    private lateinit var tabMapContainer: FrameLayout
    private lateinit var tabReportContainer: ScrollView
    private lateinit var tabSettingsContainer: ScrollView

    private lateinit var mapWebView: WebView
    private lateinit var topStatusDot: View
    private lateinit var tvSyncStatus: TextView
    private lateinit var btnMapProvider: TextView
    private lateinit var providerPickerOverlay: LinearLayout
    private lateinit var mapPickerGrid: LinearLayout
    private lateinit var settingsProviderGrid: LinearLayout
    private lateinit var memberCardsScroll: HorizontalScrollView
    private lateinit var memberCardsRow: LinearLayout
    private lateinit var locateAllBar: LinearLayout
    private lateinit var btnLocateAll: TextView
    private lateinit var tvLocateProgress: TextView
    private lateinit var emptyConfigBanner: LinearLayout
    private lateinit var tvBannerTitle: TextView
    private lateinit var tvBannerSub: TextView
    private lateinit var btnBannerAction: Button

    // Tab 2 views
    private lateinit var heroCard: LinearLayout
    private lateinit var tvReportStatus: TextView
    private lateinit var tvRunningBadge: TextView
    private lateinit var tvHeroBattery: TextView
    private lateinit var tvHeroTime: TextView
    private lateinit var tvHeroCount: TextView
    private lateinit var tvHeroCoords: TextView
    private lateinit var btnToggleTracking: Button
    private lateinit var switchAutoStart: SwitchCompat

    // Tab 3 views
    private lateinit var etWebUrl: EditText
    private lateinit var etEmail: EditText
    private lateinit var etPassword: EditText
    private lateinit var etGpsUrl: EditText
    private lateinit var etDeviceId: EditText
    private lateinit var etInterval: EditText
    private lateinit var tvSettingTip: TextView
    private lateinit var tvCurrentAppVersion: TextView
    private lateinit var btnCheckUpdate: Button
    private lateinit var progressUpdateApk: ProgressBar
    private lateinit var tvUpdateStatus: TextView

    // Nav labels
    private lateinit var navMapLabel: TextView
    private lateinit var navReportLabel: TextView
    private lateinit var navSettingsLabel: TextView

    private var currentTab = 0
    private var mapReady = false
    private var members: List<FamilyMember> = emptyList()
    private var selectedMemberId = -1
    private var isSyncing = false
    private var isLocatingAll = false
    private val locatingDeviceIds = HashSet<Int>()
    private var locatePollRunnable: Runnable? = null
    private var hideProgressRunnable: Runnable? = null
    private var isUpdatingApk = false
    private var pendingInstallApk: File? = null

    private val autoSyncRunnable = object : Runnable {
        override fun run() {
            if (prefs.hasValidApiConfig()) {
                syncMembers()
            }
            mainHandler.postDelayed(this, 15000L)
        }
    }

    private val permLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val fineGranted = results[Manifest.permission.ACCESS_FINE_LOCATION] == true ||
            results[Manifest.permission.ACCESS_COARSE_LOCATION] == true
        if (fineGranted) {
            if (!TrackingState.isRunning && PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
                LocationTrackingService.start(this)
                updateTrackingUi()
                Toast.makeText(this, "已获取定位权限，后台定位守护已自动开启", Toast.LENGTH_SHORT).show()
            } else {
                Toast.makeText(this, "已获取定位权限", Toast.LENGTH_SHORT).show()
            }
        } else {
            Toast.makeText(this, "需要定位权限才能向家人上报位置", Toast.LENGTH_LONG).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        prefs = PrefsManager(this)

        bindViews()
        setupWebView()
        setupListeners()
        loadFormFromPrefs()
        rebuildProviderGrids()
        updateTrackingUi()

        TrackingState.onUpdate = {
            mainHandler.post { updateTrackingUi() }
        }

        if (prefs.hasValidApiConfig()) {
            syncMembers()
        } else {
            tvSyncStatus.text = "请先在「设置」填写服务器与账号"
        }

        // 打开 App 后若已配置上报地址且启用了自动守护，即刻开启后台定位守护
        if (prefs.autoStartTracking && !TrackingState.isRunning && PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
            startTrackingWithPermCheck(silent = true)
        }
    }

    override fun onResume() {
        super.onResume()
        updateTrackingUi()
        mainHandler.removeCallbacks(autoSyncRunnable)
        mainHandler.post(autoSyncRunnable)
        val pending = pendingInstallApk
        if (pending != null && pending.exists() && canInstallApks()) {
            pendingInstallApk = null
            launchApkInstaller(pending)
        }
    }

    override fun onPause() {
        super.onPause()
        mainHandler.removeCallbacks(autoSyncRunnable)
    }

    override fun onDestroy() {
        TrackingState.onUpdate = null
        mainHandler.removeCallbacks(autoSyncRunnable)
        locatePollRunnable?.let { mainHandler.removeCallbacks(it) }
        hideProgressRunnable?.let { mainHandler.removeCallbacks(it) }
        ioExecutor.shutdownNow()
        super.onDestroy()
    }

    private fun bindViews() {
        tabMapContainer = findViewById(R.id.tabMapContainer)
        tabReportContainer = findViewById(R.id.tabReportContainer)
        tabSettingsContainer = findViewById(R.id.tabSettingsContainer)

        mapWebView = findViewById(R.id.mapWebView)
        topStatusDot = findViewById(R.id.topStatusDot)
        tvSyncStatus = findViewById(R.id.tvSyncStatus)
        btnMapProvider = findViewById(R.id.btnMapProvider)
        providerPickerOverlay = findViewById(R.id.providerPickerOverlay)
        mapPickerGrid = findViewById(R.id.mapPickerGrid)
        settingsProviderGrid = findViewById(R.id.settingsProviderGrid)
        memberCardsScroll = findViewById(R.id.memberCardsScroll)
        memberCardsRow = findViewById(R.id.memberCardsRow)
        locateAllBar = findViewById(R.id.locateAllBar)
        btnLocateAll = findViewById(R.id.btnLocateAll)
        tvLocateProgress = findViewById(R.id.tvLocateProgress)
        emptyConfigBanner = findViewById(R.id.emptyConfigBanner)
        tvBannerTitle = findViewById(R.id.tvBannerTitle)
        tvBannerSub = findViewById(R.id.tvBannerSub)
        btnBannerAction = findViewById(R.id.btnBannerAction)

        heroCard = findViewById(R.id.heroCard)
        tvReportStatus = findViewById(R.id.tvReportStatus)
        tvRunningBadge = findViewById(R.id.tvRunningBadge)
        tvHeroBattery = findViewById(R.id.tvHeroBattery)
        tvHeroTime = findViewById(R.id.tvHeroTime)
        tvHeroCount = findViewById(R.id.tvHeroCount)
        tvHeroCoords = findViewById(R.id.tvHeroCoords)
        btnToggleTracking = findViewById(R.id.btnToggleTracking)
        switchAutoStart = findViewById(R.id.switchAutoStart)
        switchAutoStart.isChecked = prefs.autoStartTracking

        etWebUrl = findViewById(R.id.etWebUrl)
        etEmail = findViewById(R.id.etEmail)
        etPassword = findViewById(R.id.etPassword)
        etGpsUrl = findViewById(R.id.etGpsUrl)
        etDeviceId = findViewById(R.id.etDeviceId)
        etInterval = findViewById(R.id.etInterval)
        tvSettingTip = findViewById(R.id.tvSettingTip)
        tvCurrentAppVersion = findViewById(R.id.tvCurrentAppVersion)
        btnCheckUpdate = findViewById(R.id.btnCheckUpdate)
        progressUpdateApk = findViewById(R.id.progressUpdateApk)
        tvUpdateStatus = findViewById(R.id.tvUpdateStatus)
        tvCurrentAppVersion.text = "当前版本：v${BuildConfig.VERSION_NAME} (Build ${BuildConfig.VERSION_CODE})"

        navMapLabel = findViewById(R.id.navMapLabel)
        navReportLabel = findViewById(R.id.navReportLabel)
        navSettingsLabel = findViewById(R.id.navSettingsLabel)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        mapWebView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            cacheMode = WebSettings.LOAD_DEFAULT
        }
        mapWebView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                mapReady = true
                runMapJs("window.setMapProvider('${prefs.mapProvider}')")
                pushMembersToMap()
            }
        }
        mapWebView.loadUrl("file:///android_asset/map.html")
    }

    private fun setupListeners() {
        findViewById<LinearLayout>(R.id.navMap).setOnClickListener { switchTab(0) }
        findViewById<LinearLayout>(R.id.navReport).setOnClickListener { switchTab(1) }
        findViewById<LinearLayout>(R.id.navSettings).setOnClickListener { switchTab(2) }

        btnMapProvider.setOnClickListener {
            providerPickerOverlay.visibility =
                if (providerPickerOverlay.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }
        findViewById<TextView>(R.id.btnClosePicker).setOnClickListener {
            providerPickerOverlay.visibility = View.GONE
        }
        findViewById<TextView>(R.id.btnZoomIn).setOnClickListener { runMapJs("window.zoomIn()") }
        findViewById<TextView>(R.id.btnZoomOut).setOnClickListener { runMapJs("window.zoomOut()") }
        findViewById<TextView>(R.id.btnFitAll).setOnClickListener {
            selectedMemberId = -1
            renderMemberCards()
            runMapJs("window.fitAllDevices()")
        }
        findViewById<TextView>(R.id.btnRefreshMap).setOnClickListener { syncMembers() }
        btnLocateAll.setOnClickListener { triggerLocateRequest(null) }

        btnBannerAction.setOnClickListener {
            if (prefs.hasValidApiConfig()) {
                syncMembers()
            } else {
                switchTab(2)
            }
        }

        btnToggleTracking.setOnClickListener {
            if (TrackingState.isRunning) {
                LocationTrackingService.stop(this)
            } else {
                startTrackingWithPermCheck()
            }
        }
        switchAutoStart.setOnCheckedChangeListener { _, isChecked ->
            prefs.autoStartTracking = isChecked
            if (isChecked && !TrackingState.isRunning && PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
                startTrackingWithPermCheck(silent = false)
            }
        }
        findViewById<Button>(R.id.btnReportOnce).setOnClickListener { reportOnceNow() }
        findViewById<Button>(R.id.btnBatteryIgnore).setOnClickListener { requestIgnoreBatteryOpt() }
        findViewById<Button>(R.id.btnOpenPermSettings).setOnClickListener { openAppPermissionSettings() }
        findViewById<Button>(R.id.btnSaveSettings).setOnClickListener { saveAndTestSettings() }
        btnCheckUpdate.setOnClickListener { checkAppUpdate() }
    }

    private fun switchTab(index: Int) {
        currentTab = index
        tabMapContainer.visibility = if (index == 0) View.VISIBLE else View.GONE
        tabReportContainer.visibility = if (index == 1) View.VISIBLE else View.GONE
        tabSettingsContainer.visibility = if (index == 2) View.VISIBLE else View.GONE

        navMapLabel.setTextColor(Color.parseColor(if (index == 0) "#0A59F7" else "#8A94A6"))
        navReportLabel.setTextColor(Color.parseColor(if (index == 1) "#0A59F7" else "#8A94A6"))
        navSettingsLabel.setTextColor(Color.parseColor(if (index == 2) "#0A59F7" else "#8A94A6"))

        if (index == 0) {
            providerPickerOverlay.visibility = View.GONE
            if (prefs.hasValidApiConfig()) syncMembers()
        }
    }

    private fun loadFormFromPrefs() {
        etWebUrl.setText(prefs.webUrl)
        etEmail.setText(prefs.loginEmail)
        etPassword.setText(prefs.loginPassword)
        etGpsUrl.setText(prefs.gpsUrl)
        etDeviceId.setText(prefs.deviceId)
        etInterval.setText(prefs.intervalSec.toString())
        btnMapProvider.text = "${AppConstants.providerShortName(prefs.mapProvider)} ▾"
    }

    private fun saveFormToPrefs() {
        prefs.webUrl = etWebUrl.text.toString()
        prefs.loginEmail = etEmail.text.toString()
        prefs.loginPassword = etPassword.text.toString()
        prefs.gpsUrl = etGpsUrl.text.toString()
        prefs.deviceId = etDeviceId.text.toString()
        prefs.intervalSec = etInterval.text.toString().toIntOrNull() ?: 60
        loadFormFromPrefs()
    }

    private fun saveAndTestSettings() {
        saveFormToPrefs()
        tvSettingTip.visibility = View.VISIBLE
        tvSettingTip.text = "正在验证账号权限并同步可见设备..."
        ioExecutor.execute {
            val res = TraccarClient.fetchAuthorizedMembers(
                prefs.webUrl,
                prefs.loginEmail,
                prefs.loginPassword
            )
            mainHandler.post {
                if (res.ok) {
                    members = res.members
                    tvSettingTip.text = "连接成功！当前账号有权查看 ${res.members.size} 台设备"
                    tvSyncStatus.text = "${res.members.size} 台可见 · 刚刚同步"
                    renderMemberCards()
                    pushMembersToMap()
                    if (prefs.autoStartTracking && !TrackingState.isRunning && PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
                        startTrackingWithPermCheck(silent = true)
                    }
                } else {
                    tvSettingTip.text = "配置已保存，但连接失败：${res.message}"
                }
            }
        }
    }

    private fun selectProvider(providerId: String) {
        prefs.mapProvider = providerId
        btnMapProvider.text = "${AppConstants.providerShortName(providerId)} ▾"
        providerPickerOverlay.visibility = View.GONE
        rebuildProviderGrids()
        runMapJs("window.setMapProvider('$providerId')")
    }

    private fun rebuildProviderGrids() {
        buildProviderGridInto(mapPickerGrid)
        buildProviderGridInto(settingsProviderGrid)
    }

    private fun buildProviderGridInto(container: LinearLayout) {
        container.removeAllViews()
        val rows = AppConstants.MAP_PROVIDERS.chunked(2)
        for ((rowIdx, rowItems) in rows.withIndex()) {
            val rowLayout = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply {
                    if (rowIdx > 0) topMargin = dp(8)
                }
            }
            for ((colIdx, item) in rowItems.withIndex()) {
                val selected = prefs.mapProvider == item.id
                val card = LinearLayout(this).apply {
                    orientation = LinearLayout.VERTICAL
                    setPadding(dp(11), dp(10), dp(11), dp(10))
                    background = GradientDrawable().apply {
                        cornerRadius = dp(12).toFloat()
                        setColor(Color.parseColor(if (selected) "#EFF6FF" else "#F8FAFC"))
                        setStroke(
                            dp(if (selected) 2 else 1),
                            Color.parseColor(if (selected) "#0A59F7" else "#E5E7EB")
                        )
                    }
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                        if (colIdx > 0) marginStart = dp(8)
                    }
                    setOnClickListener {
                        selectProvider(item.id)
                        Toast.makeText(this@MainActivity, "已切换为 ${item.title}", Toast.LENGTH_SHORT).show()
                    }
                }
                val titleRow = LinearLayout(this).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                }
                val tvTitle = TextView(this).apply {
                    text = item.title
                    textSize = 13f
                    setTextColor(Color.parseColor(if (selected) "#0A59F7" else "#1F2937"))
                    setTypeface(typeface, android.graphics.Typeface.BOLD)
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                }
                val tvTag = TextView(this).apply {
                    text = item.tag
                    textSize = 10f
                    setTextColor(Color.parseColor(if (item.tag == "高德") "#0A59F7" else "#E11D48"))
                    setPadding(dp(6), dp(2), dp(6), dp(2))
                    background = GradientDrawable().apply {
                        cornerRadius = dp(6).toFloat()
                        setColor(Color.parseColor(if (item.tag == "高德") "#DBEAFE" else "#FFE4E6"))
                    }
                }
                titleRow.addView(tvTitle)
                titleRow.addView(tvTag)

                val tvSub = TextView(this).apply {
                    text = item.subtitle
                    textSize = 11f
                    setTextColor(Color.parseColor("#6B7280"))
                    layoutParams = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT
                    ).apply { topMargin = dp(4) }
                }
                card.addView(titleRow)
                card.addView(tvSub)
                rowLayout.addView(card)
            }
            container.addView(rowLayout)
        }
    }

    private fun syncMembers() {
        if (isSyncing || !prefs.hasValidApiConfig()) return
        isSyncing = true
        ioExecutor.execute {
            val res = TraccarClient.fetchAuthorizedMembers(
                prefs.webUrl,
                prefs.loginEmail,
                prefs.loginPassword
            )
            mainHandler.post {
                isSyncing = false
                if (res.ok) {
                    members = res.members
                    val hhmm = SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date())
                    tvSyncStatus.text = "${res.members.size} 台可见 · $hhmm"
                    renderMemberCards()
                    pushMembersToMap()
                } else {
                    tvSyncStatus.text = res.message
                    renderMemberCards()
                }
            }
        }
    }

    private fun renderMemberCards() {
        if (members.isEmpty()) {
            locateAllBar.visibility = View.GONE
            memberCardsScroll.visibility = View.GONE
            emptyConfigBanner.visibility = View.VISIBLE
            if (prefs.hasValidApiConfig()) {
                tvBannerTitle.text = "暂未拉取到授权设备"
                tvBannerSub.text = "请点右侧刷新按钮，或确认管理员已为你分配可见设备"
                btnBannerAction.text = "重试"
            } else {
                tvBannerTitle.text = "连接家庭位置服务器"
                tvBannerSub.text = "在「设置」填入服务器地址与你的专属账号"
                btnBannerAction.text = "去设置"
            }
            return
        }

        emptyConfigBanner.visibility = View.GONE
        locateAllBar.visibility = View.VISIBLE
        memberCardsScroll.visibility = View.VISIBLE
        btnLocateAll.text = if (isLocatingAll) "📡 正在呼叫家人..." else "📡 实时获取家人位置"
        memberCardsRow.removeAllViews()

        for ((idx, m) in members.withIndex()) {
            val selected = selectedMemberId == m.id
            val isLocatingOne = locatingDeviceIds.contains(m.id)
            val card = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(12), dp(10), dp(12), dp(10))
                elevation = dp(4).toFloat()
                background = GradientDrawable().apply {
                    cornerRadius = dp(18).toFloat()
                    setColor(Color.parseColor("#FAFFFFFF"))
                    setStroke(
                        dp(if (selected) 2 else 1),
                        Color.parseColor(if (selected) "#0A59F7" else "#EAECEF")
                    )
                }
                layoutParams = LinearLayout.LayoutParams(dp(172), LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                    if (idx > 0) marginStart = dp(10)
                }
                setOnClickListener {
                    selectedMemberId = m.id
                    renderMemberCards()
                    runMapJs("window.focusDevice(${m.id})")
                }
            }

            val topRow = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val avatar = TextView(this).apply {
                text = m.name.take(1).ifEmpty { "?" }
                textSize = 15f
                gravity = Gravity.CENTER
                setTextColor(Color.WHITE)
                setTypeface(typeface, android.graphics.Typeface.BOLD)
                background = GradientDrawable().apply {
                    shape = GradientDrawable.OVAL
                    setColor(Color.parseColor(m.color))
                }
                layoutParams = LinearLayout.LayoutParams(dp(36), dp(36))
            }
            val infoCol = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginStart = dp(10)
                }
            }
            val tvName = TextView(this).apply {
                text = m.name
                textSize = 14f
                maxLines = 1
                setTextColor(Color.parseColor("#111827"))
                setTypeface(typeface, android.graphics.Typeface.BOLD)
            }
            val tvTime = TextView(this).apply {
                text = if (m.online) "在线 · ${m.timeText}" else m.timeText
                textSize = 11f
                setTextColor(Color.parseColor(if (m.online) "#059669" else "#6B7280"))
            }
            infoCol.addView(tvName)
            infoCol.addView(tvTime)
            topRow.addView(avatar)
            topRow.addView(infoCol)

            val bottomRow = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply { topMargin = dp(8) }
            }
            val isLowBatt = m.battery in 0..20
            val tvBatt = TextView(this).apply {
                text = if (m.battery >= 0) "电量 ${m.battery}%" else "电量 --"
                textSize = 11f
                setTextColor(Color.parseColor(if (isLowBatt) "#DC2626" else "#059669"))
                setPadding(dp(8), dp(2), dp(8), dp(2))
                background = GradientDrawable().apply {
                    cornerRadius = dp(10).toFloat()
                    setColor(Color.parseColor(if (isLowBatt) "#FEF2F2" else "#ECFDF5"))
                }
            }
            val tvSpeed = TextView(this).apply {
                text = if (m.speedKmh > 2.0) "${m.speedKmh.toInt()} km/h" else "静止"
                textSize = 11f
                gravity = Gravity.END
                setTextColor(Color.parseColor("#6B7280"))
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
            bottomRow.addView(tvBatt)
            bottomRow.addView(tvSpeed)

            val btnLocateOne = TextView(this).apply {
                text = if (isLocatingOne) "正在定位..." else "📍 立即定位"
                textSize = 11f
                gravity = Gravity.CENTER
                setTypeface(typeface, android.graphics.Typeface.BOLD)
                setTextColor(Color.parseColor(if (isLocatingOne) "#FFFFFF" else "#0A59F7"))
                setPadding(dp(8), dp(6), dp(8), dp(6))
                background = GradientDrawable().apply {
                    cornerRadius = dp(10).toFloat()
                    setColor(Color.parseColor(if (isLocatingOne) "#0A59F7" else "#EFF6FF"))
                }
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply { topMargin = dp(8) }
                setOnClickListener {
                    selectedMemberId = m.id
                    runMapJs("window.focusDevice(${m.id})")
                    triggerLocateRequest(m)
                }
            }

            card.addView(topRow)
            card.addView(bottomRow)
            card.addView(btnLocateOne)
            memberCardsRow.addView(card)
        }
    }

    private fun showLocateProgress(text: String, autoHideMs: Long = 0L) {
        hideProgressRunnable?.let { mainHandler.removeCallbacks(it) }
        tvLocateProgress.text = text
        tvLocateProgress.visibility = View.VISIBLE
        if (autoHideMs > 0L) {
            val r = Runnable { tvLocateProgress.visibility = View.GONE }
            hideProgressRunnable = r
            mainHandler.postDelayed(r, autoHideMs)
        }
    }

    private fun triggerLocateRequest(target: FamilyMember?) {
        if (!prefs.hasValidApiConfig()) {
            Toast.makeText(this, "请先在「设置」填写服务器与账号", Toast.LENGTH_SHORT).show()
            switchTab(2)
            return
        }
        locatePollRunnable?.let { mainHandler.removeCallbacks(it) }

        if (target == null) {
            isLocatingAll = true
            locatingDeviceIds.clear()
            members.filter { it.uniqueId != prefs.deviceId }.forEach { locatingDeviceIds.add(it.id) }
            showLocateProgress("正在向家人发送实时定位指令...")
        } else {
            locatingDeviceIds.add(target.id)
            showLocateProgress("正在呼叫 ${target.name} 实时定位...")
        }
        renderMemberCards()

        ioExecutor.execute {
            val res = TraccarClient.requestLocate(
                webUrl = prefs.webUrl,
                email = prefs.loginEmail,
                password = prefs.loginPassword,
                targetDeviceId = target?.id,
                excludeUniqueId = if (target == null) prefs.deviceId else null
            )
            mainHandler.post {
                if (!res.ok) {
                    isLocatingAll = false
                    locatingDeviceIds.clear()
                    renderMemberCards()
                    showLocateProgress(res.message, autoHideMs = 4500L)
                    Toast.makeText(this, res.message, Toast.LENGTH_SHORT).show()
                    return@post
                }

                locatingDeviceIds.clear()
                res.targets.filter { it.status != "completed" }.forEach { locatingDeviceIds.add(it.deviceId) }
                renderMemberCards()

                if (res.done && res.completedCount > 0) {
                    isLocatingAll = false
                    locatingDeviceIds.clear()
                    renderMemberCards()
                    syncMembers()
                    val msg = if (target != null) "${target.name} 位置已是最新！" else "已更新 ${res.completedCount} 台最新位置！"
                    showLocateProgress(msg, autoHideMs = 4000L)
                    return@post
                }

                val anyOffline = res.targets.any { !it.listenerOnline }
                val tip = if (target != null) {
                    if (anyOffline) "已发送，${target.name} 后台可能未开，等待中..." else "已呼叫 ${target.name}，等待实时回报..."
                } else {
                    "已呼叫 ${res.totalCount} 台设备，等待实时回报..."
                }
                showLocateProgress(tip)
                startLocateStatusPolling(
                    batchId = res.batchId,
                    targetName = target?.name,
                    focusDeviceId = target?.id,
                    lastCompleted = res.completedCount,
                    attempt = 0
                )
            }
        }
    }

    private fun startLocateStatusPolling(
        batchId: String,
        targetName: String?,
        focusDeviceId: Int?,
        lastCompleted: Int,
        attempt: Int
    ) {
        val runnable = Runnable {
            ioExecutor.execute {
                val st = TraccarClient.fetchLocateStatus(
                    prefs.webUrl,
                    prefs.loginEmail,
                    prefs.loginPassword,
                    batchId
                )
                mainHandler.post {
                    if (!st.ok) {
                        isLocatingAll = false
                        locatingDeviceIds.clear()
                        renderMemberCards()
                        showLocateProgress("查询定位进度失败", autoHideMs = 3500L)
                        return@post
                    }

                    var newCompleted = lastCompleted
                    if (st.completedCount > lastCompleted) {
                        newCompleted = st.completedCount
                        syncMembers()
                        if (focusDeviceId != null) {
                            runMapJs("window.focusDevice($focusDeviceId)")
                        }
                    }

                    locatingDeviceIds.clear()
                    st.targets.filter { it.status == "pending" || it.status == "delivered" }
                        .forEach { locatingDeviceIds.add(it.deviceId) }
                    renderMemberCards()

                    val reachedTimeout = attempt >= 11 // 12 * 1.5s = 18s
                    if (st.done || reachedTimeout) {
                        isLocatingAll = false
                        locatingDeviceIds.clear()
                        renderMemberCards()
                        syncMembers()
                        val msg = when {
                            st.completedCount >= st.totalCount && st.totalCount > 0 ->
                                if (targetName != null) "${targetName} 已更新实时位置！" else "全部 ${st.totalCount} 台已更新最新位置！"
                            st.completedCount > 0 ->
                                "已更新 ${st.completedCount}/${st.totalCount} 台（其余可能离线）"
                            else ->
                                if (targetName != null) "${targetName} 暂未响应（可能离线或未开守护）" else "暂未收到设备响应（可能离线或未开守护）"
                        }
                        showLocateProgress(msg, autoHideMs = 5000L)
                        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
                    } else {
                        val waitText = if (targetName != null) {
                            "等待 ${targetName} 回报坐标 (${(attempt + 1) * 15 / 10}s)..."
                        } else {
                            "已收到 ${st.completedCount}/${st.totalCount} 台，继续等待..."
                        }
                        showLocateProgress(waitText)
                        startLocateStatusPolling(batchId, targetName, focusDeviceId, newCompleted, attempt + 1)
                    }
                }
            }
        }
        locatePollRunnable = runnable
        mainHandler.postDelayed(runnable, 1500L)
    }

    private fun pushMembersToMap() {
        val rawJson = TraccarClient.membersToJson(members)
        val quoted = JSONObject.quote(rawJson)
        runMapJs("window.updateDevices($quoted)")
    }

    private fun runMapJs(script: String) {
        if (!mapReady) return
        mapWebView.evaluateJavascript(script, null)
    }

    private fun hasLocationPermission(): Boolean {
        return ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED
    }

    private fun startTrackingWithPermCheck(silent: Boolean = false) {
        if (!PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
            if (!silent) {
                Toast.makeText(this, "请先在「设置」填写 5055 上报地址", Toast.LENGTH_LONG).show()
                switchTab(2)
            }
            return
        }
        val missing = ArrayList<String>()
        if (!hasLocationPermission()) {
            missing.add(Manifest.permission.ACCESS_FINE_LOCATION)
            missing.add(Manifest.permission.ACCESS_COARSE_LOCATION)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            missing.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (missing.isNotEmpty()) {
            permLauncher.launch(missing.toTypedArray())
            return
        }
        LocationTrackingService.start(this)
        updateTrackingUi()
    }

    @SuppressLint("MissingPermission")
    private fun reportOnceNow() {
        if (!PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
            Toast.makeText(this, "请先在「设置」填写 5055 上报地址", Toast.LENGTH_LONG).show()
            switchTab(2)
            return
        }
        if (!hasLocationPermission()) {
            permLauncher.launch(
                arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
            )
            return
        }
        val lm = getSystemService(Context.LOCATION_SERVICE) as LocationManager
        val gps: Location? = runCatching { lm.getLastKnownLocation(LocationManager.GPS_PROVIDER) }.getOrNull()
        val net: Location? = runCatching { lm.getLastKnownLocation(LocationManager.NETWORK_PROVIDER) }.getOrNull()
        val loc = when {
            gps != null && net != null -> if (gps.time >= net.time) gps else net
            gps != null -> gps
            else -> net
        }
        if (loc == null) {
            Toast.makeText(this, "暂未获取到定位，请先点「开启后台定位守护」等待几秒", Toast.LENGTH_LONG).show()
            return
        }
        val batt = LocationTrackingService.readBatteryPercent(this)
        val speedKnots = if (loc.hasSpeed() && loc.speed > 0f) loc.speed * 1.943844 else 0.0
        TrackingState.statusText = "正在立即上报..."
        updateTrackingUi()
        ioExecutor.execute {
            val (ok, msg) = TraccarClient.reportLocation(prefs.gpsUrl, prefs.deviceId, loc.latitude, loc.longitude, batt, speedKnots)
            mainHandler.post {
                if (ok) {
                    TrackingState.lastLat = String.format(Locale.US, "%.6f", loc.latitude)
                    TrackingState.lastLon = String.format(Locale.US, "%.6f", loc.longitude)
                    TrackingState.lastBattery = batt
                    TrackingState.lastTime = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
                    TrackingState.sendCount += 1
                    TrackingState.statusText = "手动上报成功（共 ${TrackingState.sendCount} 次）"
                    if (prefs.hasValidApiConfig()) syncMembers()
                } else {
                    TrackingState.statusText = "手动上报失败：$msg"
                }
                updateTrackingUi()
            }
        }
    }

    @SuppressLint("BatteryLife")
    private fun requestIgnoreBatteryOpt() {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        if (pm.isIgnoringBatteryOptimizations(packageName)) {
            Toast.makeText(this, "已处于电池优化白名单，无需重复设置", Toast.LENGTH_SHORT).show()
            return
        }
        runCatching {
            val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:$packageName")
            }
            startActivity(intent)
        }.onFailure {
            openAppPermissionSettings()
        }
    }

    private fun openAppPermissionSettings() {
        val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
            data = Uri.parse("package:$packageName")
        }
        startActivity(intent)
    }

    private fun canInstallApks(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            packageManager.canRequestPackageInstalls()
        } else {
            true
        }
    }

    private fun checkAppUpdate() {
        if (isUpdatingApk) {
            Toast.makeText(this, "正在下载安装包，请稍候...", Toast.LENGTH_SHORT).show()
            return
        }
        saveFormToPrefs()
        if (!prefs.hasValidApiConfig()) {
            tvUpdateStatus.visibility = View.VISIBLE
            tvUpdateStatus.text = "请先填写并保存 8082 服务器地址和账号"
            return
        }
        btnCheckUpdate.isEnabled = false
        tvUpdateStatus.visibility = View.VISIBLE
        tvUpdateStatus.text = "正在从家庭服务器检查最新版本..."

        ioExecutor.execute {
            val info = TraccarClient.checkAndroidUpdate(
                prefs.webUrl,
                prefs.loginEmail,
                prefs.loginPassword
            )
            mainHandler.post {
                btnCheckUpdate.isEnabled = true
                if (!info.ok) {
                    tvUpdateStatus.text = info.message
                    return@post
                }
                if (info.versionCode <= 0) {
                    tvUpdateStatus.text = "管理员尚未在后台上传新版 APK"
                    return@post
                }
                if (info.versionCode <= BuildConfig.VERSION_CODE) {
                    tvUpdateStatus.text = "当前已是最新版本（v${BuildConfig.VERSION_NAME} / Build ${BuildConfig.VERSION_CODE}）"
                    Toast.makeText(this, "当前已是最新版本", Toast.LENGTH_SHORT).show()
                    return@post
                }
                if (info.downloadUrl.isBlank()) {
                    tvUpdateStatus.text = "发现新版本 v${info.versionName}，但后台尚未上传 APK 文件"
                    return@post
                }

                val sizeText = if (info.fileSize > 0) {
                    String.format(Locale.US, "%.2f MB", info.fileSize / (1024.0 * 1024.0))
                } else {
                    "未知大小"
                }
                val logText = info.changelog.ifBlank { "常规功能升级与稳定性优化" }
                tvUpdateStatus.text = "发现新版本 v${info.versionName} (Build ${info.versionCode}) · $sizeText"

                AlertDialog.Builder(this)
                    .setTitle("发现新版本 v${info.versionName}")
                    .setMessage("当前版本：v${BuildConfig.VERSION_NAME} (Build ${BuildConfig.VERSION_CODE})\n最新版本：v${info.versionName} (Build ${info.versionCode})\n安装包大小：$sizeText\n\n更新内容：\n$logText")
                    .setPositiveButton("立即下载更新") { _, _ ->
                        startApkDownload(info)
                    }
                    .setNegativeButton("稍后再说", null)
                    .show()
            }
        }
    }

    private fun startApkDownload(info: AppUpdateInfo) {
        isUpdatingApk = true
        btnCheckUpdate.isEnabled = false
        btnCheckUpdate.text = "下载中..."
        progressUpdateApk.visibility = View.VISIBLE
        progressUpdateApk.progress = 0
        tvUpdateStatus.visibility = View.VISIBLE
        tvUpdateStatus.text = "正在下载新版安装包..."

        val destFile = File(File(cacheDir, "updates"), "family-locator-update.apk")
        Thread({
            val (ok, msg) = TraccarClient.downloadApkWithProgress(
                downloadUrl = info.downloadUrl,
                email = prefs.loginEmail,
                password = prefs.loginPassword,
                needsAuth = info.needsAuth,
                destFile = destFile,
                expectedSha256 = info.sha256
            ) { downloaded, total ->
                mainHandler.post {
                    if (total > 0) {
                        val pct = ((downloaded * 100L) / total).toInt().coerceIn(0, 100)
                        progressUpdateApk.progress = pct
                        tvUpdateStatus.text = String.format(
                            Locale.US,
                            "正在下载：%d%% (%.1f / %.1f MB)",
                            pct,
                            downloaded / (1024.0 * 1024.0),
                            total / (1024.0 * 1024.0)
                        )
                    } else {
                        tvUpdateStatus.text = String.format(
                            Locale.US,
                            "正在下载：%.1f MB...",
                            downloaded / (1024.0 * 1024.0)
                        )
                    }
                }
            }
            mainHandler.post {
                isUpdatingApk = false
                btnCheckUpdate.isEnabled = true
                btnCheckUpdate.text = "检查更新"
                if (ok) {
                    progressUpdateApk.progress = 100
                    tvUpdateStatus.text = "下载完成，正在拉起系统安装界面..."
                    promptInstallApk(destFile)
                } else {
                    progressUpdateApk.visibility = View.GONE
                    tvUpdateStatus.text = "更新失败：$msg"
                    Toast.makeText(this, "下载失败：$msg", Toast.LENGTH_LONG).show()
                }
            }
        }, "FamilyApkDownloader").apply {
            isDaemon = true
            start()
        }
    }

    private fun promptInstallApk(apkFile: File) {
        if (!canInstallApks()) {
            pendingInstallApk = apkFile
            AlertDialog.Builder(this)
                .setTitle("需要允许安装应用权限")
                .setMessage("安卓系统首次应用内升级需要开启「允许安装未知应用」开关，开启后返回本页面将自动开始安装。")
                .setPositiveButton("去开启") { _, _ ->
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES).apply {
                            data = Uri.parse("package:$packageName")
                        }
                        startActivity(intent)
                    }
                }
                .setNegativeButton("取消", null)
                .show()
            return
        }
        launchApkInstaller(apkFile)
    }

    private fun launchApkInstaller(apkFile: File) {
        runCatching {
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", apkFile)
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(intent)
        }.onFailure { e ->
            tvUpdateStatus.text = "拉起安装器失败：${e.message}"
            Toast.makeText(this, "拉起安装器失败：${e.message}", Toast.LENGTH_LONG).show()
        }
    }

    private fun updateTrackingUi() {
        val running = TrackingState.isRunning
        topStatusDot.background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(Color.parseColor(if (running) "#10B981" else "#9CA3AF"))
        }
        heroCard.setBackgroundResource(if (running) R.drawable.bg_hero_active else R.drawable.bg_hero_idle)
        tvReportStatus.text = TrackingState.statusText
        tvRunningBadge.text = if (running) "守护中" else "已暂停"
        tvRunningBadge.setTextColor(Color.parseColor(if (running) "#065F46" else "#334155"))

        val batt = if (TrackingState.lastBattery > 0) TrackingState.lastBattery else LocationTrackingService.readBatteryPercent(this)
        tvHeroBattery.text = "$batt%"
        tvHeroTime.text = TrackingState.lastTime
        tvHeroCount.text = "${TrackingState.sendCount} 次"
        tvHeroCoords.text = "设备 ID：${prefs.deviceId}   |   坐标：${TrackingState.lastLat}, ${TrackingState.lastLon}"

        btnToggleTracking.text = if (running) "停止后台定位守护" else "开启后台定位守护"
        btnToggleTracking.backgroundTintList = android.content.res.ColorStateList.valueOf(
            Color.parseColor(if (running) "#EF4444" else "#0A59F7")
        )
    }

    private fun dp(value: Int): Int {
        return (value * resources.displayMetrics.density).toInt()
    }
}
