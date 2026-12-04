# -*- coding: utf-8 -*-
"""把免费域名绑到已部署的 Worker（没域名也能用，dpdns.org 之类免费二级域名）
用法：
    set CF_KEY=... ; set CF_EMAIL=...
    python deploy/bind_domain.py --domain zd-lic.dpdns.org
    python deploy/bind_domain.py --domain zd-lic.dpdns.org --check-only

做三件事：
    1 在 Cloudflare 添加站点，打印要填到域名商的 NS
    2 NS 生效后把 lic.<域名> 绑到 Worker（custom domain）
    3 检查 https://lic.<域名>/v1/ping
"""
import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

ACC = os.environ.get("CF_ACCOUNT", "0c3773d697ff8430b7c6faa56303bb47")
KEY = os.environ.get("CF_KEY", "")
EMAIL = os.environ.get("CF_EMAIL", "")
WORKER = "zd-license"


def api(path, method="GET", body=None):
    req = urllib.request.Request(
        "https://api.cloudflare.com/client/v4" + path, method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"x-auth-key": KEY, "x-auth-email": EMAIL,
                 "content-type": "application/json", "user-agent": "zd-bind/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def find_zone(name):
    c, js = api("/zones?name=%s" % name)
    for z in (js.get("result") or []):
        if z.get("name") == name:
            return z
    return None


def ensure_zone(name):
    z = find_zone(name)
    if z:
        print("站点已在 Cloudflare:", z["name"], z["id"])
        return z
    c, js = api("/zones", "POST", {"name": name, "account": {"id": ACC}, "type": "full"})
    if c not in (200, 201):
        print("添加站点失败:", json.dumps(js.get("errors"), ensure_ascii=False))
        sys.exit(1)
    z = js["result"]
    print("已添加站点:", z["name"], z["id"])
    return z


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", required=True, help="例如 zd-lic.dpdns.org")
    ap.add_argument("--host", default="", help="对外主机名，默认 lic.<domain>")
    ap.add_argument("--check-only", action="store_true")
    a = ap.parse_args()
    if not KEY:
        sys.exit("缺 CF_KEY")

    host = a.host or ("lic." + a.domain)

    if a.check_only:
        try:
            with urllib.request.urlopen("https://%s/v1/ping" % host, timeout=20) as r:
                print("OK", r.status, r.read().decode()[:120])
        except Exception as e:
            print("未通:", e)
        return

    z = ensure_zone(a.domain)
    ns = z.get("name_servers") or []
    status = z.get("status")
    print("站点状态:", status)
    if ns:
        print("把域名商的 NS 改成这两条：")
        for x in ns:
            print("   " + x)

    if status != "active":
        print("\nNS 还没生效，等 5 分钟到 2 小时后重跑：")
        print("   python deploy/bind_domain.py --domain %s" % a.domain)
        return

    c, js = api("/accounts/%s/workers/domains" % ACC, "PUT",
                {"zone_id": z["id"], "hostname": host, "service": WORKER, "environment": "production"})
    if c not in (200, 201):
        print("绑定失败:", json.dumps(js.get("errors"), ensure_ascii=False))
        sys.exit(1)
    print("已绑定:", host, "→", WORKER)

    for i in range(20):
        try:
            with urllib.request.urlopen("https://%s/v1/ping" % host, timeout=10) as r:
                print("自检通过:", r.status, r.read().decode()[:120])
                print("\n客户端 API 常量填： https://%s" % host)
                return
        except Exception:
            time.sleep(6)
    print("已绑定但暂未通，通常再等 1-5 分钟；用 --check-only 复查")


if __name__ == "__main__":
    main()
