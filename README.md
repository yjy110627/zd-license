# zd-license · GitHub 托管的卡密/封禁服务

代码在 GitHub，运行时在 Cloudflare（Workers + D1）。仓库本身仍是唯一事实来源：
- `ban.txt` / `update.json` 自动回写，人可读、可 review、可回溯
- 客户端断网时还能走 `raw.githubusercontent.com` 拿封禁快照

```
客户端 ──HTTPS(签名)──▶ Worker ──▶ D1(卡密/设备/封禁/令牌)
                          └──回写──▶ GitHub repo (ban.txt, update.json)
```

## 目录

| 路径 | 作用 |
|---|---|
| `src/index.ts` | 全部接口：激活 / 心跳 / 管理 / 封禁镜像 |
| `src/crypto.ts` | ZD 卡密位布局（与 `卡密工具.py`、APK 内 PayLicense 完全一致） |
| `schema.sql` | D1 建表 |
| `wrangler.toml` | Worker 配置 |
| `tools/genkeys.py` | 生成 Ed25519 密钥对 + 三个随机串 |
| `tools/zdadmin.py` | 出卡 / 封禁 / 解封 / 解绑 / 查询 / 统计 / 推送更新 |
| `client/LicenseGate.java` | Android 客户端（离线宽限 + 票据验签 + 封禁自锁） |
| `client/zd_license.py` | Python 客户端（PC 工具用） |
| `server-py/zd_server.py` | 自建服务端（零依赖，国内直连，接口与 Worker 版一致） |
| `server-py/test_e2e.py` | 20 项端到端自测 |
| `tools/gitee_release.py` | Gitee 发版 + update.json |
| `.github/workflows/deploy.yml` | push 即部署 |

## 三种运行模式（按预算选）

| 模式 | 年成本 | 激活 | 封禁生效 | 前提 |
|---|---|---|---|---|
| **A 离线卡密 + GitHub 快照** | **0 元** | 本地即时（卡密自验签） | 客户端下次启动 / 每 30 分钟拉一次快照 | 只要这个仓库 |
| B 自建服务 `server-py` | 60–120 元 | 实时 | ≤30 分钟（心跳） | 一台 7×24 云主机 |
| C Cloudflare Workers | 0 元 | 实时 | 实时 | CF 账号；大陆访问偶尔不稳 |

### 模式 A：完全免费，不需要任何服务器

卡密自带 HMAC 签名（到期日 + 流水号 + 设备指纹），本地就能验真；封禁靠仓库里的 `ban.txt` 快照。

```bash
# 客户端（PC）
python client/offline_license.py ZD-00F0010000-RPE5KGH

# 出卡：直接复用 卡密工具.py（同一个 KEY），或下面的在线版
python tools/zdadmin.py gen --days 30 --count 10 --device 422A603F5F7DD368

# 封禁 / 解封（写入仓库 ban.txt，客户端下次启动生效）
set GH_TOKEN=ghp_xxx
python tools/ban_push.py add --device 422A603F5F7DD368 --reason 共享账号
python tools/ban_push.py add --code ZD-05QGFPS6DE-8QHTD6S --reason 退款
python tools/ban_push.py del --device 422A603F5F7DD368
python tools/ban_push.py list
```

Android 侧用 `client/OfflineGate.java`：`OfflineGate.get(ctx).check(输入)` → `Result{ok,banned,exp,msg}`，
`local()` 给启动页做零网络快速判断。封禁快照缓存 30 分钟，拉不到用 7 天旧缓存，断网不影响已购用户。

实测：本机拉 `ban.txt` 0.42s；验卡 7 项全过（通用码/本机码/他机码拒绝/过期/篡改/设备封禁/卡密封禁）。

升级路径：以后想上实时服务，加个 `server-py` 或 Worker，客户端两套 Gate 并存，`LicenseGate` 在线、`OfflineGate` 兜底，代码不用重写。

## Token 在哪里拿（两把，各一次）

### 1) GitHub Token —— 建仓/推送/发版用

1. 打开 <https://github.com/settings/tokens>（登录后右上角头像 → Settings → 左下 Developer settings → Personal access tokens → Tokens (classic)）
2. 右上 **Generate new token** → **Generate new token (classic)**
3. Note 填 `zd-release`，Expiration 选 90 days
4. 勾选权限：**`repo`**（整块打勾）、**`workflow`**、`read:org` 可不勾
5. 拉到底 **Generate token** → 复制 `ghp_` 开头那一串（只显示一次，关页面就没了）
6. 校验：
   ```bash
   python tools/zdrelease.py check --token ghp_xxx --repo yjy110627/zd-license
   ```
   输出 `账号: yjy110627 / 权限范围: repo, workflow` 就对了

