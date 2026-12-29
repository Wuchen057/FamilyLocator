#!/usr/bin/env bash
# FamilyLocator 小米 9 (Termux) 一键安装与初始化脚本

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RUNTIME_DIR="$HOME/family-locator"
CONFIG_FILE="$RUNTIME_DIR/config.env"
BOOT_DIR="$HOME/.termux/boot"
BOOT_SCRIPT="$BOOT_DIR/start-family-locator.sh"

echo "=========================================="
echo " FamilyLocator 小米 9 Termux 一键安装"
echo "=========================================="

# 1. 检测并安装基础依赖（仅在 Termux 中自动调用 pkg）
if command -v pkg >/dev/null 2>&1; then
  echo "[1/5] 检查 Termux 基础依赖 (python, curl)..."
  need_pkgs=""
  command -v python3 >/dev/null 2>&1 || need_pkgs="$need_pkgs python"
  command -v curl >/dev/null 2>&1 || need_pkgs="$need_pkgs curl"
  if [ -n "$need_pkgs" ]; then
    pkg update -y || true
    # shellcheck disable=SC2086
    pkg install -y $need_pkgs
  fi
  if ! command -v termux-battery-status >/dev/null 2>&1; then
    echo "提示：未检测到 termux-api。如需在后台监控小米 9 电量与温度，可安装 Termux:API App 后执行："
    echo "      pkg install -y termux-api"
  fi
else
  echo "[1/5] 非 Termux 环境，跳过 pkg 安装（请确保已安装 python3 和 curl）。"
fi

# 2. 创建运行时目录与配置文件
echo "[2/5] 初始化运行时目录：$RUNTIME_DIR"
mkdir -p "$RUNTIME_DIR/bin" "$RUNTIME_DIR/logs" "$RUNTIME_DIR/run" "$RUNTIME_DIR/backups"

if [ ! -f "$CONFIG_FILE" ]; then
  cp "$SCRIPT_DIR/config.env.example" "$CONFIG_FILE"
  echo "已生成配置文件：$CONFIG_FILE"
else
  echo "保留已有配置文件：$CONFIG_FILE"
fi

# 3. 赋予脚本执行权限
echo "[3/5] 设置脚本执行权限..."
chmod +x "$SCRIPT_DIR/watchdog.sh" "$SCRIPT_DIR/service.sh" "$SCRIPT_DIR/install_termux.sh" "$SCRIPT_DIR/boot_start.sh"

# 4. 安装 Termux:Boot 开机自启脚本
echo "[4/5] 配置 Termux:Boot 开机自启..."
mkdir -p "$BOOT_DIR"
sed "s|__SERVICE_SCRIPT__|$SCRIPT_DIR/service.sh|g" "$SCRIPT_DIR/boot_start.sh" > "$BOOT_SCRIPT"
chmod +x "$BOOT_SCRIPT"
echo "已写入开机自启脚本：$BOOT_SCRIPT"

# 5. 创建便捷命令 fl（如在 Termux 下安装到 $PREFIX/bin/fl）
echo "[5/5] 创建快捷管理命令 fl..."
if [ -n "${PREFIX:-}" ] && [ -d "$PREFIX/bin" ]; then
  ln -sf "$SCRIPT_DIR/service.sh" "$PREFIX/bin/fl"
  echo "后续可直接在任意目录运行：fl start | fl status | fl logs -f | fl restart | fl backup"
else
  ln -sf "$SCRIPT_DIR/service.sh" "$RUNTIME_DIR/fl"
  echo "快捷命令已创建：$RUNTIME_DIR/fl"
fi

echo ""
echo "=========================================="
echo " 安装完成！接下来只需 2 步即可运行："
echo " 1) 下载樱花 FRP (Linux arm64) 到：$RUNTIME_DIR/bin/frpc"
echo "    并执行：chmod +x $RUNTIME_DIR/bin/frpc"
echo " 2) 编辑配置填写樱花 FRP 参数："
echo "    nano $CONFIG_FILE"
echo "    填入例如：SAKURA_FRP_ARGS=\"-f 你的访问密钥:你的隧道ID\""
echo " 3) 启动并检查状态："
echo "    fl start"
echo "    fl logs -f"
echo "=========================================="
