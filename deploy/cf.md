# Cloudflare 免费在线授权（0 元 + 7×24 在线）

Cloudflare Workers 免费额度：**10 万请求/天**、D1 数据库 5GB、无冷启动、不用信用卡。
按 3 万台设备每 30 分钟心跳算，一天约 4.8 万请求，免费额度还留一半。

## 1 拿一个 API Token（30 秒，一次）

1. 注册/登录 https://dash.cloudflare.com （邮箱即可，不要信用卡）
2. 右上头像 → **My Profile** → 左栏 **API Tokens** → **Create Token**
3. 选模板 **Edit Cloudflare Workers**，Account Resources 选自己的账号，Continue → Create
4. 复制那串 token
5. Account ID 在 Workers & Pages 页面右栏

如果模板里没有 D1 权限，改用 **Create Custom Token** 勾三行：

| 权限 | 级别 |
|---|---|
| Account · Workers Scripts | Edit |
| Account · D1 | Edit |
| Account · Account Settings | Read |

## 2 一条命令部署

```bash
cd zd-license
set CF_TOKEN=你的token
set CF_ACCOUNT=你的AccountID
python deploy/deploy_cf.py
```

脚本自动：建库 → 建表 → 写 database_id → 推 5 个 secret → `wrangler deploy` → 打印线上地址 → 跑 10 项自检。
密钥复用 `server-py/zd.env`，所以**客户端常量一个都不用改**。

## 3 验收

```bash
curl https://zd-license.<你的子域>.workers.dev/v1/ping
python deploy/selfcheck.py --api https://zd-license.<子域>.workers.dev \
  --admin <ZD_ADMIN_TOKEN> --secret <ZD_APP_SECRET>
```

## 4 大陆访问优化

| 现象 | 处理 |
|---|---|
| 100–300ms，能用 | 就这样，客户端有 48h 本地票据兜底 |
| 偶尔超时 | 客户端 `SOURCES` 里加 GitHub 快照源，自动回退 |
| 完全打不开 | 绑一个自有域名（CNAME 到 Worker，走 Cloudflare 代理），大陆访问 CF 节点通常可达 |
| 要国内 20ms | 换 `server-py` 上腾讯云轻量（60 元/年）或 CloudBase 容器 |

绑域名：Workers → 你的 Worker → Settings → Triggers → Add Custom Domain，域名 DNS 托管在 Cloudflare 即可，证书自动签。

## 5 成本对照

| 用量 | 费用 |
|---|---|
| ≤10 万请求/天 | 0 元 |
| 超出 | $5/月（约 36 元），含 1000 万请求 |
| D1 存储 ≤5GB | 0 元 |

## 6 与自建版的关系

同一套接口、同一套密钥、同一个数据库结构。今天用 Worker，明天搬回自建服务器，客户端只改 `API` 一行，数据用 `wrangler d1 export` 导出 SQL 再灌进 SQLite。
