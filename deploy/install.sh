#!/usr/bin/env bash
# zd-license 云服务器一键部署（Ubuntu 20.04+ / Debian 11+）
# 用法：
#   curl -fsSL https://raw.githubusercontent.com/yjy110627/zd-license/main/deploy/install.sh | bash
#   或上传整个 zd-license 目录后： sudo bash deploy/install.sh lic.你的域名.com
#
# 做的事：装依赖 → 生成密钥 → 建 systemd 服务 → 配 Nginx → 可选 certbot 证书
# 全程不依赖你的电脑开机，部署完这台机器 7×24 在线。
set -euo pipefail

DOMAIN="${1:-}"
APP=/opt/zd-license
SRC="$(cd "$(dirname "$0")/.." && pwd)"

echo "== 1/6 安装依赖"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-pip nginx curl ca-certificates git >/dev/null
pip3 install -q cryptography

echo "== 2/6 拷贝代码到 $APP"
mkdir -p "$APP"
cp -r "$SRC/server-py/." "$APP/"
rm -f "$APP"/启动.bat "$APP"/*.db "$APP"/zd.env || true
cd "$APP"

echo "== 3/6 生成密钥"
python3 run.py 8799 >/tmp/zd_init.log 2>&1 &
sleep 3
kill %1 2>/dev/null || true
sleep 1
[ -f zd.env ] || { echo "密钥生成失败"; cat /tmp/zd_init.log; exit 1; }
chmod 600 zd.env
echo "---- 客户端常量（抄进 APK / PC 客户端）----"
grep -E "ZD_ED_PUB|ZD_ADMIN_TOKEN|ZD_APP_SECRET" zd.env
echo "------------------------------------------"

echo "== 4/6 systemd"
cat >/etc/systemd/system/zd-license.service <<EOF
[Unit]
Description=zd-license auth service
After=network.target

[Service]
Type=simple
WorkingDirectory=$APP
EnvironmentFile=$APP/zd.env
ExecStart=/usr/bin/python3 $APP/zd_server.py 8787
Restart=always
RestartSec=3
User=root

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now zd-license >/dev/null
sleep 2
curl -fsS http://127.0.0.1:8787/v1/ping && echo " ← 本地自检通过"

echo "== 5/6 Nginx"
SERVER_NAME="${DOMAIN:-_}"
cat >/etc/nginx/sites-available/zd-license <<EOF
server {
    listen 80;
    server_name $SERVER_NAME;

    location /files/ {
        alias $APP/public/;
        add_header cache-control "public, max-age=60";
    }

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_read_timeout 30s;
    }
}
EOF
ln -sf /etc/nginx/sites-available/zd-license /etc/nginx/sites-enabled/zd-license
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

echo "== 6/6 HTTPS"
if [ -n "$DOMAIN" ]; then
  apt-get install -y -qq certbot python3-certbot-nginx >/dev/null
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "admin@$DOMAIN" --redirect || \
    echo "证书申请失败（域名未解析到本机？），先跑 HTTP，稍后手动 certbot --nginx -d $DOMAIN"
else
  echo "未提供域名，跳过证书。绑定域名后执行： certbot --nginx -d 你的域名"
fi

echo
echo "=========== 部署完成 ==========="
echo "服务状态: systemctl status zd-license"
echo "实时日志: journalctl -u zd-license -f"
echo "接口自检: curl http://127.0.0.1:8787/v1/ping"
[ -n "$DOMAIN" ] && echo "外网地址: https://$DOMAIN/v1/ping"
echo "客户端 API 常量填: $([ -n "$DOMAIN" ] && echo "https://$DOMAIN" || echo "http://<本机公网IP>")"
echo "静态兜底: $([ -n "$DOMAIN" ] && echo "https://$DOMAIN/files/ban.txt")"
echo "================================"
