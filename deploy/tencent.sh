#!/usr/bin/env bash
# 腾讯云轻量应用服务器 一键脚本（Ubuntu 22.04，root 执行）
# 用法（网页终端 / SSH 里粘贴）：
#   curl -fsSL https://raw.githubusercontent.com/yjy110627/zd-license/main/deploy/tencent.sh | sudo bash
# 带域名（需已备案并解析到本机）：
#   curl -fsSL .../tencent.sh | sudo bash -s -- lic.你的域名.com
set -euo pipefail
DOMAIN="${1:-}"

echo "== 准备环境"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git curl unzip ca-certificates >/dev/null

echo "== 拉取代码"
rm -rf /tmp/zd
if ! git clone --depth 1 https://github.com/yjy110627/zd-license.git /tmp/zd 2>/dev/null; then
  echo "git 失败（GitHub 慢），改用 zip 通道"
  curl -fL --retry 3 --connect-timeout 15 -o /tmp/zd.zip \
    https://codeload.github.com/yjy110627/zd-license/zip/refs/heads/main
  unzip -q /tmp/zd.zip -d /tmp
  mv /tmp/zd-license-main /tmp/zd
fi

echo "== 执行安装"
bash /tmp/zd/deploy/install.sh "$DOMAIN"

IP="$(curl -fsS --max-time 5 https://api.ipify.org || echo 127.0.0.1)"
echo
echo "================ 下一步 ================"
echo "1 腾讯云控制台 → 轻量应用服务器 → 防火墙，放行："
echo "     TCP 80、TCP 443、TCP 8787"
echo "2 浏览器验： http://$IP:8787/v1/ping"
echo "3 客户端 API 常量填： http://$IP:8787"
[ -n "$DOMAIN" ] && echo "   或（已备案域名）： https://$DOMAIN"
echo "4 封禁静态兜底： http://$IP:8787/files/ban.txt"
echo "   若走 Nginx：   http://$IP/files/ban.txt"
echo "========================================"
