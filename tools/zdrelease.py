# -*- coding: utf-8 -*-
"""zd-release · 用 GitHub 当更新分发通道（Release 放 APK，仓库放 update.json）

一次性建仓 + 推送：
    python zdrelease.py bootstrap --token ghp_xxx --repo yjy110627/zd-license

每次发版：
    python zdrelease.py release --token ghp_xxx --repo yjy110627/zd-license ^
        --apk "仓鼠·2.01.04_付费版.apk" --version-code 20104 --version-name 2.01.04 ^
        --note "修复跑步判定" [--force] [--worker https://xxx.workers.dev --admin TOKEN]

做的事：
    1 算 sha256 / size
    2 建 Release（tag v<versionName>）并上传 APK
    3 写仓库根 update.json（客户端可走 raw.githubusercontent 直读）
    4 写入 Worker 的 meta（可选，--worker + --admin）
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"

# Windows schannel 吊销检查在部分环境不可用，统一走不校验证书的 urllib 上下文会降低安全性，
# 这里只在必要时由环境变量 ZD_INSECURE=1 打开。
if os.environ.get("ZD_INSECURE") == "1":
    import ssl
    SSLCTX = ssl._create_unverified_context()
else:
    SSLCTX = None


def api(token, method, path, body=None, raw=None, ctype="application/json", host=API):
    url = path if path.startswith("http") else host + path
    data = None
    headers = {
        "authorization": "Bearer " + token,
        "accept": "application/vnd.github+json",
        "user-agent": "zd-release/1.0",
        "x-github-api-version": "2022-11-28",
    }
    if raw is not None:
        data = raw
        headers["content-type"] = ctype
    elif body is not None:
        data = json.dumps(body).encode()
        headers["content-type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120, context=SSLCTX) as r:
            txt = r.read().decode()
            return json.loads(txt) if txt.strip() else {}
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:600]
        print("HTTP %d %s %s\n%s" % (e.code, method, url, msg))
        raise SystemExit(1)


def sha256_of(path):
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


SKIP_DIR = {".git", "node_modules", "dist", ".wrangler", "__pycache__", "封禁包", "public", "test_public"}
SKIP_EXT = {".apk", ".idsig", ".zip", ".exe", ".log", ".pyc", ".db", ".db-wal", ".db-shm"}
SKIP_FILE = {"卡密.csv", ".secrets", "zd.env"}


def collect(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR]
        for fn in filenames:
            if fn in SKIP_FILE or os.path.splitext(fn)[1].lower() in SKIP_EXT:
                continue
            if fn.startswith("卡密") and fn.lower().endswith(".csv"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace("\\", "/")
            out.append((rel, full))
    return sorted(out)


def api_push(token, repo, root, message, branch="main"):
    """用 Git Data API 推送，完全绕过本机 git 的 schannel/TLS 问题"""
    import base64
    # 空仓时 Git Data API 会 409，先用 Contents API 造首个提交
    try:
        api(token, "GET", "/repos/%s/git/ref/heads/%s" % (repo, branch))
    except SystemExit:
        try:
            api(token, "PUT", "/repos/%s/contents/.init" % repo, {
                "message": "chore: init repository",
                "content": base64.b64encode(b"zd-license\n").decode(),
                "branch": branch,
            })
            print("空仓已初始化")
        except SystemExit:
            print("初始化失败，继续尝试")
    files = collect(root)
    print("上传 %d 个文件…" % len(files))
    tree = []
    for rel, full in files:
        with open(full, "rb") as f:
            data = f.read()
        blob = api(token, "POST", "/repos/%s/git/blobs" % repo, {
            "content": base64.b64encode(data).decode(), "encoding": "base64"})
        tree.append({"path": rel, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        print("  +", rel)

    parent = None
    try:
        ref = api(token, "GET", "/repos/%s/git/ref/heads/%s" % (repo, branch))
        parent = ref["object"]["sha"]
    except SystemExit:
        parent = None

    t = api(token, "POST", "/repos/%s/git/trees" % repo, {"tree": tree})
    cbody = {"message": message, "tree": t["sha"]}
    if parent:
        cbody["parents"] = [parent]
    c = api(token, "POST", "/repos/%s/git/commits" % repo, cbody)

    if parent:
        api(token, "PATCH", "/repos/%s/git/refs/heads/%s" % (repo, branch),
            {"sha": c["sha"], "force": True})
    else:
        api(token, "POST", "/repos/%s/git/refs" % repo,
            {"ref": "refs/heads/" + branch, "sha": c["sha"]})
    print("已推送 %s → %s" % (c["sha"][:10], branch))


def cmd_bootstrap(a):
    owner, name = a.repo.split("/", 1)
    me = api(a.token, "GET", "/user")
    print("登录身份:", me.get("login"))
    try:
        api(a.token, "POST", "/user/repos", {
            "name": name, "private": not a.public,
            "description": "zd-license · 卡密/封禁/在线更新", "auto_init": False,
        })
        print("已建仓 %s" % a.repo)
    except SystemExit:
        print("仓库已存在，转为覆盖推送")

    root = a.dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    api_push(a.token, a.repo, root, a.message)
    print("完成 → https://github.com/%s" % a.repo)


def cmd_release(a):
    apk = os.path.abspath(a.apk)
    if not os.path.isfile(apk):
        sys.exit("找不到 APK: " + apk)
    digest, size = sha256_of(apk)
    print("APK %s\n  %d 字节  sha256=%s" % (a.apk, size, digest))

    tag = "v" + a.version_name
    rel = api(a.token, "POST", "/repos/%s/releases" % a.repo, {
        "tag_name": tag, "name": "%s %s" % (a.version_name, a.note[:40]),
        "body": a.note or a.version_name, "draft": False, "prerelease": False,
    })
    rid = rel["id"]
    print("Release #%s (%s)" % (rid, tag))

    fname = a.asset_name or ("zd-%s.apk" % a.version_name)
    q = urllib.parse.quote(fname)
    with open(apk, "rb") as f:
        data = f.read()
    asset = api(a.token, "POST",
                "https://uploads.github.com/repos/%s/releases/%d/assets?name=%s" % (a.repo, rid, q),
                raw=data, ctype="application/vnd.android.package-archive")
    url = asset.get("browser_download_url", "")
    print("资产:", url)

    upd = {
        "versionCode": a.version_code,
        "versionName": a.version_name,
        "minVersionCode": a.min_version_code or a.version_code,
        "force": bool(a.force),
        "url": url,
        "size": size,
        "sha256": digest,
        "urls": [url],
        "note": a.note or "",
        "pubMs": int(time.time() * 1000),
    }
    text = json.dumps(upd, ensure_ascii=False, indent=2) + "\n"

    # 写仓库 update.json
    path = "/repos/%s/contents/update.json" % a.repo
    sha = None
    try:
        cur = api(a.token, "GET", path)
        sha = cur.get("sha")
    except SystemExit:
        pass
    body = {"message": "update.json: %s" % a.version_name,
            "content": __import__("base64").b64encode(text.encode()).decode(),
            "branch": a.branch}
    if sha:
        body["sha"] = sha
    api(a.token, "PUT", path, body)
    print("已更新 update.json")

    local = os.path.join(os.path.dirname(apk), "update.json")
    with open(local, "w", encoding="utf-8") as f:
        f.write(text)
    print("本地同步:", local)

    if a.worker and a.admin:
        try:
            req = urllib.request.Request(
                a.worker.rstrip("/") + "/v1/admin",
                data=json.dumps({"op": "setupdate", **upd}).encode(),
                headers={"content-type": "application/json",
                         "authorization": "Bearer " + a.admin},
                method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                print("Worker:", r.read().decode()[:200])
        except Exception as e:
            print("Worker 同步失败（不影响 GitHub 通道）:", e)

    print("\n客户端拉取地址：")
    print("  https://raw.githubusercontent.com/%s/%s/update.json" % (a.repo, a.branch))
    print("  %s/v1/update" % (a.worker or "https://<你的worker>"))


def cmd_check(a):
    """Token 自检：身份 / 权限范围 / 目标仓库状态"""
    import urllib.request as u
    req = u.Request("https://api.github.com/user", headers={
        "authorization": "Bearer " + a.token, "user-agent": "zd-release/1.0",
        "accept": "application/vnd.github+json"})
    try:
        with u.urlopen(req, timeout=20, context=SSLCTX) as r:
            me = json.loads(r.read().decode())
            scopes = r.headers.get("x-oauth-scopes", "")
    except urllib.error.HTTPError as e:
        print("Token 无效：HTTP %d %s" % (e.code, e.read().decode()[:200]))
        raise SystemExit(1)
    print("账号:", me.get("login"))
    print("权限范围:", scopes or "(fine-grained token 无此头，看仓库授权列表)")
    if "repo" not in scopes and scopes:
        print("⚠ 缺 repo 权限，建仓/推送会 403")
    owner, name = a.repo.split("/", 1)
    try:
        d = api(a.token, "GET", "/repos/%s" % a.repo)
        print("仓库 %s 已存在，private=%s，默认分支=%s" % (a.repo, d.get("private"), d.get("default_branch")))
    except SystemExit:
        print("仓库 %s 不存在 → bootstrap 会自动建" % a.repo)


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bootstrap")
    b.add_argument("--token", required=True)
    b.add_argument("--repo", required=True, help="owner/name")
    b.add_argument("--dir", default="")
    b.add_argument("--public", action="store_true")
    b.add_argument("--message", default="init: zd-license 卡密/封禁/在线更新")
    b.set_defaults(fn=cmd_bootstrap)

    c = sub.add_parser("check")
    c.add_argument("--token", required=True)
    c.add_argument("--repo", required=True)
    c.set_defaults(fn=cmd_check)

    r = sub.add_parser("release")
    r.add_argument("--token", required=True)
    r.add_argument("--repo", required=True)
    r.add_argument("--apk", required=True)
    r.add_argument("--asset-name", default="", help="Release 资产名，默认 zd-<versionName>.apk")
    r.add_argument("--version-code", type=int, required=True)
    r.add_argument("--version-name", required=True)
    r.add_argument("--min-version-code", type=int, default=0)
    r.add_argument("--note", default="")
    r.add_argument("--force", action="store_true")
    r.add_argument("--branch", default="main")
    r.add_argument("--worker", default="")
    r.add_argument("--admin", default="")
    r.set_defaults(fn=cmd_release)

    a = p.parse_args()
    a.token = a.token or os.environ.get("GH_TOKEN", "")
    a.fn(a)


if __name__ == "__main__":
    main()
