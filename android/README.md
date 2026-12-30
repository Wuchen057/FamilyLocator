# FamilyLocator Android（家庭定位安卓版）

专为红米（HyperOS）与 vivo（OriginOS）设计的跨品牌家庭定位客户端，与鸿蒙版使用完全一致的高德/百度双引擎地图、**主动实时定位（远程点名）**与界面体验。

## 权限隔离配置（在小米 9 网页后台或 Traccar 后台 1 分钟搞定）
1. 用管理员账号登录你的家庭服务器管理后台（`http://服务器地址:端口`）：
   - 给对象建普通账号（如 `partner@home.com`），不要勾选“管理员”。
   - 给妈妈建普通账号（如 `mom@home.com`），不要勾选“管理员”。
2. 为每个普通账号勾选允许查看的设备：
   - **对象账号**：只勾选 `华为(我)` 和 `红米(对象)`（不勾 `vivo(妈妈)`）。
   - **妈妈账号**：只勾选 `华为(我)` 和 `vivo(妈妈)`（不勾 `红米(对象)`）。
3. 各自手机在 App「设置」中登录各自的专属邮箱和密码，服务端会自动只返回授权的家人位置（包括远程点名定位也严格遵守同一套权限隔离）。

## 主动实时定位（v2.2.0）
- 地图页底部提供 **「📡 实时获取家人位置」**（一键呼叫所有已授权家人）和每张家人卡片底部的 **「📍 立即定位」**（单独呼叫该成员）。
- 被呼叫手机只要开启了「后台定位守护」，后台长轮询通道会在毫秒级收到指令并并发触发 GPS + 网络混合定位，3~12 秒内回传最新位置与速度。

## 如何生成 APK 安装包（支持固定签名，永久无损覆盖升级）
- **方式 1（本地打包）**：用 Android Studio 打开 `android/` 目录，等待 Gradle 同步后点击 `Build → Build Bundle(s) / APK(s) → Build APK(s)`。
- **方式 2（免装 Android Studio 云端打包）**：推送代码到 GitHub 仓库后，在顶部 **Actions → Build Android APK** 页面等待 1~2 分钟，下载 `FamilyLocator-Android-APK` 直接发到红米和 vivo 安装。

### 一次性配置「固定签名」（实现应用内一键覆盖更新不丢数据）
未配置固定签名时，GitHub Actions 每次会生成随机临时 Debug 签名，覆盖安装会提示签名冲突；按下面 3 步配置一次后，以后永远打同一把签名的 `app-release.apk`：
1. 在电脑生成一次 `release.keystore`（需安装 JDK，或用 Android Studio 自带 `keytool`）：
   ```powershell
   keytool -genkeypair -v -keystore release.keystore -alias familylocator -keyalg RSA -keysize 2048 -validity 10000
   ```
   *(按提示设置密钥库密码和密钥密码，建议两者一致，妥善保管此文件不要提交到 GitHub！)*
2. 将 `release.keystore` 转为 Base64 字符串（PowerShell）：
   ```powershell
   [Convert]::ToBase64String([IO.File]::ReadAllBytes("release.keystore")) | Set-Clipboard
   ```
3. 打开 GitHub 仓库 **Settings → Secrets and variables → Actions → New repository secret**，依次新增 4 个 Secret：
   - `ANDROID_KEYSTORE_BASE64`：粘贴刚才复制的 Base64 字符串
   - `ANDROID_KEYSTORE_PASSWORD`：你设置的密钥库密码
   - `ANDROID_KEY_ALIAS`：`familylocator`
   - `ANDROID_KEY_PASSWORD`：你设置的密钥密码

配置好后，以后每次更新只需把 GitHub Actions 产出的 `app-release.apk` 上传到**小米 9 网页管理后台「4. 手机 App 版本发布」**，家人手机在 App「设置 → 检查更新」即可自动下载并一键覆盖升级！
