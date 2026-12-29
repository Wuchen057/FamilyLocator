#!/data/data/com.termux/files/usr/bin/bash
# Termux:Boot 开机自启脚本模板
# 安装脚本会自动把此文件写入 ~/.termux/boot/start-family-locator.sh

# 立即申请防休眠锁，避免开机后被 MIUI 冻结
if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock
fi

# 等待小米 9 开机连上 Wi-Fi（最多等待 60 秒）
for _ in $(seq 1 20); do
  if ping -c 1 -W 2 223.5.5.5 >/dev/null 2>&1 || ping -c 1 -W 2 114.114.114.114 >/dev/null 2>&1; then
    break
  fi
  sleep 3
done

SERVICE_SCRIPT="__SERVICE_SCRIPT__"
if [ -x "$SERVICE_SCRIPT" ]; then
  "$SERVICE_SCRIPT" start >> "$HOME/family-locator/logs/boot.log" 2>&1
fi
