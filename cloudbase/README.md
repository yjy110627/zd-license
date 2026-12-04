# CloudBase 云函数版（腾讯云，国内直连，免费额度）

接口与 Worker / 自建版完全一致，客户端只改 `API` 常量。本地自测 15 项全通过（`python test_local.py`）。

## 结构

| 文件 | 作用 |
|---|---|
| `zd_core.py` | 纯业务逻辑：卡密算法、激活、心跳、封禁、统计（与 HTTP/存储无关） |
| `store.py` | 状态存储：`LocalStore`（测试）/ `CosStore`（云上，存一个 JSON 对象） |
| `index.py` | 云函数入口 `main_handler(event, context)`，路由 + 鉴权 |
| `test_local.py` | 本地 15 项自测 |
| `打包.py` | 打 zip 上传用 |

## 一、开通（微信扫码，免费额度内不扣费）

1. https://console.cloud.tencent.com/tcb → **新建环境**，计费方式选 **按量计费**（有免费额度），地域选上海/广州
2. 环境创建后进入 **云存储**，点开通 —— 会自动建一个 COS 桶，记下 **桶名** 和 **地域**
3. 访问管理 → **API 密钥管理** → 新建密钥，记下 SecretId / SecretKey

## 二、部署云函数

1. 云函数 → **新建云函数** → 运行环境 **Python 3.9** → 函数名 `zd-license`
2. 上传方式选 **上传 ZIP 包**，用这个命令打包：

```bash
cd cloudbase
python 打包.py          # 生成 zd-license.zip
```

3. 函数配置 → 环境变量（全部必填）：

| 变量 | 值 |
|---|---|
| ZD_HMAC_KEY | `zd-pay-2026-v1-secret-32bytes!` |
| ZD_APP_SECRET | `deploy/../server-py/zd.env` 里的 ZD_APP_SECRET |
| ZD_ADMIN_TOKEN | 同上 ZD_ADMIN_TOKEN |
| ZD_ED_PRIV | 同上 ZD_ED_PRIV（base64 PKCS8） |
| ZD_ALLOW_LEGACY | `1` |
| COS_SECRET_ID | 步骤 1.3 的 SecretId |
| COS_SECRET_KEY | 步骤 1.3 的 SecretKey |
| COS_REGION | 例如 `ap-shanghai` |
| COS_BUCKET | 云存储桶名，例如 `636f-xxx-1300000000` |
| COS_KEY | `zd-license/state.json` |

4. 依赖：在云函数「层」里加一层，requirements 用 `cloudbase/requirements.txt`；或者直接用「在线依赖安装」填 `cryptography cos-python-sdk-v5`

## 三、开启 HTTP 访问

云函数 → **HTTP 访问服务** → 新增路径 `/` → 绑定函数 `zd-license` → 环境 ID 前缀就是域名：

```
https://<环境ID>-<随机>.ap-shanghai.app.tcloudbase.com
```

把这个地址填进客户端：

```java
public static final String API = "https://xxx.ap-shanghai.app.tcloudbase.com";
```

自检：

```bash
python deploy/selfcheck.py --api https://<你的域名> --admin <ADMIN_TOKEN> --secret <APP_SECRET>
```

## 四、成本

| 项 | 免费额度 | 20 人用量 |
|---|---|---|
| 云函数调用 | 100 万次/月 | ≈ 3 万次/月 |
| 云函数资源 | 40 万 GBs/月 | ≈ 600 GBs |
| COS 存储 | 50GB / 6 个月 | 状态文件 < 1MB |
| COS 请求 | 按量，几分钱 | 20 人 × 48 次/天 ≈ 3 万次/月 |

实际月账单基本为 0，即使超也在一两块钱内。

## 五、和我这边的关系

三套后端（Worker / CloudBase / 自建 `server-py`）共用同一套卡密算法、同一套密钥、同一套接口。
今天用 CloudBase，明天搬到服务器，客户端改一行 `API`，卡密不用重发。

状态导出：COS 里那个 `zd-license/state.json` 就是全部数据，下载下来即可迁移。
