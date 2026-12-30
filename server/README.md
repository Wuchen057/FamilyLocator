# FamilyLocator 旧手机服务端部署指南（小米 9 + Termux + 樱花 FRP）

本目录提供专为**闲置安卓手机（如小米 9）**打造的 24 小时轻量定位服务端与保活套件：

- **极低功耗与占用**：纯 Python 标准库 + SQLite（WAL 模式），零第三方依赖，内存约 15~25MB，整机功耗仅约 1~3W。
- **单端口合一 & 双端口兼容**：`8082` 端口同时支持 **GPS 定位上报 + Traccar 兼容 API + 中文管理后台**，仅需 **1 条樱花 FRP TCP 隧道**即可运行；同时默认保留 `5055` 端口，支持原双隧道零改动无缝迁移。
- **完整守护与监控**：内置看门狗进程（自动拉起 Python 服务端与 `frpc`、健康探测假死重启、日志自动轮转、每日数据库热备份、电池高温/低电量本地预警）+ Termux:Boot 开机自启。
- **安全加固**：PBKDF2-SHA256 加盐密码哈希（无缝自动迁移旧版明文密码）、可选 GPS 上报密钥 Token、CSRF 防护、登录失败频控、未知设备防刷开关。

---

## 一、在小米 9 上安装 Termux 套件

> **重要避坑**：
> 1. 请务必从 **F-Droid** 或 **GitHub Releases** 下载安装，**不要**使用应用商店或 Google Play 上的过期版本（已停止维护且无法正常 `pkg install`）。
> 2. 下面 3 个软件**必须从同一个渠道下载**（全部从 F-Droid 或全部从 GitHub），否则 Android 签名不一致会导致插件无法联动。

1. **Termux**（必装）：终端主程序
2. **Termux:Boot**（必装）：手机重启后自动拉起服务端与樱花 FRP  
   - 安装完成后，**先手动点开一次 Termux:Boot 再退回桌面**，否则系统不会触发开机广播。
3. **Termux:API**（推荐）：让网页管理后台和看门狗读取小米 9 的**实时电量、充电状态和电池温度**

---

## 二、小米 9（MIUI）24 小时保活必做设置

小米 9 官方终版为 Android 11（MIUI 12.5），没有 Android 12+ 的幽灵进程杀手限制，非常适合长期挂机；做好以下设置即可稳如磐石：

1. **开启自启动**  
   `设置 → 应用设置 → 应用管理` → 分别给 **Termux**、**Termux:Boot**、**Termux:API** 打开 **自启动**。
2. **省电策略设为“无限制”**  
   同样在 `应用管理` 中，分别将 **Termux**、**Termux:Boot**、**Termux:API** 的 **省电策略** 改为 **无限制**。
3. **给 `Termux:API` 开启“后台弹出界面”**（MIUI 关键权限！）  
   `应用管理 → Termux:API → 权限管理 → 后台弹出界面 → 始终允许`。未开启此项会导致 `termux-battery-status` 卡住超时，网页无法显示电池与温度。
4. **多任务卡片加锁**  
   打开 Termux → 滑出多任务后台 → 长按 Termux 卡片点 **锁头图标**（防止一键清理误杀；平时离开 Termux 直接按桌面键回后台，不要上滑关闭或点通知栏 Exit）。
5. **锁屏保持 Wi-Fi 连接 & 允许通知**  
   - 允许 **Termux** 和 **Termux:API** 的通知权限（用于保活常驻与电池高温预警）。
   - 在 `省电与电池` 设置中关闭“锁屏后清理内存 / 睡眠模式断网”。

> 如果你的小米 9 刷了 **Android 12+ 第三方类原生 ROM**，还需要在开发者选项中打开 **“停用子进程限制”**（或通过 ADB 关闭 Phantom Process Killer）。

---

## 三、一键安装服务端与保活套件

在小米 9 打开 Termux，依次执行：