Fine-grained 令牌（可选，更安全）：Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token → Repository access 选 `Only select repositories` → 勾目标仓库 → Permissions 里 **Contents: Read and write**、**Administration: Read and write**（建仓用）、**Workflows: Read and write**。

### 2) Cloudflare Token —— 部署 Worker 用

1. 打开 <https://dash.cloudflare.com/profile/api-tokens>
2. **Create Token** → 最下面 **Create Custom Token**
3. Permissions 三行：
   - `Account` · `Workers Scripts` · `Edit`
   - `Account` · `D1` · `Edit`
   - `Account` · `Account Settings` · `Read`
4. Account Resources 选自己的账号 → Continue → Create Token → 复制
5. Account ID 在 <https://dash.cloudflare.com> → Workers & Pages → 右栏 **Account ID**

拿到后不需要交给我，本机执行：

```bash
set CLOUDFLARE_API_TOKEN=cf_xxx
set CLOUDFLARE_ACCOUNT_ID=xxxx
npx wrangler deploy
```

## 部署（10 步，约 20 分钟）

```bash
# 1 建仓 + 推送（git 不通也能用，走 Git Data API）
python tools/zdrelease.py bootstrap --token %GH_TOKEN% --repo yjy110627/zd-license --dir .
#    或双击 一键上线.bat 按提示粘贴 token

# 2 装 wrangler 并登录
npm i -g wrangler@3
wrangler login

# 3 建库，把输出的 database_id 填进 wrangler.toml
wrangler d1 create zd-license

# 4 建表
wrangler d1 execute zd-license --remote --file=./schema.sql

# 5 生成密钥（记下输出）
python tools/genkeys.py

# 6 写密钥
wrangler secret put ED_PRIV_PKCS8
wrangler secret put LICENSE_HMAC_KEY     # 必须等于卡密工具里的 KEY
wrangler secret put APP_SECRET
wrangler secret put ADMIN_TOKEN
wrangler secret put GH_TOKEN             # 细粒度 PAT，仅本仓库 Contents: RW

# 7 部署
wrangler deploy
# 记下 https://zd-license.<你的子域>.workers.dev

# 8 自检
curl https://zd-license.<子域>.workers.dev/v1/ping

# 9 出 10 张 30 天通用卡
export ZD_API=https://zd-license.<子域>.workers.dev
export ZD_TOKEN=<ADMIN_TOKEN>
python tools/zdadmin.py gen --days 30 --count 10 --csv 卡密.csv

# 10 封一台设备（客户端 30 分钟内自锁）
python tools/zdadmin.py ban --device 422A603F5F7DD368 --reason 共享账号
```

CI 部署：仓库 Settings → Secrets 加 `CLOUDFLARE_API_TOKEN`、`CLOUDFLARE_ACCOUNT_ID`，之后 push 自动 `migrate + deploy`。

## 接口

### POST /v1/activate

请求：

| 字段 | 类型 | 说明 |
|---|---|---|
| code | string | 19 位卡密，服务端会去横线、归一化 I/L→1、O→0 |
| device | string | 16 位大写设备号 |
| ver | int | versionCode |
| ts | long | 毫秒时间戳，服务端容差 ±10 分钟 |
| nonce | string | 随机 hex ≥16 位，10 分钟内不可重复 |
| sig | string | `HMAC-SHA256(APP_SECRET, "activate\n{code}\n{device}\n{ver}\n{ts}\n{nonce}")` |

成功：

```json
{"ok":true,"code":"ZD-00F0010000-RPE5KGH","exp":1769875199999,
 "token":"<48 hex>","device":"422A603F5F7DD368","srv":1767200000000,
 "plan":30,"sig":"<ed25519 hex>"}
```

失败 `e` 取值：`BAD_SIG` `BAD_TS` `REPLAY` `RATE` `BAD_DEVICE` `BAD_CODE` `DEV_MISMATCH` `CODE_USED` `EXPIRED` `BANNED`。

### POST /v1/heartbeat

同结构，签名首字段换 `heartbeat`，第二字段为 `token`。成功返回 `exp`、`srv`、`update`、`sig`。

### POST /v1/admin（Bearer ADMIN_TOKEN）

| op | 参数 | 作用 |
|---|---|---|
| gen | count, days, device, note | 批量出卡，返回明文码 |
| ban / unban | scope=device\|code\|ip, value, reason | 封 / 解 |
| bind / unbind | code, device | 改绑 / 清绑 |
| lookup | q | 卡或设备全量信息 + 封禁记录 |
| stats | — | 库存 / 激活 / 设备 / 封禁 / 24h 心跳 |
| setupdate | versionCode, versionName, minVersionCode, force, url, note | 强更配置，自动写 update.json |

## 响应签名（防中间人伪造）

服务端用 Ed25519 私钥签固定串，客户端用内置公钥验：

