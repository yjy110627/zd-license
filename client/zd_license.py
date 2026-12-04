# -*- coding: utf-8 -*-
"""zd-license Python 客户端（电脑端 / 打包成 exe 也能用）
依赖：requests 可省略（用 urllib）；验签需要 cryptography（缺省则退化为纯在线模式）

用法：
    from zd_license import ZD
    lic = ZD()
    st = lic.check()              # 冷启动：本地票据 + 宽限
    if not st["ok"]:
        st = lic.activate("ZD-05QGFPS6DE-8QHTD6S")
    if not st["ok"]:
        print(st["msg"]); raise SystemExit(1)
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

API = "https://breakable-blackbird-d2bx6586d54e-1550993840.ap-shanghai.app.tcloudbase.com"
APP_SECRET = "4a2e1f0b16a6eb7be79a81b512005b82d2ad96c439201fc22893e006ba20de23"
ED_PUB_RAW_B64 = "NdYKIM+l/BHtGYuYleklf5ZL8qIfajXHGfSrlRdRgKM="
VERSION = 20103

GRACE_MS = 48 * 3600 * 1000
CLOCK_TOL = 10 * 60 * 1000

STATE = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), ".zd_license.json"
)


def _now():
    return int(time.time() * 1000)


def _dev_id():
    """16 位大写 hex。固定算法，上线后不要改，否则全量重绑。"""
    raw = "|".join([
        os.environ.get("COMPUTERNAME", ""),
        os.environ.get("PROCESSOR_IDENTIFIER", ""),
        str(os.cpu_count()),
    ])
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as k:
            raw += "|" + winreg.QueryValueEx(k, "MachineGuid")[0]
    except Exception:
        pass
    return hashlib.sha256(raw.encode()).hexdigest()[:16].upper()


def _hmac(kind, *fields):
    msg = "\n".join([kind] + [str(f) for f in fields])
    return hmac.new(APP_SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()


def _post(path, body):
    req = urllib.request.Request(
        API + path,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", "user-agent": "zd-py/%d" % VERSION},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def _verify(msg, sig_hex):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pk = Ed25519PublicKey.from_public_bytes(base64.b64decode(ED_PUB_RAW_B64))
        pk.verify(bytes.fromhex(sig_hex), msg.encode())
        return True
    except ImportError:
        return True          # 未装 cryptography：跳过离线验签，只信在线结果
    except Exception:
        return False


class ZD:
    def __init__(self, path=STATE):
        self.path = path
        self.device = _dev_id()
        self.st = {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.st = json.load(f)
        except Exception:
            self.st = {}

    # ---------- 存储 ----------
    def _save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.st, f)
        except Exception:
            pass

    def _clear(self):
        self.st.pop("token", None)
        self.st.pop("sig", None)
        self._save()

    # ---------- 本地判定 ----------
    def check(self):
        if self.st.get("banned"):
            return {"ok": False, "banned": True, "msg": self.st.get("banMsg", "设备已被封禁")}
        if not self.st.get("token") or not self.st.get("sig"):
            return {"ok": False, "msg": "未激活"}
        exp = int(self.st.get("exp", 0))
        seen = int(self.st.get("seen", 0))
        if self.st.get("device") != self.device:
            return {"ok": False, "msg": "票据与本机不符"}
        if _now() < seen - CLOCK_TOL:
            return {"ok": False, "msg": "检测到时间回拨，请联网校验"}
        if exp <= _now():
            return {"ok": False, "msg": "授权已到期"}
        if _now() - seen > GRACE_MS:
            return {"ok": False, "msg": "离线超过 48 小时，请联网"}
        return {"ok": True, "exp": exp, "msg": "本地票据有效"}

    # ---------- 联网 ----------
    def activate(self, code):
        code = "".join(c for c in code.upper() if c.isalnum())
        ts = _now()
        nonce = secrets.token_hex(12)
        body = {
            "code": code, "device": self.device, "ver": VERSION,
            "ts": ts, "nonce": nonce,
            "sig": _hmac("activate", code, self.device, VERSION, ts, nonce),
        }
        try:
            js = _post("/v1/activate", body)
        except urllib.error.HTTPError as e:
            return {"ok": False, "msg": "HTTP %d" % e.code}
        except Exception as e:
            return {"ok": False, "msg": "网络异常: %s" % e}

        if not js.get("ok"):
            if js.get("e") == "BANNED":
                self.st["banned"] = True
                self.st["banMsg"] = js.get("msg")
                self._save()
                return {"ok": False, "banned": True, "msg": js.get("msg")}
            return {"ok": False, "msg": js.get("msg", "激活失败")}

        canon = "A1|%s|%s|%d|%s|%d" % (
            js["code"].replace("-", ""), self.device, js["exp"], js["token"], js["srv"])
        if not _verify(canon, js["sig"]):
            return {"ok": False, "msg": "服务端签名无效"}

        self.st = {
            "code": js["code"].replace("-", ""), "token": js["token"], "exp": js["exp"],
            "srv": js["srv"], "sig": js["sig"], "device": self.device,
            "seen": _now(), "banned": False,
        }
        self._save()
        return {"ok": True, "exp": js["exp"], "msg": "激活成功"}

    def heartbeat(self):
        token = self.st.get("token")
        if not token:
            return {"ok": False, "msg": "未激活"}
        ts = _now()
        nonce = secrets.token_hex(12)
        body = {
            "token": token, "device": self.device, "ver": VERSION,
            "ts": ts, "nonce": nonce,
            "sig": _hmac("heartbeat", token, self.device, VERSION, ts, nonce),
        }
        try:
            js = _post("/v1/heartbeat", body)
        except Exception:
            local = self.check()
            return local if local["ok"] else {"ok": False, "msg": "网络异常且本地票据失效"}

        if not js.get("ok"):
            if js.get("e") == "BANNED":
                self.st["banned"] = True
                self.st["banMsg"] = js.get("msg")
                self._clear()
                return {"ok": False, "banned": True, "msg": js.get("msg")}
            if js.get("e") in ("EXPIRED", "BAD_TOKEN"):
                self._clear()
            return {"ok": False, "msg": js.get("msg", "心跳失败")}

        canon = "H1|%s|%s|%d|%d|ok" % (
            self.st.get("code", ""), self.device, js["exp"], js["srv"])
        if not _verify(canon, js["sig"]):
            return {"ok": False, "msg": "心跳签名无效"}
        if abs(js["srv"] - ts) > CLOCK_TOL:
            return {"ok": False, "msg": "设备时间异常"}

        self.st.update({"exp": js["exp"], "srv": js["srv"], "sig": js["sig"], "seen": _now()})
        self._save()
        return {"ok": True, "exp": js["exp"], "msg": "在线校验通过", "update": js.get("update", {})}


if __name__ == "__main__":
    lic = ZD()
    res = lic.check()
    if not res["ok"] and len(sys.argv) > 1:
        res = lic.activate(sys.argv[1])
    print(json.dumps(res, ensure_ascii=False, indent=2))
    print("设备号:", lic.device)
