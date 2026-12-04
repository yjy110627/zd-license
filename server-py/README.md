# 自建授权服务（国内可跑，不依赖 GitHub / Cloudflare）

`zd_server.py` 是零依赖单文件服务（Python 3.9+，只额外要 `cryptography`），接口与 Worker 版**完全一致**：
`/v1/ping` `/v1/activate` `/v1/heartbeat` `/v1/admin` `/v1/update` `/v1/banlist`。

SQLite 存数据，`public/` 目录自动产出 `ban.txt` 与 `update.json`，Nginx 挂成静态目录即可给客户端做兜底。

## 一、本机 / 小主机直接跑（最省事）

```bash
pip install cryptography
python run.py 8787
```

首次运行会生成 `zd.env`，里面就是全部密钥，控制台会打印三样东西：

```
客户端 ED_PUB_RAW_B64 = ...   ← 填进 LicenseGate.java / zd_license.py
管理口令 ADMIN_TOKEN  = ...   ← 出卡/封禁时用
APP_SECRET            = ...   ← 客户端请求签名用
```

浏览器打开 `http://127.0.0.1:8787/v1/ping` 返回 `{"ok":true,...}` 即通。

## 二、宝塔 / Debian 上做常驻

```bash
# 1 放代码
mkdir -p /opt/zd && cd /opt/zd
# 把 server-py 四个文件传上来：zd_server.py run.py 启动.bat(可删) README.md

# 2 装依赖
apt install -y python3 python3-pip && pip3 install cryptography

# 3 起服务
python3 run.py 8787     # 前台先跑一次，确认 zd.env 生成、/v1/ping 正常

# 4 写 systemd
cat >/etc/systemd/system/zd-license.service <<'EOF'
[Unit]
Description=zd-license
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/zd
ExecStart=/usr/bin/python3 /opt/zd/run.py 8787
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload && systemctl enable --now zd-license
journalctl -u zd-license -f
```

## 三、Nginx 反代 + HTTPS + 静态兜底

```nginx
server {
    listen 443 ssl http2;
    server_name lic.yourdomain.com;

    ssl_certificate     /etc/letsencrypt/live/lic.yourdomain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/lic.yourdomain.com/privkey.pem;

    # 客户端断网兜底：ban.txt / update.json
    location /files/ {
        alias /opt/zd/public/;
        add_header cache-control "public, max-age=60";
    }

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;   # 服务端按它做限流/封 IP
        proxy_read_timeout 30s;
    }
}
```

证书用 `certbot --nginx -d lic.yourdomain.com` 一条命令。

## 四、腾讯云函数 / 阿里云函数计算

- 腾讯云 SCF：运行时选 **Python 3.9 自定义镜像**，把 `zd_server.py` 作为入口，监听 `0.0.0.0:9000`，环境变量照 `zd.env` 填。
- 阿里云 FC：同样自定义运行时，启动命令 `python3 zd_server.py 9000`。
- SQLite 在函数计算里是**临时盘**，生产要把 `ZD_DB` 指到挂载的 NAS/COS 目录，或者换 MySQL（把 `db()` 换成 pymysql 连接即可，SQL 全是标准写法）。
- 不想碰函数计算就买台 1 核 1G 轻量服务器，¥60/年，比函数计算省心。

## 五、自测

```bash
python test_e2e.py
```

覆盖 20 项：出卡、激活、Ed25519 响应验签、nonce 重放、错签名、心跳、封禁、解封、换设备拒绝、作废卡、更新下发、统计。全部 PASS 才算能上线。

## 六、和 Worker 版怎么选

| 场景 | 选谁 |
|---|---|
| 国内用户为主、要快 | 自建（本文），域名 + 轻量服务器 |
| 不想运维、能接受 Cloudflare 延迟 | Worker + D1 |
| 两边都要 | 客户端 `SOURCES` 数组两条都填，自动回退 |
