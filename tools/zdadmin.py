# -*- coding: utf-8 -*-
"""zd-license 管理端 CLI（走 /v1/admin）
用法：
  set ZD_API=https://zd-license.xxx.workers.dev
  set ZD_TOKEN=<ADMIN_TOKEN>

  python zdadmin.py gen  --days 30 --count 50 --csv 卡密.csv
  python zdadmin.py gen  --days 30 --count 1  --device 422A603F5F7DD368
  python zdadmin.py ban  --device 422A603F5F7DD368 --reason 共享账号
  python zdadmin.py ban  --code ZD-05QGFPS6DE-8QHTD6S --reason 退款
  python zdadmin.py ban  --ip 1.2.3.4 --reason 扫号
  python zdadmin.py unban --device 422A603F5F7DD368
  python zdadmin.py bind --code ZD-... --device 422A603F5F7DD368
  python zdadmin.py unbind --code ZD-...
  python zdadmin.py lookup --q ZD-...
  python zdadmin.py stats
  python zdadmin.py update --versionCode 20104 --versionName 2.01.04 --min 20103 --url https://... --note 修复
"""
import argparse
import csv
import json
import os
import sys
import urllib.request

API = os.environ.get("ZD_API", "https://zd-license.example.workers.dev").rstrip("/")
TOK = os.environ.get("ZD_TOKEN", "")


def call(payload, timeout=20):
    req = urllib.request.Request(
        API + "/v1/admin",
        data=json.dumps(payload).encode(),
        headers={
            "content-type": "application/json",
            "authorization": "Bearer " + TOK,
            "user-agent": "zdadmin/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def die(js):
    print("失败:", js.get("e"), js.get("msg"))
    sys.exit(1)


def cmd_gen(a):
    js = call({"op": "gen", "days": a.days, "count": a.count,
               "device": a.device or "", "note": a.note or ""})
    if not js.get("ok"):
        die(js)
    codes = js["codes"]
    print("共 %d 条，%d 天%s" % (len(codes), a.days,
          ("，绑定 " + a.device.upper()) if a.device else "，通用码"))
    for c in codes:
        print("  " + c)
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["卡密", "天数", "绑定设备", "导出时间"])
            import datetime as dt
            now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for c in codes:
                w.writerow([c, a.days, (a.device or "").upper(), now])
        print("已写出 " + a.csv)


def cmd_ban(a):
    scope = "device" if a.device else "code" if a.code else "ip"
    value = a.device or a.code or a.ip
    js = call({"op": "ban", "scope": scope, "value": value, "reason": a.reason or ""})
    if not js.get("ok"):
        die(js)
    print("已封禁 %s=%s（客户端下次心跳即锁）" % (scope, value))


def cmd_unban(a):
    scope = "device" if a.device else "code" if a.code else "ip"
    value = a.device or a.code or a.ip
    js = call({"op": "unban", "scope": scope, "value": value})
    if not js.get("ok"):
        die(js)
    print("已解封 %s=%s" % (scope, value))


def cmd_bind(a):
    js = call({"op": "bind", "code": a.code, "device": a.device})
    if not js.get("ok"):
        die(js)
    print("已改绑:", js)


def cmd_unbind(a):
    js = call({"op": "unbind", "code": a.code})
    if not js.get("ok"):
        die(js)
    print("已解绑:", js["code"])


def cmd_lookup(a):
    js = call({"op": "lookup", "q": a.q})
    if not js.get("ok"):
        die(js)
    print(json.dumps(js, ensure_ascii=False, indent=2))


def cmd_stats(_a):
    js = call({"op": "stats"})
    if not js.get("ok"):
        die(js)
    print("卡密总量 %-6d 已激活 %-6d 库存 %-6d" % (js["cards"], js["active"], js["stock"]))
    print("设备总量 %-6d 封禁   %-6d 24h心跳 %-6d" % (js["devices"], js["banned"], js["hb24h"]))


def cmd_update(a):
    js = call({"op": "setupdate", "versionCode": a.versionCode, "versionName": a.versionName,
               "minVersionCode": a.min, "force": a.force, "url": a.url, "note": a.note})
    if not js.get("ok"):
        die(js)
    print("已更新:", js["update"])


def main():
    if not TOK:
        print("先设置环境变量 ZD_TOKEN（服务端 ADMIN_TOKEN），ZD_API 可选")
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gen"); g.add_argument("--days", type=int, default=30)
    g.add_argument("--count", type=int, default=1); g.add_argument("--device", default="")
    g.add_argument("--csv", default=""); g.add_argument("--note", default="")
    g.set_defaults(fn=cmd_gen)

    for name, fn in (("ban", cmd_ban), ("unban", cmd_unban)):
        s = sub.add_parser(name); s.add_argument("--device"); s.add_argument("--code")
        s.add_argument("--ip"); s.add_argument("--reason", default=""); s.set_defaults(fn=fn)

    s = sub.add_parser("bind"); s.add_argument("--code", required=True)
    s.add_argument("--device", required=True); s.set_defaults(fn=cmd_bind)
    s = sub.add_parser("unbind"); s.add_argument("--code", required=True); s.set_defaults(fn=cmd_unbind)
    s = sub.add_parser("lookup"); s.add_argument("--q", required=True); s.set_defaults(fn=cmd_lookup)
    s = sub.add_parser("stats"); s.set_defaults(fn=cmd_stats)
    s = sub.add_parser("update"); s.add_argument("--versionCode", type=int, required=True)
    s.add_argument("--versionName", required=True); s.add_argument("--min", type=int, default=0)
    s.add_argument("--url", default=""); s.add_argument("--note", default="")
    s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_update)

    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