- 激活：`A1|code|device|exp|token|srv`
- 心跳：`H1|code|device|exp|srv|ok`

私钥永不进客户端，抓到流量也改不出合法响应。

## 断网与时钟

| 场景 | 行为 |
|---|---|
| 首次激活无网 | 拒，必须联网一次 |
| 已激活断网 | 本地票据 + 48h 宽限放行 |
| 超过 48h 无网 | 要求联网，否则锁 |
| 时钟回拨 >10 分钟 | 强制联网，防"改时间续命" |
| 服务端返回 BANNED | 清 token 与票据，写 banned 标记，功能全锁 |

## 封禁链路（端到端）

1. 管理端 `zdadmin.py ban --device ...` → `bans` 表 + `devices.status='banned'`
2. 客户端下一次心跳（≤30 分钟）→ `e=BANNED`
3. 客户端清票据、置 banned、拦在启动页
4. Worker `ctx.waitUntil(mirror())` 把全量封禁写回仓库 `ban.txt`
5. 断网机器可读 `https://raw.githubusercontent.com/<owner>/zd-license/main/ban.txt` 兜底

## 与现有卡密工具的兼容

- 位布局、HMAC key、tag 截断方式完全一致：同样参数在 Node / Python 两侧产出逐字符相同的码
- 未入库的离线码在 `ALLOW_LEGACY=1` 时可直接激活（自动落 `legacy` 记录），老卡不用重发
- 关掉 `ALLOW_LEGACY` 后只认库里出过的码，防止用旧注册机批量造卡

## 在线更新（GitHub Release 当 CDN）

三层通道，客户端按序回退：

| 顺序 | 地址 | 特点 |
|---|---|---|
| 1 | `https://<worker>/v1/update` | Ed25519 签名，可强更、可即时改配置，5 分钟生效 |
| 2 | `https://raw.githubusercontent.com/<owner>/zd-license/main/update.json` | CDN 直读，Worker 挂了也能更 |
| 3 | 本地缓存 | 全断网时按上次结果决定是否放行 |

`update.json` 字段：

| 字段 | 说明 |
|---|---|
| versionCode | 整数，唯一比较依据 |
| versionName | 展示用 |
| minVersionCode | 低于此值强制更新 |
| force | 全员强更 |
| url | Release 资产直链 |
| size | 字节数，用于进度条 |
| sha256 | 包哈希，客户端下载后强校验，不一致删包 |
| note | 更新说明 |
| pubMs | 发布时间戳，防回滚判断 |

发版一条命令（自动建 Release、传 APK、改 update.json、同步 Worker）：

```bash
set GH_TOKEN=ghp_xxxx          # Fine-grained: Contents RW + Releases RW
python tools/zdrelease.py release ^
  --token %GH_TOKEN% --repo yjy110627/zd-license ^
  --apk "仓鼠·2.01.04_付费版.apk" --version-code 20104 --version-name 2.01.04 ^
  --note "修复跑步判定" --force ^
  --worker https://zd-license.<子域>.workers.dev --admin <ADMIN_TOKEN>
```

或双击 `发布更新.bat`，按提示填四个值。

客户端接入：

- Android：启动页 `Updater.Info i = Updater.fetch(this);` → `if (Updater.mustUpdate(i, BuildConfig.VERSION_CODE)) Updater.prompt(this, i, VERSION_CODE, true);` 否则正常进主界面，后台提示。安装需在 `AndroidManifest.xml` 注册 `androidx.core.content.FileProvider`，`res/xml/file_paths.xml` 放开 `<cache-path name="apk" path="."/>`。
- PC：`from zd_update import check_and_update; check_and_update(20103)`，强更时它会下载→校验→bat 延迟替换→重启。

回滚：把 `update.json` 的 versionCode 改回旧值并提交即可，客户端只认"比当前大"，不会降级骚扰；要强制降级就发一个 versionCode 更大的包。

## 国内部署（GitHub 打不开 / Cloudflare 太慢时）

三块可以拆开换，互不影响：

| 块 | 选项 A（境外） | 选项 B（国内直连） | 换的时候改哪里 |
|---|---|---|---|
| 授权服务 | Cloudflare Worker + D1 | `server-py/zd_server.py` 自建，单文件零依赖 | 客户端 `API` 常量 |
| 更新元数据 | `<worker>/v1/update` | Gitee raw `gitee.com/<owner>/<repo>/raw/main/update.json` | `Updater.RAW_SOURCES` / `zd_update.SOURCES` |
| APK 分发 | GitHub Release | Gitee Release 附件 / 阿里云 OSS / 腾讯云 COS | update.json 里的 `url` |

自建服务三步：

