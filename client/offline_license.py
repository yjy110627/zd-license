# -*- coding: utf-8 -*-
"""零成本离线授权（PC 端）——不需要任何服务器，不需要你的电脑开机
原理：卡密自带 HMAC 签名，包含到期日 + 流水号 + 设备指纹，本地即可验真；
封禁靠 GitHub/Gitee 上的 ban.txt 快照（每小时刷新一次，或你手动推），拿到就生效。

用法：
    from offline_license import Offline
    lic = Offline()
    print(lic.device)                 # 本机 16 位设备号
    st = lic.check("ZD-00F0010000-RPE5KGH")   # 验卡，返回 ok/exp/msg
    print(lic.banned())               # True/False，读远程封禁快照
"""
import datetime as dt
import hashlib
import hmac
import json
import os
import time
import urllib.request

ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
IDX = {c: i for i, c in enumerate(ALPHA)}
KEY = b"zd-pay-2026-v1-secret-32bytes!"
EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
DAY = 86400000
MAX_DEV = 0xFFFFF

# 封禁快照源，按序回退；GitHub 慢就用 Gitee 镜像
BAN_SOURCES = [
    "https://raw.githubusercontent.com/yjy110627/zd-license/main/ban.txt",
    "https://gitee.com/OWNER/REPO/raw/main/ban.txt",
]
CACHE = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), ".zd_ban_cache.json")


def _sha256_device(raw):
    h = hashlib.sha256(raw.encode()).digest()
    return ((h[0] << 12) | (h[1] << 4) | (h[2] >> 4)) & MAX_DEV


def device_id():
    """16 位大写。算法固定，与 APK / 卡密工具一致，上线后不要改。"""
    raw = "|".join([os.environ.get("COMPUTERNAME", ""),
                    os.environ.get("PROCESSOR_IDENTIFIER", ""),
                    str(os.cpu_count())])
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as k:
            raw += "|" + winreg.QueryValueEx(k, "MachineGuid")[0]
    except Exception:
        pass
    return hashlib.sha256(raw.encode()).hexdigest()[:16].upper()


def normalize(s):
    u = (s or "").upper().replace("I", "1").replace("L", "1").replace("O", "0")
    return "".join(c for c in u if c.isalnum())


def b32(v, w):
    return "".join(ALPHA[(v >> (5 * (w - 1 - i))) & 31] for i in range(w))


def tag_of(payload):
    s = hmac.new(KEY, ("ZD" + payload).encode(), hashlib.sha256).digest()
    v = ((s[0] << 32) | (s[1] << 24) | (s[2] << 16) | (s[3] << 8) | s[4]) >> 5
    return b32(v & 0x7FFFFFFFF, 7)


class Offline:
    def __init__(self, ban_sources=None):
        self.device = device_id()
        self.dev_hash = _sha256_device(self.device)
        self.sources = ban_sources or BAN_SOURCES
        self._ban = None

    # ---------- 卡密 ----------
    def parse(self, code):
        s = normalize(code)
        if len(s) != 19 or not s.startswith("ZD"):
            return None
        payload, tag = s[2:12], s[12:19]
        if any(c not in IDX for c in payload + tag) or tag_of(payload) != tag:
            return None
        pv = 0
        for c in payload:
            pv = (pv << 5) | IDX[c]
        days = (pv >> 34) & 0xFFFF
        serial = (pv >> 20) & 0x3FFF
        dev = pv & MAX_DEV
        exp = EPOCH + dt.timedelta(days=days, milliseconds=DAY - 1)
        return {"code": s, "days": days, "serial": serial, "dev": dev,
                "exp": exp, "exp_ms": int(exp.timestamp() * 1000)}

    def check(self, code):
        p = self.parse(code)
        if not p:
            return {"ok": False, "e": "BAD_CODE", "msg": "卡密格式或签名无效"}
        if p["dev"] and p["dev"] != self.dev_hash:
            return {"ok": False, "e": "DEV_MISMATCH",
                    "msg": "该卡密绑定的是另一台设备（本机 %s）" % self.device}
        left = p["exp_ms"] - int(time.time() * 1000)
        if left <= 0:
            return {"ok": False, "e": "EXPIRED", "msg": "卡密已于 %s 到期" % p["exp"].astimezone().strftime("%Y-%m-%d %H:%M")}
        if self.is_banned(p["code"]):
            return {"ok": False, "e": "BANNED", "msg": "该卡密或设备已被封禁"}
        return {"ok": True, "exp": p["exp_ms"],
                "msg": "剩余 %d 天" % (left // DAY), "card": p}

    # ---------- 封禁快照 ----------
    def _load_ban(self):
        now = int(time.time())
        cached = {}
        try:
            with open(CACHE, encoding="utf-8") as f:
                cached = json.load(f)
        except Exception:
            cached = {}
        if cached.get("ts") and now - cached["ts"] < 1800:
            return cached
        for url in self.sources:
            try:
                req = urllib.request.Request(url + "?t=%d" % (now // 60),
                                             headers={"user-agent": "zd-offline/1.0"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    text = r.read().decode()
                dev, codes, ips = [], [], []
                for line in text.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    line = line.split("#")[0].strip()
                    if len(line) < 3 or line[1] != ":":
                        continue
                    tag, val = line[0].upper(), line[2:].strip().upper()
                    if tag == "D":
                        dev.append(val)
                    elif tag == "C":
                        codes.append(normalize(val))
                    elif tag == "I":
                        ips.append(val)
                data = {"ts": now, "dev": dev, "codes": codes, "ips": ips, "src": url}
                try:
                    with open(CACHE, "w", encoding="utf-8") as f:
                        json.dump(data, f)
                except Exception:
                    pass
                return data
            except Exception:
                continue
        # 全挂了用旧缓存，最多容忍 7 天
        if cached.get("ts") and now - cached["ts"] < 7 * 86400:
            return cached
        return {"ts": 0, "dev": [], "codes": [], "ips": []}

    def banned(self, code=None):
        b = self._ban or self._load_ban()
        self._ban = b
        if self.device in b.get("dev", []):
            return True
        if code and normalize(code) in b.get("codes", []):
            return True
        return False

    def is_banned(self, code=None):
        return self.banned(code)


if __name__ == "__main__":
    import sys
    lic = Offline()
    print("设备号:", lic.device, "指纹:", lic.dev_hash)
    b = lic._load_ban()
    print("封禁源:", b.get("src"), "| 设备 %d 条 / 卡密 %d 条" % (len(b["dev"]), len(b["codes"])))
    if len(sys.argv) > 1:
        print(json.dumps(lic.check(sys.argv[1]), ensure_ascii=False, default=str, indent=2))
