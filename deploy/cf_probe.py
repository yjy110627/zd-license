# -*- coding: utf-8 -*-
"""Cloudflare Token 自检：告诉我这个 token 到底能干什么
用法：
    set CF_TOKEN=xxx
    python deploy/cf_probe.py
    python deploy/cf_probe.py --account 32位AccountID   # 指定账号后再测 Workers / D1 权限

输出会直接指出缺哪条权限，以及该去哪里补。
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.cloudflare.com/client/v4"


def call(tk, path, method="GET"):
    req = urllib.request.Request(API + path, method=method,
                                 headers={"authorization": "Bearer " + tk,
                                          "user-agent": "zd-probe/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", default=os.environ.get("CF_TOKEN", ""))
    ap.add_argument("--account", default=os.environ.get("CF_ACCOUNT", ""))
    a = ap.parse_args()
    if not a.token:
        sys.exit("缺 CF_TOKEN")

    tk = a.token.strip()
    print("token:", tk[:8] + "…" + tk[-4:], "（长度 %d）" % len(tk))

    c, js = call(tk, "/user/tokens/verify")
    st = (js.get("result") or {}).get("status")
    print("1 有效性:", st or js.get("errors"))
    if st != "active":
        sys.exit("token 无效或已过期")

    c, js = call(tk, "/accounts?per_page=50")
    accs = js.get("result") or []
    print("2 账号列表:", "%d 个" % len(accs))
    for x in accs:
        print("   ", x.get("id"), x.get("name"))
    if not accs:
        print("   → 缺 Account Settings:Read，或创建 token 时 Account Resources 没勾账号")

    acct = a.account or (accs[0]["id"] if accs else "")
    if not acct:
        print("\n结论：需要 Account ID 才能继续（32 位 hex，dash 地址栏里那串）")
        print("      或给 token 补 Account · Account Settings · Read 权限")
        return

    print("\n3 用账号", acct, "探测：")
    for name, path in (("Workers 脚本列表", "/accounts/%s/workers/scripts" % acct),
                       ("D1 数据库列表", "/accounts/%s/d1/database" % acct),
                       ("账号详情", "/accounts/%s" % acct)):
        c, js = call(tk, path)
        ok = js.get("success")
        err = "" if ok else json.dumps(js.get("errors", []), ensure_ascii=False)[:120]
        print("   %-14s HTTP %s  %s %s" % (name, c, "OK" if ok else "FAIL", err))

    print("\n4 判定：Workers + D1 两项都 OK 就能直接跑 deploy/deploy_cf.py")


if __name__ == "__main__":
    main()