```bash
cd server-py
pip install cryptography
python run.py 8787          # 首次生成 zd.env，控制台打印客户端公钥/管理口令
python test_e2e.py          # 20 项自测，全 PASS 再上线
```

Gitee 当更新通道：

```bash
set GITEE_TOKEN=xxxx        # gitee.com → 设置 → 私人令牌，勾 projects
python tools/gitee_release.py init    --owner <你的Gitee名> --repo zd-update
python tools/gitee_release.py release --owner <你的Gitee名> --repo zd-update ^
  --apk "仓鼠·2.01.04_付费版.apk" --version-code 20104 --version-name 2.01.04 --note "修复判定"
```

客户端只需要改一处，回退顺序自动生效：

```python
SOURCES = ["https://lic.你的域名.com/v1/update",
           "https://gitee.com/<owner>/zd-update/raw/main/update.json",
           "https://raw.githubusercontent.com/yjy110627/zd-license/main/update.json"]
```

完全离线也不怕：`server-py/public/ban.txt` 与 `update.json` 由服务自动落盘，Nginx 挂 `/files/` 静态目录就能给客户端兜底，不依赖任何第三方。

## 下载通道怎么选（APK 69MB）

| 通道 | 国内速度 | 免费 | 直链稳定性 | 结论 |
|---|---|---|---|---|
| **Gitee Release** | 3–10 MB/s | 是，单文件 ≤100MB、仓库 500MB | 稳，个别网络要求登录 | **主通道** |
| GitHub Release | 0.1–1 MB/s，偶断流 | 是 | 稳但慢 | 备通道 |
| 腾讯云 COS / 阿里云 OSS | 10–50 MB/s（CDN） | 新用户有免费额度，之后约 0.5 元/GB | 最稳 | 用户上百再上 |
| Cloudflare R2 | 1–3 MB/s，不稳 | 是（10GB + 零出口费） | 中 | 有 CF 域名时顺手 |
| 蓝奏云 / 123 云盘 | 快 | 是 | 差（跳转页、防盗链） | 不能做自动更新 |
| ghproxy 类公益加速 | 中 | 是 | 随时关停 | 只做临时应急 |

客户端已支持多源：`update.json` 里 `urls` 数组按序回退，第一个失败自动切下一个。

```json
{
  "versionCode": 20104,
  "url": "https://gitee.com/<owner>/zd-update/releases/download/v2.01.04/zd-2.01.04.apk",
  "urls": [
    "https://gitee.com/<owner>/zd-update/releases/download/v2.01.04/zd-2.01.04.apk",
    "https://github.com/yjy110627/zd-license/releases/download/v2.01.04/zd-2.01.04.apk"
  ],
  "size": 69579632,
  "sha256": "…"
}
```

发版时一条命令写全两个源：

```bash
python tools/gitee_release.py release --owner <Gitee名> --repo zd-update ^
  --apk "仓鼠·2.01.04_付费版.apk" --version-code 20104 --version-name 2.01.04 ^
  --note "修复判定" ^
  --github-url "https://github.com/yjy110627/zd-license/releases/download/v2.01.04/zd-2.01.04.apk"
```

20 人量级流量估算：69MB × 20 ≈ 1.4GB，COS 约 1 元/次全量更新，Gitee 0 元。

## 成本

| 项 | 免费额度 | 够多少 |
|---|---|---|
| Workers | 10 万请求/天 | 3 万台设备 × 每 30 分钟心跳 ≈ 4.8 万 |
| D1 | 500 万读/天、10 万写/天 | 心跳写约 10 万台次 |
| GitHub | 私有库免费 | 镜像回写每分钟 ≤ 数次 |

超出后 Workers $5/月，D1 $5/月起。

## 已知绕过面（上线前必须清楚）

1. `APP_SECRET` 在 APK 里，反编译可得 → 只能挡脚本小子，真正判定必须在服务端（本方案已如此）
2. 请求签名不防重放到自定义服务端，`nonce` 表已挡同码重放
3. 客户端可被 patch 跳过校验 → 关键功能（数据接口、题库、路线）也要带 token 鉴权，而不是只在 UI 层拦
4. 建议加固：APK 签名校验 + `SafetyNet/PlayIntegrity` 可选 + 资源加密；`system_server` 级 hook 不在本方案覆盖范围

## 常见坑

- `LICENSE_HMAC_KEY` 必须和 `卡密工具.py` 中的 `KEY` 逐字节相同，否则老卡全废
- `ED_PUB_RAW_B64` 是 32 字节裸公钥，不是 PEM、不是 PKCS8
- Android 12 及以下 JCA 没有 Ed25519，必须带 BouncyCastle，否则全部票据验签失败
- 设备号算法一旦上线就不能改，改了等于全量解绑
- `wrangler d1 execute` 走 `--remote`，不加只改本地
