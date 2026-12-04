# -*- coding: utf-8 -*-
"""CloudBase 云函数入口（HTTP 访问服务）
接口与 Worker / 自建版完全一致：
  GET  /v1/ping /v1/update /v1/banlist
  POST /v1/activate /v1/heartbeat /v1/admin
环境变量：
  ZD_HMAC_KEY       卡密签名 key（与卡密工具一致）
  ZD_APP_SECRET     客户端请求签名
  ZD_ADMIN_TOKEN    管理口令
  ZD_ED_PRIV        Ed25519 私钥 base64(PKCS8)
  ZD_ALLOW_LEGACY   1/0
  COS_SECRET_ID / COS_SECRET_KEY / COS_REGION / COS_BUCKET / COS_KEY
"""
import base64
import hmac
import json
import os

import zd_core as core
from store import build_store

STORE = None


def cfg():
    return {
        "hmac_key": os.environ.get("ZD_HMAC_KEY", ""),
        "app_secret": os.environ.get("ZD_APP_SECRET", ""),
        "admin_token": os.environ.get("ZD_ADMIN_TOKEN", ""),
        "ed_priv": os.environ.get("ZD_ED_PRIV", ""),
        "allow_legacy": os.environ.get("ZD_ALLOW_LEGACY", "1") == "1",
        "skew_ms": int(os.environ.get("ZD_SKEW_MS", "600000")),
    }


def resp(code, obj):
    return {"statusCode": code,
            "headers": {"content-type": "application/json; charset=utf-8",
                        "access-control-allow-origin": "*",
                        "access-control-allow-headers": "content-type,authorization",
                        "access-control-allow-methods": "POST,GET,OPTIONS"},
            "body": json.dumps(obj, ensure_ascii=False),
            "isBase64Encoded": False}


def handle(event):
    global STORE
    if STORE is None:
        STORE = build_store(os.environ)

    path = (event.get("path") or "/").rstrip("/") or "/"
    method = (event.get("httpMethod") or "POST").upper()
    if method == "OPTIONS":
        return resp(204, {})

    c = cfg()
    body_raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        body_raw = base64.b64decode(body_raw).decode("utf-8")
    try:
        body = json.loads(body_raw) if body_raw.strip() else {}
    except Exception:
        return resp(200, core.err("BAD_JSON", "请求体不是 JSON"))

    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    ip = (headers.get("x-forwarded-for", "").split(",")[0].strip()
          or headers.get("x-real-ip", "") or "0.0.0.0")
    ua = headers.get("user-agent", "")

    if path in ("/", "/v1/ping"):
        return resp(200, {"ok": True, "srv": core.now_ms(), "v": "cb-1.0.0"})

    st, etag = STORE.load()

    if path == "/v1/update":
        return resp(200, core.do_update(st, c))
    if path == "/v1/banlist":
        return resp(200, {"ok": True, "list": [{"scope": b["scope"], "value": b["value"]}
                                               for b in st.get("bans", [])]})

    if path == "/v1/activate":
        out, dirty = core.do_activate(st, body, ip, ua, c)
    elif path == "/v1/heartbeat":
        out, dirty = core.do_heartbeat(st, body, ip, c)
    elif path == "/v1/admin":
        token = headers.get("authorization", "").replace("Bearer ", "").strip()
        if not c["admin_token"] or not hmac.compare_digest(token, c["admin_token"]):
            return resp(401, core.err("NO_AUTH", "管理口令错误"))
        out, dirty = core.do_admin(st, body, c)
    else:
        return resp(404, core.err("NOT_FOUND", "路径不存在"))

    if dirty:
        if not STORE.save(st, etag):
            # 并发写冲突：重读重算一次
            st, etag = STORE.load()
            if path == "/v1/activate":
                out, dirty = core.do_activate(st, body, ip, ua, c)
            elif path == "/v1/heartbeat":
                out, dirty = core.do_heartbeat(st, body, ip, c)
            else:
                out, dirty = core.do_admin(st, body, c)
            if dirty:
                STORE.save(st, etag)
    return resp(200, out)


def main_handler(event, context):
    try:
        return handle(event)
    except Exception as e:
        return resp(500, core.err("SERVER", str(e)))
