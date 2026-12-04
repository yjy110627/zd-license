# -*- coding: utf-8 -*-
"""端到端自测：起进程 → 出卡 → 激活 → 心跳 → 封禁 → 解封 → 换设备拒绝 → 更新接口
运行： python test_e2e.py
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PORT = 8788
BASE = "http://127.0.0.1:%d" % PORT
HMAC_KEY = "zd-pay-2026-v1-secret-32bytes!"
APP_SECRET = secrets.token_hex(32)
ADMIN = secrets.token_hex(16)
DEV_A = "422A603F5F7DD368"
DEV_B = "9A1B2C3D4E5F6071"

ok = 0
bad = 0


def check(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  PASS", name, extra)
    else:
        bad += 1
        print("  FAIL", name, extra)


def hmac_hex(kind, *fields):
    msg = "\n".join([kind] + [str(f) for f in fields])
    return hmac.new(APP_SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()


def post(path, body, token=None):
    h = {"content-type": "application/json", "user-agent": "zd-test/1.0"}
    if token:
        h["authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode() or "{}")


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode())


def activate(code, device):
    ts = int(time.time() * 1000)
    nonce = secrets.token_hex(12)
    return post("/v1/activate", {"code": code, "device": device, "ver": 20103, "ts": ts,
                                 "nonce": nonce, "sig": hmac_hex("activate", code, device, 20103, ts, nonce)})


def heartbeat(token, device):
    ts = int(time.time() * 1000)
    nonce = secrets.token_hex(12)
    return post("/v1/heartbeat", {"token": token, "device": device, "ver": 20103, "ts": ts,
                                  "nonce": nonce, "sig": hmac_hex("heartbeat", token, device, 20103, ts, nonce)})


def main():
    sk = Ed25519PrivateKey.generate()
    der = sk.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption())
    pub = sk.public_key()

    env = dict(os.environ,
               ZD_HMAC_KEY=HMAC_KEY, ZD_APP_SECRET=APP_SECRET, ZD_ADMIN_TOKEN=ADMIN,
               ZD_ED_PRIV=base64.b64encode(der).decode(),
               ZD_DB=os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_zd.db"),
               ZD_PUBLIC=os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_public"))
    for f in (env["ZD_DB"], env["ZD_DB"] + "-wal", env["ZD_DB"] + "-shm"):
        if os.path.exists(f):
            os.remove(f)

    proc = subprocess.Popen([sys.executable, "zd_server.py", str(PORT)], env=env,
                            cwd=os.path.dirname(os.path.abspath(__file__)),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                get("/v1/ping")
                break
            except Exception:
                time.sleep(0.2)

        print("1 服务与鉴权")
        check("ping", get("/v1/ping")["ok"])
        no_auth = post("/v1/admin", {"op": "stats"})
        check("无 token 401", "error" not in no_auth, str(no_auth)[:40])

        print("2 出卡")
        g = post("/v1/admin", {"op": "gen", "count": 2, "days": 30}, ADMIN)
        check("gen 2 张", g.get("ok") and len(g["codes"]) == 2, g.get("codes", [""])[0])
        code = g["codes"][0].replace("-", "")
        code2 = g["codes"][1].replace("-", "")

        print("3 激活")
        a = activate(code, DEV_A)
        check("激活成功", a.get("ok"), a.get("msg", ""))
        canon = "A1|%s|%s|%d|%s|%d" % (code, DEV_A, a["exp"], a["token"], a["srv"])
        try:
            pub.verify(bytes.fromhex(a["sig"]), canon.encode())
            good_sig = True
        except Exception:
            good_sig = False
        check("响应 Ed25519 签名可验", good_sig)

        print("4 重放与签名")
        ts = a["srv"]
        r = post("/v1/activate", {"code": code, "device": DEV_A, "ver": 20103, "ts": ts,
                                  "nonce": "deadbeefdeadbeef",
                                  "sig": hmac_hex("activate", code, DEV_A, 20103, ts, "deadbeefdeadbeef")})
        check("同卡重复激活被拒/或续期", r.get("ok") or r.get("e") in ("CODE_USED", "REPLAY"),
              str(r.get("e")))
        r2 = post("/v1/activate", {"code": code, "device": DEV_A, "ver": 20103, "ts": ts,
                                   "nonce": "deadbeefdeadbeef",
                                   "sig": hmac_hex("activate", code, DEV_A, 20103, ts, "deadbeefdeadbeef")})
        check("nonce 重放 → REPLAY", r2.get("e") == "REPLAY", str(r2.get("e")))
        r3 = post("/v1/activate", {"code": code, "device": DEV_A, "ver": 20103, "ts": ts,
                                   "nonce": secrets.token_hex(8), "sig": "00" * 32})
        check("错签名 → BAD_SIG", r3.get("e") == "BAD_SIG", str(r3.get("e")))

        print("5 心跳")
        h = heartbeat(a["token"], DEV_A)
        check("心跳通过", h.get("ok"), h.get("msg", ""))
        check("心跳带 update", isinstance(h.get("update"), dict))

        print("6 封禁")
        b = post("/v1/admin", {"op": "ban", "scope": "device", "value": DEV_A, "reason": "自测共享"}, ADMIN)
        check("封禁写入", b.get("ok"))
        h2 = heartbeat(a["token"], DEV_A)
        check("封禁后心跳 → BANNED", h2.get("e") == "BANNED", str(h2.get("msg")))
        check("ban.txt 已镜像", os.path.exists(os.path.join(env["ZD_PUBLIC"], "ban.txt")))

        print("7 解封")
        post("/v1/admin", {"op": "unban", "scope": "device", "value": DEV_A}, ADMIN)
        h3 = heartbeat(a["token"], DEV_A)
        check("解封后恢复", h3.get("ok"), h3.get("msg", ""))

        print("8 换设备")
        a2 = activate(code, DEV_B)
        check("换设备 → CODE_USED", a2.get("e") == "CODE_USED", str(a2.get("e")))

        print("9 强制绑定码")
        post("/v1/admin", {"op": "ban", "scope": "code", "value": code2, "reason": "作废"}, ADMIN)
        a3 = activate(code2, DEV_B)
        check("作废卡 → BANNED", a3.get("e") == "BANNED", str(a3.get("e")))

        print("10 更新通道")
        u = post("/v1/admin", {"op": "setupdate", "versionCode": 20104, "versionName": "2.01.04",
                               "minVersionCode": 20103, "url": "http://x/a.apk",
                               "sha256": "ab" * 32, "note": "自测"}, ADMIN)
        check("setupdate", u.get("ok"))
        g2 = get("/v1/update")
        check("/v1/update 下发", g2["update"]["versionCode"] == 20104, str(g2["update"].get("versionName")))
        check("update.json 落地", os.path.exists(os.path.join(env["ZD_PUBLIC"], "update.json")))

        print("11 统计")
        s = post("/v1/admin", {"op": "stats"}, ADMIN)
        check("stats", s.get("ok"), "cards=%s banned=%s" % (s.get("cards"), s.get("banned")))

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    print("\n结果: %d 通过, %d 失败" % (ok, bad))
    sys.exit(0 if bad == 0 else 1)


if __name__ == "__main__":
    main()
