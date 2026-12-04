# -*- coding: utf-8 -*-
"""直接往 D1 灌数据（不经过 Worker，网络到不了 workers.dev 时也能用）
用法：
    set CF_KEY=... ; set CF_EMAIL=... 
    python deploy/seed_d1.py --db 33e952c9-... --count 10 --days 30
    python deploy/seed_d1.py --db ... --update-json update.json
"""
import argparse
import datetime as dt
import hashlib
import hmac
import json
import os
import sys
import urllib.request

ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
KEY = b"zd-pay-2026-v1-secret-32bytes!"
EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)


def b32(v, w):
    return "".join(ALPHA[(v >> (5 * (w - 1 - i))) & 31] for i in range(w))


def tag_of(payload):
    s = hmac.new(KEY, ("ZD" + payload).encode(), hashlib.sha256).digest()
    v = ((s[0] << 32) | (s[1] << 24) | (s[2] << 16) | (s[3] << 8) | s[4]) >> 5
    return b32(v & 0x7FFFFFFFF, 7)


def make_code(days, serial, dev=0):
    p = b32((days << 34) | (serial << 20) | dev, 10)
    return "ZD" + p + tag_of(p)


def fmt(c):
    return "%s-%s-%s" % (c[:2], c[2:12], c[12:19])


def d1(acc, db, key, email, sql, params=None):
    body = json.dumps({"sql": sql, "params": params or []}).encode()
    req = urllib.request.Request(
        "https://api.cloudflare.com/client/v4/accounts/%s/d1/database/%s/query" % (acc, db),
        data=body, method="POST",
        headers={"x-auth-key": key, "x-auth-email": email,
                 "content-type": "application/json", "user-agent": "zd-seed/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.read().decode()[:300])
        raise SystemExit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default=os.environ.get("CF_ACCOUNT", "0c3773d697ff8430b7c6faa56303bb47"))
    ap.add_argument("--db", required=True)
    ap.add_argument("--key", default=os.environ.get("CF_KEY", ""))
    ap.add_argument("--email", default=os.environ.get("CF_EMAIL", "1978447202@qq.com"))
    ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--serial-start", type=int, default=0)
    ap.add_argument("--update-json", default="")
    ap.add_argument("--csv", default="")
    a = ap.parse_args()
    if not a.key:
        sys.exit("缺 CF_KEY")

    if a.count:
        mx = d1(a.account, a.db, a.key, a.email, "SELECT COALESCE(MAX(serial),0) AS s FROM cards")
        start = a.serial_start or (mx["result"][0]["results"][0]["s"] + 1)
        now = int(dt.datetime.now().timestamp() * 1000)
        codes = []
        for i in range(a.count):
            serial = start + i
            code = make_code(a.days, serial, 0)
            d1(a.account, a.db, a.key, a.email,
               "INSERT OR REPLACE INTO cards(code,serial,days,dev_hash,exp_ms,status,note,created_ms) "
               "VALUES(?,?,?,?,0,'stock','seed',?)", [code, serial, a.days, 0, now])
            codes.append(fmt(code))
        print("已写入 %d 张 %d 天卡，流水 %d-%d" % (a.count, a.days, start, start + a.count - 1))
        for c in codes:
            print("  " + c)
        if a.csv:
            import csv
            with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["卡密", "天数", "流水号"])
                for i, c in enumerate(codes):
                    w.writerow([c, a.days, start + i])
            print("CSV:", a.csv)

    if a.update_json:
        upd = json.load(open(a.update_json, encoding="utf-8"))
        d1(a.account, a.db, a.key, a.email,
           "INSERT OR REPLACE INTO meta(k,v) VALUES('update',?)",
           [json.dumps(upd, ensure_ascii=False)])
        print("meta.update 已写入:", upd.get("versionName"))

    st = d1(a.account, a.db, a.key, a.email, "SELECT COUNT(*) AS n FROM cards")
    print("卡密总数:", st["result"][0]["results"][0]["n"])


if __name__ == "__main__":
    main()
