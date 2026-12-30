# FamilyLocator（跨品牌家庭守护定位系统）

一套同时支持 **华为鸿蒙（HarmonyOS NEXT / 鸿蒙 5/6/7）** 与 **安卓（红米 HyperOS / vivo OriginOS 等）** 的私有家庭位置共享系统，内置专为**闲置安卓手机（如小米 9 + Termux）**打造的 24 小时极低功耗服务端，同时 100% 兼容原版 Traccar 协议。

## 目录结构
- `server/`：轻量级旧手机服务端（Python 标准库零依赖 + SQLite，内置中文管理后台、看门狗保活、开机自启与樱花 FRP 托管套件，详见 [server/README.md](server/README.md)）
- `harmonyos/`：鸿蒙原生客户端（ArkTS + ArkUI，使用 DevEco Studio 打开）
- `android/`：安卓原生客户端（Kotlin + 前台定位服务，使用 Android Studio 打开或由 GitHub Actions 自动打包 APK）
- `.github/workflows/build-apk.yml`：GitHub Actions 自动构建安卓 APK 工作流

## 核心特性
- **闲置旧手机 24h 低功耗自托管**：内置轻量 Python 服务端（内存约 15~25MB，整机功耗约 1~3W），支持 **8082 单端口合一**（1 条樱花 FRP 隧道即可同时承载 GPS 上报、API 与管理后台）及旧版 `5055` 双端口兼容；配套看门狗自动重启、每日数据库热备份、开机自启与手机电池/温度远程监控。
- **高德 / 百度 4 种底图自由切换**：高德标准、高德卫星、百度标准、百度卫星，无需申请 API Key，内置精确的 `WGS-84 → GCJ-02` 与 `BD-09MC` 坐标纠偏。
- **主动实时定位（远程点名）**：支持地图一键呼叫全部授权家人或单独点名某位成员，后台守护进程通过 HTTP 长轮询毫秒级唤醒并立即回传实时坐标与移动速度；平时可将自动上报间隔调大省电，需要时随时点名获取此刻位置。
- **服务端按账号严格权限隔离**：内置中文网页管理后台（亦兼容原版 Traccar），可为不同家人创建独立普通账号并勾选其有权查看的设备（例如用户 A 只能看“我”和自己，看不到用户 B）；支持 PBKDF2-SHA256 加盐密码存储、可选 GPS 上报密钥与防爆破频控。
- **双端后台保活**：鸿蒙端使用 `LOCATION` 后台长时任务；安卓端使用 `ForegroundService` 前台定位服务 + 开机自启 + 电池优化白名单引导。

## 快速开始
- **部署旧手机后端（小米 9 + Termux + 樱花 FRP）**：完整新手指南请阅读 [server/README.md](server/README.md)。
- **下载安卓 APK（GitHub Actions 自动打包）**：打开本仓库顶部 **Actions → Build Android APK → 最新一次构建 → Artifacts → `FamilyLocator-Android-APK`** 即可下载 `app-debug.apk`，直接发送到红米和 vivo 手机安装。
- **构建鸿蒙客户端**：使用 DevEco Studio 打开 `harmonyos/` 目录签名编译安装。

## 三端更新与「主动实时定位 / 在线更新」使用说明（v2.3.0）
1. **先更新小米 9 服务端**：
   ```bash
   cd ~/FamilyLocator && git fetch --all && git reset --hard origin/main && chmod +x server/termux/*.sh && fl restart
   ```
   刷新网页管理后台顶部看到 **`v2.3.0-termux`** 即升级成功（个人配置、樱花密钥与历史数据库全部保留）。
2. **更新安卓端（红米 / vivo）**：从 GitHub Actions 下载最新 APK（v2.3.0）安装；首次按 [android/README.md](android/README.md) 配置好**固定签名**后，以后每次新版只需把 `app-release.apk` 上传到小米 9 管理后台「4. 手机 App 版本发布」，家人手机在 App「设置 → 检查更新」即可自动下载并一键无损覆盖升级！
3. **更新鸿蒙端（华为）**：在电脑拉取最新仓库后用 DevEco Studio 打开 `harmonyos/` 目录重新编译安装，并重新开启一次「后台定位守护」。
4. **日常省电与使用**：三端更新完毕后，可将平时自动上报间隔调大到 **180~300 秒** 显著省电；需要查看某位或全部家人的此刻实时位置时，在地图页点击 **「📡 实时获取家人位置」** 或单人卡片底部的 **「📍 立即定位」**，开启了后台守护的设备会在 **3~12 秒** 内回传最新坐标与速度。
