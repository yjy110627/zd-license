# -*- coding: utf-8 -*-
"""Gitee 发版通道（国内直连，替代 GitHub Release）
Gitee OpenAPI v5：建 Release → 上传 APK 附件 → 更新仓库 update.json

准备：
  1 在 https://gitee.com 建一个仓库（public），比如 zd-update
  2 头像 → 设置 → 私人令牌 → 生成新令牌，勾 projects（或 user_info+projects）
  3 set GITEE_TOKEN=xxxx

用法：
  python gitee_release.py init  --owner yjy110627 --repo zd-update
  python gitee_release.py release --owner yjy110627 --repo zd-update ^
      --apk "仓鼠·2.01.04_付费版.apk" --version-code 20104 --version-name 2.01.04 --note "修复判定"
  python gitee_release.py update-json --owner yjy110627 --repo zd-update --version-code 20104 ...

产出直链（客户端可用）：
  https://gitee.com/<owner>/<repo>/raw/main/update.json
  https://gitee.com/<owner>/<repo>/releases/download/v<versionName>/<asset>.apk
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid

API = "https://gitee.com/api/v5"


def call(method, path, token, body=None, raw=None, ctype=None):
    url = API + path
    headers = {"user-agent": "zd-gitee/1.0"}
    data = None
    if raw is not None:
        data = raw
        headers["content-type"] = ctype
    elif body is not None:
        body = dict(body)
        body["access_token"] = token
        data = urllib.parse.urlencode(body).encode()
        headers["content-type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            txt = r.read().decode()
            return json.loads(txt) if txt.strip() else {}
    except urllib.error.HTTPError as e:
        print("HTTP %d %s\n%s" % (e.code, path, e.read().decode(errors="replace")[:400]))
        raise SystemExit(1)


def sha256_of(p):
    h = hashlib.sha256()
    n = 0
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def put_file(token, owner, repo, path, text, message):
    b64 = base64.b64encode(text.encode()).decode()
    sha = None
    try:
        cur = call("GET", "/repos/%s/%s/contents/%s?access_token=%s" % (owner, repo, path, token), token)
        sha = cur.get("sha")
    except SystemExit:
        pass
    body = {"content": b64, "message": message, "branch": "main"}
    if sha:
        body["sha"] = sha
    return call("POST" if not sha else "PUT",
                "/repos/%s/%s/contents/%s" % (owner, repo, path), token, body)


def multipart(field, filename, content, ctype="application/vnd.android.package-archive"):
    b = "----zd" + uuid.uuid4().hex
    body = (
        ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
         "Content-Type: %s\r\n\r\n" % (b, field, filename, ctype)).encode()
        + content
        + ("\r\n--%s--\r\n" % b).encode()
    )
    return body, "multipart/form-data; boundary=%s" % b


def cmd_init(a):
    try:
        call("POST", "/repos/%s/%s/contents/update.json" % (a.owner, a.repo), a.token,
             {"content": base64.b64encode(b'{}').decode(), "message": "init update.json", "branch": "main"})
        print("已建 update.json")
    except SystemExit:
        print("update.json 已存在")
    print("raw 地址: https://gitee.com/%s/%s/raw/main/update.json" % (a.owner, a.repo))


def cmd_release(a):
    apk = os.path.abspath(a.apk)
    digest, size = sha256_of(apk)
    print("APK %d 字节 sha256=%s" % (size, digest))

    rel = call("POST", "/repos/%s/%s/releases" % (a.owner, a.repo), a.token, {
        "tag_name": "v" + a.version_name,
        "name": "%s %s" % (a.version_name, a.note[:30]),
        "body": a.note or a.version_name,
        "target_commitish": "main",
    })
    rid = rel["id"]
    print("Release id=%s tag=%s" % (rid, rel.get("tag_name")))

    name = a.asset_name or ("zd-%s.apk" % a.version_name)
    with open(apk, "rb") as f:
        content = f.read()
    body, ctype = multipart("file", name, content)
    att = call("POST", "/repos/%s/%s/releases/%s/attach_files?access_token=%s" % (a.owner, a.repo, rid, a.token),
               a.token, raw=body, ctype=ctype)
    url = att.get("browser_download_url") or ("https://gitee.com/%s/%s/releases/download/v%s/%s"
                                              % (a.owner, a.repo, a.version_name, name))
    print("附件:", url)

    upd = {
        "versionCode": a.version_code, "versionName": a.version_name,
        "minVersionCode": a.min_version_code or a.version_code,
        "force": bool(a.force), "url": url, "urls": [url] + ([a.github_url] if a.github_url else []),
        "size": size, "sha256": digest,
        "note": a.note or "", "pubMs": int(time.time() * 1000),
    }
    text = json.dumps(upd, ensure_ascii=False, indent=2) + "\n"
    put_file(a.token, a.owner, a.repo, "update.json", text, "update.json: " + a.version_name)
    local = os.path.join(os.path.dirname(apk), "update.json")
    with open(local, "w", encoding="utf-8") as f:
        f.write(text)
    print("update.json 已更新 → https://gitee.com/%s/%s/raw/main/update.json" % (a.owner, a.repo))
    print("本地同步:", local)


def cmd_update_json(a):
    upd = {
        "versionCode": a.version_code, "versionName": a.version_name,
        "minVersionCode": a.min_version_code or a.version_code,
        "force": bool(a.force), "url": a.url, "size": a.size, "sha256": a.sha256,
        "note": a.note or "", "pubMs": int(time.time() * 1000),
    }
    put_file(a.token, a.owner, a.repo, "update.json",
             json.dumps(upd, ensure_ascii=False, indent=2) + "\n", "update.json: " + a.version_name)
    print("已更新", upd)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--token", default=os.environ.get("GITEE_TOKEN", ""))
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init")
    s.add_argument("--owner", required=True); s.add_argument("--repo", required=True)
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("release")
    for k in ("owner", "repo", "apk", "version-name"):
        s.add_argument("--" + k, required=True)
    s.add_argument("--version-code", type=int, required=True)
    s.add_argument("--min-version-code", type=int, default=0)
    s.add_argument("--asset-name", default="")
    s.add_argument("--note", default="")
    s.add_argument("--force", action="store_true")
    s.add_argument("--github-url", default="", help="备用下载地址（GitHub Release 资产直链）")
    s.set_defaults(fn=cmd_release)

    s = sub.add_parser("update-json")
    s.add_argument("--owner", required=True); s.add_argument("--repo", required=True)
    s.add_argument("--version-code", type=int, required=True)
    s.add_argument("--version-name", required=True)
    s.add_argument("--min-version-code", type=int, default=0)
    s.add_argument("--url", required=True); s.add_argument("--size", type=int, default=0)
    s.add_argument("--sha256", default=""); s.add_argument("--note", default="")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_update_json)

    a = p.parse_args()
    if not a.token:
        sys.exit("缺 GITEE_TOKEN")
    a.fn(a)


if __name__ == "__main__":
    main()