```bash
# 1.（推荐）切换国内清华 / 北外镜像源，大幅加快安装速度
termux-change-repo

# 2. 安装基础依赖（含可选的 termux-api 命令行包）
pkg update -y && pkg install -y git python curl termux-api

# 3. 拉取仓库（私有仓库输入用户名和 GitHub Personal Access Token；也可局域网传包解压到 ~/FamilyLocator）
git clone https://github.com/Wuchen057/FamilyLocator.git ~/FamilyLocator

# 4. 一键初始化（自动创建目录、配置开机自启并注册全局 fl 快捷命令）
bash ~/FamilyLocator/server/termux/install_termux.sh
```

安装完成后可顺手验证电池监控是否通畅：
```bash
termux-battery-status
```
能打印出包含 `percentage` 和 `temperature` 的 JSON 即说明正常。

---

## 四、配置樱花 FRP

### 1. 在樱花 FRP 网页后台确认隧道
- **方式 A（单隧道推荐，更省名额）**：准备 **1 条 TCP 隧道**指向本地 `127.0.0.1:8082`，记下隧道 ID。
- **方式 B（双隧道无缝迁移）**：如果原本已经有 `8082` 和 `5055` 两条隧道且家人 App 已配好地址，可以直接保留两条隧道同时启动，**家人手机 App 一个字都不用改**！
- 在 `用户 → 用户信息` 中复制你的 **访问密钥（Token）**。
- 确保之前笔记本电脑上的樱花 FRP 已关闭，避免同一条隧道冲突踢下线。

### 2. 下载 ARM64 版 `frpc` 到小米 9
小米 9 为骁龙 855（`aarch64` / `arm64` 架构）：
1. 在樱花 FRP 后台打开 **服务 → 软件下载**。
2. 上方标签切到最右侧齿轮图标 **`⚙️ frpc`**（注意不是“Linux 启动器”），左侧选择 **`Linux AArch64 (arm64)`**，点击 **复制链接**。
3. 在 Termux 中下载并赋权验证：
```bash
curl -L "<粘贴你的frpc_linux_arm64下载链接>" -o ~/family-locator/bin/frpc
chmod +x ~/family-locator/bin/frpc
~/family-locator/bin/frpc -v
```

### 3. 填写启动参数并启动
编辑配置文件 `~/family-locator/config.env`：
```bash
nano ~/family-locator/config.env
```
找到 `SAKURA_FRP_ARGS`，按需填写：
```bash
ENABLE_SAKURA_FRP=1
# 单隧道示例（仅用 8082 隧道）：
SAKURA_FRP_ARGS="-f 你的访问密钥:你的8082隧道ID"
# 或双隧道无缝迁移示例（英文逗号分隔两条隧道 ID）：
# SAKURA_FRP_ARGS="-f 你的访问密钥:你的8082隧道ID,你的5055隧道ID"
```
保存退出（`Ctrl+O` → 回车 → `Ctrl+X`），然后启动：
```bash
fl start
fl status
fl logs -f
```
刷新樱花 FRP 网页后台的隧道列表，看到状态点变绿（在线）即部署成功！

---

## 五、安全加固与 App 配置切换

1. **打开管理后台并修改默认密码**  
   浏览器打开 `http://小米9局域网IP:8082` 或樱花外网地址，使用默认管理员 `admin@home.com` / `123456` 登录。  
   在「2. 账号与可见权限隔离设置」点管理员行的 **编辑**，立刻修改为强密码！
2. **（推荐）开启上报密钥 & 关闭未知设备自动注册**  
   在后台「3. 安全与旧手机托管参数」中填入自定义上报密钥（例如 `home2026`），并取消勾选“允许未知设备 ID 自动注册”。
3. **App 配置说明（现有安卓 / 鸿蒙 App 无需重新编译）**
   - 如果采用 **双隧道无缝迁移**：原 App 地址不变，只需在修改管理员密码后更新自己手机 App 里的登录密码。
   - 如果采用 **单隧道模式**：在 App「设置」中把：
     - **8082 服务器地址**：填 `http://你的樱花域名:外网端口`
     - **5055 定位上报地址**：未设密钥时填 `http://你的樱花域名:外网端口/report`；已设密钥（如 `home2026`）时填 `http://你的樱花域名:外网端口/r/home2026`

