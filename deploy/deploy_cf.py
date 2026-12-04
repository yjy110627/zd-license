# -*- coding: utf-8 -*-
"""一键部署 Cloudflare Worker 版（免费在线授权）
前提：只需一个 Cloudflare API Token（免费账号，不要信用卡）

用法（Windows CMD）：
    set CF_TOKEN=xxxx
    set CF_ACCOUNT=你的AccountID
    python deploy/deploy_cf.py

做的事：
    1 建 D1 库（已存在则复用），把 database_id 写回 wrangler.toml
    2 建表
    3 生成/复用密钥，写进 Worker secrets
    4 wrangler deploy，打印线上地址
    5 跑 10 项线上自检
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = "zd-license"
TOML = os.path.join(ROOT, "wrangler.toml")


def sh(args, env=None, capture=True, stdin=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    p = subprocess.run(args, cwd=ROOT, env=e, capture_output=capture, text=True,
                       input=stdin, shell=False)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def wr(*args, env=None, stdin=None):
    return sh(["npx", "--yes", "wrangler@3"] + list(args), env=env, stdin=stdin)


def need(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit("缺环境变量 %s" % name)
    return v


def main():
    token = need("CF_TOKEN")
    account = need("CF_ACCOUNT")
    env = {"CLOUDFLARE_API_TOKEN": token, "CLOUDFLARE_ACCOUNT_ID": account}

    print("== 1/6 校验 token")
    code, out = wr("whoami", env=env)
    if code != 0 and "You are not authenticated" in out:
        sys.exit("token 无效：\n" + out[-400:])
    print(out.strip().splitlines()[-1] if out.strip() else "ok")

    print("== 2/6 D1 数据库")
    code, out = wr("d1", "list", "--json", env=env)
    dbid = None
    if code == 0:
        try:
            data = json.loads(out[out.index("["): out.rindex("]") + 1])
            for d in data:
                if d.get("name") == DB:
                    dbid = d.get("uuid") or d.get("id")
        except Exception:
            pass
    if not dbid:
        code, out = wr("d1", "create", DB, env=env)
        m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", out)
        if not m:
            sys.exit("建库失败：\n" + out[-600:])
        dbid = m.group(1)
        print("已建库", dbid)
    else:
        print("复用已有库", dbid)

    toml = open(TOML, encoding="utf-8").read()
    toml = re.sub(r'database_id\s*=\s*"[^"]*"', 'database_id = "%s"' % dbid, toml)
    open(TOML, "w", encoding="utf-8", newline="\n").write(toml)

    print("== 3/6 建表")
    code, out = wr("d1", "execute", DB, "--remote", "--file=./schema.sql", env=env)
    print(out.strip()[-160:] if out.strip() else "ok")

    print("== 4/6 密钥")
    envf = os.path.join(ROOT, "server-py", "zd.env")
    if os.path.exists(envf):
        kv = {}
        for line in open(envf, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
        print("复用 server-py/zd.env 的密钥（客户端常量不用改）")
    else:
        sys.exit("找不到 server-py/zd.env，先跑一次 server-py/run.py 生成密钥")

    for name, key in (("LICENSE_HMAC_KEY", "ZD_HMAC_KEY"),
                      ("APP_SECRET", "ZD_APP_SECRET"),
                      ("ADMIN_TOKEN", "ZD_ADMIN_TOKEN"),
                      ("ED_PRIV_PKCS8", "ZD_ED_PRIV")):
        code, out = wr("secret", "put", name, env=env, stdin=kv[key] + "\n")
        print(" ", name, "ok" if code == 0 else "失败: " + out[-160:])

    if os.environ.get("GH_TOKEN"):
        wr("secret", "put", "GH_TOKEN", env=env, stdin=os.environ["GH_TOKEN"] + "\n")
        print("  GH_TOKEN ok")

    print("== 5/6 deploy")
    code, out = wr("deploy", env=env)
    print(out.strip()[-400:])
    m = re.search(r"https://[a-z0-9-]+\.workers\.dev", out)
    url = m.group(0) if m else ""

    print("== 6/6 自检")
    if url:
        print("线上地址:", url)
        rc, sout = sh([sys.executable, os.path.join(ROOT, "deploy", "selfcheck.py"),
                       "--api", url, "--admin", kv["ZD_ADMIN_TOKEN"], "--secret", kv["ZD_APP_SECRET"]])
        print(sout)
        print("\n客户端 API 常量填：", url)
    else:
        print("没解析到地址，手动看上面的 deploy 输出")


if __name__ == "__main__":
    main()
