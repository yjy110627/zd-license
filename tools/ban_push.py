# -*- coding: utf-8 -*-
"""封禁快照维护：改 ban.txt 并推送（GitHub API，不需要 git）
用法：
    set GH_TOKEN=ghp_xxx
    python tools/ban_push.py add --device 422A603F5F7DD368 --reason 共享账号
    python tools/ban_push.py add --code ZD-05QGFPS6DE-8QHTD6S --reason 退款
    python tools/ban_push.py del --device 422A603F5F7DD368
    python tools/ban_push.py list
    python tools/ban_push.py push          # 只把本地 bans.txt 推上去

文件格式（客户端认这个）：
    D:422A603F5F7DD368   # 共享账号
    C:ZD05QGFPS6DE8QHTD6S
    I:1.2.3.4
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bans.txt")


def api(method, path, token, body=None):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"authorization": "Bearer " + token,
                                          "accept": "application/vnd.github+json",
                                          "user-agent": "zd-ban/1.0",
                                          "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, (json.loads(r.read().decode() or "{}") if r.length != 0 else {})
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]


def load_remote(token, repo):
    code, js = api("GET", "/repos/%s/contents/ban.txt" % repo, token)
    if code == 200 and isinstance(js, dict) and js.get("content"):
        return base64.b64decode(js["content"]).decode(), js["sha"]
    return "", None


def parse(text):
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        body, _, reason = s.partition("#")
        body = body.strip()
        if len(body) > 2 and body[1] == ":":
            rows.append({"tag": body[0].upper(), "value": body[2:].strip().upper(),
                         "reason": reason.strip()})
    return rows


def render(rows):
    out = ["# zd ban list   D:设备  C:卡密  I:IP", "# 客户端每小时/每次启动拉一次，命中即锁"]
    for r in rows:
        out.append("%s:%s%s" % (r["tag"], r["value"], ("   # " + r["reason"]) if r["reason"] else ""))
    return "\n".join(out) + "\n"


def push(token, repo, text, msg):
    _, cur = api("GET", "/repos/%s/contents/ban.txt" % repo, token)
    sha = cur.get("sha") if isinstance(cur, dict) else None
    body = {"message": msg, "content": base64.b64encode(text.encode()).decode(), "branch": "main"}
    if sha:
        body["sha"] = sha
    code, js = api("PUT", "/repos/%s/contents/ban.txt" % repo, token, body)
    print(("推送成功 %s" % msg) if code in (200, 201) else ("推送失败 %s %s" % (code, js)))
    with open(LOCAL, "w", encoding="utf-8") as f:
        f.write(text)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--token", default=os.environ.get("GH_TOKEN", ""))
    p.add_argument("--repo", default="yjy110627/zd-license")
    sub = p.add_subparsers(dest="cmd", required=True)

    for name in ("add", "del"):
        s = sub.add_parser(name)
        s.add_argument("--device"); s.add_argument("--code"); s.add_argument("--ip")
        s.add_argument("--reason", default="")
        s.set_defaults(fn=name)

    s = sub.add_parser("list"); s.set_defaults(fn="list")
    s = sub.add_parser("push"); s.set_defaults(fn="push")

    a = p.parse_args()
    if not a.token:
        sys.exit("缺 GH_TOKEN")

    remote, _ = load_remote(a.token, a.repo)
    rows = parse(remote) if remote else parse(open(LOCAL, encoding="utf-8").read() if os.path.exists(LOCAL) else "")

    if a.cmd == "list":
        print("共 %d 条封禁" % len(rows))
        for r in rows:
            print("  %s:%s %s" % (r["tag"], r["value"], r["reason"]))
        return

    if a.cmd == "push":
        push(a.token, a.repo, render(rows), "ban: manual push")
        return

    tag = "D" if getattr(a, "device", None) else "C" if getattr(a, "code", None) else "I"
    raw = getattr(a, "device", None) or getattr(a, "code", None) or getattr(a, "ip", None) or ""
    val = raw.strip().upper()
    if tag == "C":
        val = "".join(c for c in val if c.isalnum())

    if a.cmd == "add":
        rows = [r for r in rows if not (r["tag"] == tag and r["value"] == val)]
        rows.append({"tag": tag, "value": val, "reason": a.reason})
        msg = "ban: %s:%s" % (tag, val)
    else:
        rows = [r for r in rows if not (r["tag"] == tag and r["value"] == val)]
        msg = "unban: %s:%s" % (tag, val)

    push(a.token, a.repo, render(rows), msg)
    print("当前封禁 %d 条，客户端下次启动生效（≤1 小时缓存）" % len(rows))


if __name__ == "__main__":
    main()