---

## 六、从笔记本迁移旧数据

- 如果之前在笔记本运行的是本项目的 `family_server.py`，直接把旧的 `family_locator.db` 拷贝到小米 9 的 `~/family-locator/family_locator.db`，执行 `fl restart` 即可（旧明文密码会自动无损升级为 PBKDF2-SHA256 哈希）。
- 如果之前运行的是原版 Java Traccar，直接在网页管理后台按原设备 ID 和账号密码重新添加一遍设备与普通成员（约 1 分钟）。

---

## 七、小米 9 长期 24h 通电防鼓包建议

旧手机长期 100% 满电浮充是电池鼓包的最大原因，建议做到：
1. **摘掉手机壳**，平放在通风阴凉处，屏幕调暗熄屏挂机。
2. **强烈建议配一个智能插座**（约 20~40 元），设置每天分 2~3 次定时通电充电，让电量在 30%~85% 之间循环。
3. 装好 `Termux:API` 后可随时在管理后台顶部查看实时电量与温度；温度 ≥ 45°C 或断电电量 ≤ 20% 时看门狗会自动发送本地预警通知。

---

## 八、常用运维命令与常见问题

安装脚本已注册全局快捷命令 `fl`：

| 命令 | 说明 |
| --- | --- |
| `fl start` | 启动看门狗 + Python 服务端 + 樱花 FRP（误关 Termux 重开后执行此命令即可恢复） |
| `fl stop` | 安全停止全部进程并释放唤醒锁 |
| `fl restart` | 重启全部服务（修改 `config.env` 后执行） |
| `fl status` | 查看各进程 PID、健康状态、局域网地址及小米 9 电量/温度 |
| `fl logs` | 查看看门狗 / 服务端 / 樱花 FRP 最近 20 行日志 |
| `fl logs -f` | 实时滚动查看三路日志（按 `Ctrl+C` 退出，服务继续在后台运行） |
| `fl backup` | 立即执行一次 SQLite 在线热备份到 `~/family-locator/backups/` |

**升级服务端代码（保留数据库与配置）：**
```bash
# 日常拉取更新
cd ~/FamilyLocator && git pull && chmod +x server/termux/*.sh && fl restart

# 若遇到历史重写对齐（或首次从旧历史切换）
cd ~/FamilyLocator && git fetch --all && git reset --hard origin/main && chmod +x server/termux/*.sh && fl restart
```

**内置扩展 API（v2.2.0，均复用 `8082` 端口无需新增隧道）：**
- `POST /api/commands/locate`：向单台或全部已授权家人设备下发实时定位指令（严格按账号权限隔离，自带 12 秒冷却防连点）。
- `GET /api/device/command?id=<deviceId>&wait=25`：被守护手机后台 HTTP 长轮询指令通道，收到点名指令后毫秒级唤醒立即上报。
- `GET /api/commands/status?batchId=<batchId>`：查询实时点名批次的回报进度与完成状态。
- `GET /api/reports/route?deviceId=<id>`：查询设备历史轨迹点（按时间正序返回）。
- `GET /api/health`：轻量健康检查接口（供看门狗探测）。

**常见问题：**
- **网页显示“未安装 Termux:API”**：请确认同时安装了手机 App `Termux:API` 和 Termux 包 `pkg install -y termux-api`，且两者来源一致，并在 MIUI 中给 `Termux:API` 开启了「自启动」「省电无限制」「后台弹出界面」。在 Termux 运行 `termux-battery-status` 能返回 JSON 后，等 20 秒刷新网页即可。
- **如何退出/切换网页管理后台账号**：后台使用 HTTP Basic 认证，修改密码后直接刷新网页即可重新弹窗登录；如需强制切换账号，请使用浏览器无痕窗口，或彻底关闭浏览器重开。
- **不小心划掉了 Termux**：重新打开 Termux 执行 `fl start` 即可一键恢复全部后台服务。
