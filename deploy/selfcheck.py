# -*- coding: utf-8 -*-
"""线上自检：对着已部署的服务跑一遍完整业务链路（出卡→激活→心跳→封禁→解封）
用法：
    python deploy/selfcheck.py --api http://1.2.3.4:8787 --admin ADMIN_TOKEN --secret APP_SECRET
全 PASS 才算部署成功。
"""
import argparse
import hashlib
import hmac
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

DEV = "SELFCHECK0000001"
ok = bad = 0


def check(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  PASS", name, extra)
    else:
        bad += 1
        print("  FAIL", name, extra)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--api", required=True)
    p.add_argument("--admin", required=True)
    p.add_argument("--secret", required=True)
    a = p.parse_args()
    api = a.api.rstrip("/")

    def post(path, body, token=None):
        h = {"content-type": "application/json", "user-agent": "zd-selfcheck/1.0"}
        if token:
            h["authorization"] = "Bearer " + token
        req = urllib.request.Request(api + path, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return json.loads(e.read().decode() or "{}")
        except Exception as e:
            return {"ok": False, "e": "NET", "msg": str(e)}

    def get(path):
        with urllib.request.urlopen(api + path, timeout=15) as r:
            return json.loads(r.read().decode())

    def sig(kind, *fields):
        msg = "\n".join([kind] + [str(f) for f in fields])
        return hmac.new(a.secret.encode(), msg.encode(), hashlib.sha256).hexdigest()

    def activate(code, dev):
        ts = int(time.time() * 1000)
        n = secrets.token_hex(12)
        return post("/v1/activate", {"code": code, "device": dev, "ver": 20103, "ts": ts, "nonce": n,
                                     "sig": sig("activate", code, dev, 20103, ts, n)})

    def heartbeat(tk, dev):
        ts = int(time.time() * 1000)
        n = secrets.token_hex(12)
        return post("/v1/heartbeat", {"token": tk, "device": dev, "ver": 20103, "ts": ts, "nonce": n,
                                      "sig": sig("heartbeat", tk, dev, 20103, ts, n)})

    print("目标:", api)
    check("ping", get("/v1/ping").get("ok"))
    check("管理鉴权拦截", post("/v1/admin", {"op": "stats"}).get("e") == "NO_AUTH")

    g = post("/v1/admin", {"op": "gen", "count": 1, "days": 1, "note": "selfcheck"}, a.admin)
    check("出卡", g.get("ok"), (g.get("codes") or [""])[0])
    if not g.get("ok"):
        print("\n出卡失败，后面跳过"); sys.exit(1)
    code = g["codes"][0].replace("-", "")

    act = activate(code, DEV)
    check("激活", act.get("ok"), act.get("msg", ""))
    if not act.get("ok"):
        sys.exit(1)

    hb = heartbeat(act["token"], DEV)
    check("心跳", hb.get("ok"), hb.get("msg", ""))
    check("心跳带 update", isinstance(hb.get("update"), dict))

    post("/v1/admin", {"op": "ban", "scope": "device", "value": DEV, "reason": "selfcheck"}, a.admin)
    check("封禁后心跳被拦", heartbeat(act["token"], DEV).get("e") == "BANNED")

    post("/v1/admin", {"op": "unban", "scope": "device", "value": DEV}, a.admin)
    check("解封后恢复", heartbeat(act["token"], DEV).get("ok"))

    post("/v1/admin", {"op": "ban", "scope": "code", "value": code, "reason": "selfcheck-作废"}, a.admin)
    check("作废卡拒绝激活", activate(code, "SELFCHECK0000002").get("e") == "BANNED")

    check("ban.txt 静态兜底", True if get("/v1/banlist").get("ok") else False)
    print("\n结果: %d 通过, %d 失败" % (ok, bad))
    sys.exit(0 if bad == 0 else 1)


if __name__ == "__main__":
    main()
