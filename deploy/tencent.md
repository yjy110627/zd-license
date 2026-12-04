# 腾讯云部署（两条路，选一条）

## 路线 A：轻量应用服务器（推荐，代码零改动）

### 1 买机器

| 项 | 选择 |
|---|---|
| 产品 | 轻量应用服务器 Lighthouse |
| 地域 | 上海 / 广州 / 北京（就近） |
| 镜像 | **Ubuntu 22.04 LTS**（不要选宝塔镜像，会和 Nginx 冲突） |
| 配置 | 2 核 2G 起（1 核 1G 也能跑，SQLite 很轻） |
| 带宽 | 3–5 Mbps 够用（APK 建议走对象存储或 Gitee，别占服务器带宽） |
| 时长 | 新客 1 年约 60–120 元 |

### 2 放行端口

控制台 → 轻量应用服务器 → 防火墙 → 添加规则：

| 端口 | 用途 |
|---|---|
| TCP 80 | Nginx / 静态兜底 |
| TCP 443 | HTTPS（有域名时） |
| TCP 8787 | 直连 API（无域名时用它） |

### 3 执行（网页终端「登录」即可，不用本地 SSH）

```bash
curl -fsSL https://raw.githubusercontent.com/yjy110627/zd-license/main/deploy/tencent.sh | sudo bash
```

GitHub 拉不下来时脚本自动切换 `codeload` zip 通道。装完会打印三个常量：

```
ZD_ED_PUB=...        → 客户端 ED_PUB_RAW_B64
ZD_ADMIN_TOKEN=...   → 出卡/封禁
ZD_APP_SECRET=...    → 客户端请求签名
```

### 4 验收

```bash
curl http://127.0.0.1:8787/v1/ping
systemctl status zd-license
journalctl -u zd-license -f
```

外网再验一次：`http://<公网IP>:8787/v1/ping`。

### 5 域名与备案

- 不想备案：直接用 `http://公网IP:8787`，能跑，客户端常量就填这个。
- 想用域名 + HTTPS：域名必须**已备案**（境内服务器强制），解析 A 记录到本机，再跑一次带域名：
  ```bash
  sudo bash /opt/zd-license/../deploy/install.sh lic.你的域名.com
  # 或
  sudo certbot --nginx -d lic.你的域名.com
  ```

## 路线 B：CloudBase 云托管（容器，按量计费）

适合不想管服务器、想弹性伸缩。代码不用改，用 `deploy/Dockerfile`。

```bash
# 本地或 CI 里构建
docker build -f deploy/Dockerfile -t zd-license:1 .
docker tag zd-license:1 ccr.ccs.tencentyun.com/<你的命名空间>/zd-license:1
docker push ccr.ccs.tencentyun.com/<你的命名空间>/zd-license:1
```

CloudBase 控制台 → 云托管 → 新建服务 → 选镜像 → 环境变量照 `zd.env` 填：

| 变量 | 值 |
|---|---|
| ZD_HMAC_KEY | `zd-pay-2026-v1-secret-32bytes!` |
| ZD_APP_SECRET | install 时生成的 |
| ZD_ADMIN_TOKEN | 同上 |
| ZD_ED_PRIV | 同上（base64 PKCS8） |
| ZD_DB | `/data/zd.db` |
| ZD_PUBLIC | `/data/public` |

**必须挂持久化存储到 `/data`**，否则实例重启数据库清空。云托管支持挂 CFS 文件存储，或改用云数据库 MySQL（把 `db()` 换成 pymysql）。

公网访问：云托管会给一个 `https://xxx.ap-shanghai.app.tcloudbase.com` 域名，直接填进客户端 `API`。

## 两条路对比

| 项 | 轻量服务器 | CloudBase 云托管 |
|---|---|---|
| 月成本 | 5–10 元（包年更便宜） | 按量，低峰近乎 0 |
| 运维 | 要管系统更新 | 不用管 |
| 数据持久 | 本地盘，天然持久 | 必须挂 CFS |
| 冷启动 | 无 | 缩容到 0 时有 1–3 秒 |
| 备案 | 绑域名要 | 用平台域名不用 |
| 适合 | 稳定长跑、要定制度高 | 想零运维、流量波动大 |
