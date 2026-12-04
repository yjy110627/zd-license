# -*- coding: utf-8 -*-
"""zd-update · PC 端在线更新（GitHub Release 当 CDN）

用法：
    from zd_update import check_and_update
    check_and_update(current_version=20103, force_exit=True)

或直接命令行自检：
    python zd_update.py 20103
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

WORKER = "https://zd-license.YOUR-NAME.workers.dev"
# 国内优先：Gitee raw 比 GitHub raw 快几个数量级；把 OWNER/REPO 换成你的 Gitee 仓库
GITEE = "https://gitee.com/OWNER/REPO/raw/main/update.json"
RAW = "https://raw.githubusercontent.com/yjy110627/zd-license/main/update.json"
SOURCES = [WORKER + "/v1/update", GITEE, RAW]   # 按序回退，全挂了才算失败
UA = {"user-agent": "zd-update/1.0"}


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch():
    for url in SOURCES:
        try:
            js = json.loads(_get(url).decode())
            u = js.get("update", js)
            if int(u.get("versionCode", 0)) > 0:
                return u
        except Exception:
            continue
    return None


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def download(url_or_list, dst, want_sha="", size=0):
    urls = url_or_list if isinstance(url_or_list, list) else [url_or_list]
    last = None
    for url in [u for u in urls if u]:
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=120) as r, open(dst, "wb") as f:
                total = int(r.headers.get("content-length") or size or 0)
                got = 0
                pct_last = -1
                while True:
                    b = r.read(1 << 16)
                    if not b:
                        break
                    f.write(b)
                    got += len(b)
                    if total:
                        pct = got * 100 // total
                        if pct != pct_last:
                            pct_last = pct
                            print("\r下载中 %3d%%  %d/%d MB" % (pct, got >> 20, total >> 20), end="")
            print()
            if want_sha and sha256_file(dst).lower() != want_sha.lower():
                os.remove(dst)
                raise RuntimeError("sha256 不匹配")
            return url
        except Exception as e:
            last = e
            print("源失败 %s → %s" % (url[:60], e))
            continue
    raise RuntimeError("所有下载源都失败：%s" % last)


def apply_and_restart(new_file, target_exe):
    """Windows 下用 bat 延迟替换：等本进程退出 → 覆盖 → 重启"""
    bat = os.path.join(tempfile.gettempdir(), "zd_apply_update.bat")
    with open(bat, "w", encoding="gbk") as f:
        f.write("@echo off\r\n")
        f.write("chcp 65001 >nul\r\n")
        f.write("ping 127.0.0.1 -n 3 >nul\r\n")
        f.write('move /y "%s" "%s"\r\n' % (new_file, target_exe))
        f.write('start "" "%s"\r\n' % target_exe)
        f.write('del "%%~f0"\r\n')
    subprocess.Popen(["cmd", "/c", bat], close_fds=True, creationflags=0x08000000)
    os._exit(0)


def check_and_update(current_version, target_exe=None, force_exit=True, silent=False):
    u = fetch()
    if not u:
        if not silent:
            print("更新服务器不可达，跳过更新检查")
        return False
    vc = int(u.get("versionCode", 0))
    if vc <= current_version:
        if not silent:
            print("已是最新版本 %s" % u.get("versionName"))
        return False

    force = bool(u.get("force")) or current_version < int(u.get("minVersionCode", 0) or 0)
    print("发现新版本 %s（当前 %d → 新版 %d）" % (u.get("versionName"), current_version, vc))
    if u.get("note"):
        print("更新内容:", u["note"])
    if force:
        print("本次为强制更新，必须完成后才能继续使用")

    ans = "y"
    if not force:
        try:
            ans = input("现在下载更新？[Y/n] ").strip().lower() or "y"
        except EOFError:
            ans = "y"
        if ans not in ("y", "yes", ""):
            print("已跳过，下次启动再提示")
            return False

    exe = target_exe or sys.executable
    tmp = os.path.join(tempfile.gettempdir(), "zd_update_new" + os.path.splitext(exe)[1])
    try:
        # urls 数组优先（Gitee 主 + GitHub 备），兼容只有 url 的旧格式
        srcs = [u for u in (u.get("urls") or []) if u] or [u.get("url")]
        download(srcs, tmp, u.get("sha256", ""), int(u.get("size") or 0))
    except Exception as e:
        print("下载失败:", e)
        if force and force_exit:
            raise SystemExit(1)
        return False

    print("校验通过，正在替换并重启…")
    apply_and_restart(tmp, exe)
    return True


if __name__ == "__main__":
    cur = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    check_and_update(cur, target_exe=sys.argv[2] if len(sys.argv) > 2 else None)
