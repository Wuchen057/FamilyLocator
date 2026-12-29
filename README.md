# FamilyLocator（跨品牌家庭守护定位系统）

一套同时支持 **华为鸿蒙（HarmonyOS NEXT / 鸿蒙 5/6/7）** 与 **安卓（红米 HyperOS / vivo OriginOS 等）** 的私有家庭位置共享客户端，对接自建 Traccar 服务端。

## 目录结构
- `server/`：轻量级旧手机服务端（专为闲置安卓手机 Termux + 樱花 FRP 优化，含一键部署与看门狗保活套件，详见 [server/README.md](server/README.md)）
- `harmonyos/`：鸿蒙原生客户端（ArkTS + ArkUI，使用 DevEco Studio 打开）
- `android/`：安卓原生客户端（Kotlin + 前台定位服务，使用 Android Studio 打开或由 GitHub Actions 自动打包 APK）
- `.github/workflows/build-apk.yml`：GitHub Actions 自动构建安卓 APK 工作流

## 核心特性
- **高德 / 百度 4 种底图自由切换**：高德标准、高德卫星、百度标准、百度卫星，无需申请 API Key，内置精确的 `WGS-84 → GCJ-02` 与 `BD-09MC` 坐标纠偏。
- **服务端按账号权限隔离**：在 Traccar 管理员后台为不同家人创建独立普通账号并仅关联其有权查看的设备（例如用户 A 只能看“我”和自己，看不到用户 B）。
- **双端后台保活**：鸿蒙端使用 `LOCATION` 后台长时任务；安卓端使用 `ForegroundService` 前台定位服务 + 开机自启 + 电池优化白名单引导。

## 下载安卓 APK（GitHub Actions 自动打包）
打开本仓库顶部 **Actions → Build Android APK → 最新一次构建 → Artifacts → `FamilyLocator-Android-APK`** 即可下载 `app-debug.apk`，直接发送到红米和 vivo 手机安装。
