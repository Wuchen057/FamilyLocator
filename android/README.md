# FamilyLocator Android（家庭定位安卓版）

专为红米（HyperOS）与 vivo（OriginOS）设计的跨品牌家庭定位客户端，与鸿蒙版使用完全一致的高德/百度双引擎地图与界面体验。

## 权限隔离配置（在笔记本 Traccar 网页里 1 分钟搞定）
1. 用管理员账号登录你的 Traccar（`http://localhost:8082`）→ 左下角 **设置 → 用户 → `+` 添加用户**：
   - 给对象建普通账号（如 `partner@home.com`），不要勾选“管理员”。
   - 给妈妈建普通账号（如 `mom@home.com`），不要勾选“管理员”。
2. 在用户列表中点击对应用户右侧的 **连接（Connections）→ 设备**：
   - **对象账号**：只勾选 `华为(我)` 和 `红米(对象)`（不勾 `vivo(妈妈)`）。
   - **妈妈账号**：只勾选 `华为(我)` 和 `vivo(妈妈)`（不勾 `红米(对象)`）。
3. 各自手机在 App「设置」中登录各自的专属邮箱和密码，服务端会自动只返回授权的家人位置，彻底隔离。

## 如何生成 APK 安装包
- **方式 1（本地打包）**：用 Android Studio 打开 `FamilyLocatorAndroid` 目录，等待 Gradle 同步后点击 `Build → Build Bundle(s) / APK(s) → Build APK(s)`。
- **方式 2（免装 Android Studio 云端打包）**：将本目录推送到 GitHub 私有仓库，在 Actions 页面点击 `Build Android APK`，2 分钟后即可下载 `app-debug.apk` 直接发到红米和 vivo 安装。
