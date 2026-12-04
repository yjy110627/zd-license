# -*- coding: utf-8 -*-
"""CloudBase 版本地自测（不连云，用本地文件当存储，验证业务逻辑）
运行： python cloudbase/test_local.py
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

sk = Ed25519PrivateKey.generate()
der = sk.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                       serialization.NoEncryption())
pub = sk.public_key()

SECRET = secrets.token_hex(32)
ADMIN = secrets.token_hex(16)
STATE = os.path.join(tempfile.gettempdir(), "zd_cb_test_state.json")
if os.path.exists(STATE):
    os.remove(STATE)

os.environ.update({
    "ZD_STORE": "local", "ZD_STATE_FILE": STATE,
    "ZD_HMAC_KEY": "zd-pay-2026-v1-secret-32bytes!",
    "ZD_APP_SECRET": SECRET, "ZD_ADMIN_TOKEN": ADMIN,
    "ZD_ED_PRIV": base64.b64encode(der).decode(), "ZD_ALLOW_LEGACY": "1",
})

import index  # noqa: E402
import zd_core  # noqa: E402

ok = bad = 0
DEV = "CLOUDBASE0000001"
DEV2 = "CLOUDBASE0000002"


def call(path, body=None, method="POST", token=None):
    ev = {"path": path, "httpMethod": method, "body": json.dumps(body or {}),
          "headers": {"user-agent": "test", "x-forwarded-for": "1.2.3.4"},
          "isBase64Encoded": False}
    if token:
        ev["headers"]["authorization"] = "Bearer " + token
    r = index.main_handler(ev, None)
    return r["statusCode"], json.loads(r["body"])


def check(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  PASS", name, extra)
    else:
        bad += 1
        print("  FAIL", name, extra)


def sig(kind, *fields):
    msg = "\n".join([kind] + [str(f) for f in fields])
    return hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()


def activate(code, dev):
    ts = int(time.time() * 1000)
    n = secrets.token_hex(12)
    return call("/v1/activate", {"code": code, "device": dev, "ver": 20103, "ts": ts,
                                 "nonce": n, "sig": sig("activate", code, dev, 20103, ts, n)})


def hb(token, dev):
    ts = int(time.time() * 1000)
    n = secrets.token_hex(12)
    return call("/v1/heartbeat", {"token": token, "device": dev, "ver": 20103, "ts": ts,
                                  "nonce": n, "sig": sig("heartbeat", token, dev, 20103, ts, n)})


print("1 基础")
c, j = call("/v1/ping", method="GET")
check("ping", c == 200 and j["ok"])
c, j = call("/v1/admin", {"op": "stats"})
check("无口令 401", c == 401 and j["e"] == "NO_AUTH")

print("2 出卡")
c, j = call("/v1/admin", {"op": "gen", "count": 2, "days": 30}, token=ADMIN)
check("gen", c == 200 and j["ok"] and len(j["codes"]) == 2, (j.get("codes") or [""])[0])
code = j["codes"][0].replace("-", "")
code2 = j["codes"][1].replace("-", "")

print("3 激活")
c, j = activate(code, DEV)
check("激活", j.get("ok"), j.get("msg", ""))
canon = "A1|%s|%s|%d|%s|%d" % (code, DEV, j["exp"], j["token"], j["srv"])
try:
    pub.verify(bytes.fromhex(j["sig"]), canon.encode())
    good = True
except Exception:
    good = False
check("Ed25519 验签", good)

print("4 防重放与签名")
ts = j["srv"]
n = secrets.token_hex(8)
c, r1 = call("/v1/activate", {"code": code, "device": DEV, "ver": 20103, "ts": ts,
                              "nonce": n, "sig": sig("activate", code, DEV, 20103, ts, n)})
c, r2 = call("/v1/activate", {"code": code, "device": DEV, "ver": 20103, "ts": ts,
                              "nonce": n, "sig": sig("activate", code, DEV, 20103, ts, n)})
check("nonce 重放", r2.get("e") == "REPLAY", str(r2.get("e")))
c, r3 = call("/v1/activate", {"code": code, "device": DEV, "ver": 20103, "ts": ts,
                              "nonce": secrets.token_hex(8), "sig": "00" * 32})
check("错签名", r3.get("e") == "BAD_SIG", str(r3.get("e")))

print("5 心跳")
c, h = hb(j["token"], DEV)
check("心跳", h.get("ok"), h.get("msg", ""))
check("带 update 字段", isinstance(h.get("update"), dict))

print("6 封禁")
call("/v1/admin", {"op": "ban", "scope": "device", "value": DEV, "reason": "test"}, token=ADMIN)
c, h2 = hb(j["token"], DEV)
check("封禁后心跳 BANNED", h2.get("e") == "BANNED", str(h2.get("msg")))
call("/v1/admin", {"op": "unban", "scope": "device", "value": DEV}, token=ADMIN)
c, h3 = hb(j["token"], DEV)
check("解封恢复", h3.get("ok"), h3.get("msg", ""))

print("7 换设备 / 作废")
c, a2 = activate(code, DEV2)
check("换设备 CODE_USED", a2.get("e") == "CODE_USED", str(a2.get("e")))
call("/v1/admin", {"op": "ban", "scope": "code", "value": code2, "reason": "退款"}, token=ADMIN)
c, a3 = activate(code2, DEV2)
check("作废卡 BANNED", a3.get("e") == "BANNED", str(a3.get("e")))

print("8 更新与统计")
call("/v1/admin", {"op": "setupdate", "versionCode": 20104, "versionName": "2.01.04",
                   "url": "https://x/a.apk", "sha256": "ab" * 32, "note": "t"}, token=ADMIN)
c, u = call("/v1/update", method="GET")
check("update 下发", u["update"]["versionCode"] == 20104, u["update"].get("versionName"))
c, s = call("/v1/admin", {"op": "stats"}, token=ADMIN)
check("stats", s["ok"], "cards=%s active=%s" % (s.get("cards"), s.get("active")))

print("\n结果: %d 通过, %d 失败" % (ok, bad))
sys.exit(0 if bad == 0 else 1)
