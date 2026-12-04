# -*- coding: utf-8 -*-
"""zd-license 核心逻辑（与存储、HTTP 无关，纯函数）
被 CloudBase 云函数、自建服务、本地测试共用。

state 结构（JSON 可序列化）：
{
  "cards":   {code: {serial, days, dev_hash, exp_ms, status, device, activate_ms, last_ms, note, created_ms}},
  "devices": {device: {first_ms, last_ms, ver, ip, ua, code, status}},
  "bans":    [{scope, value, reason, created_ms}],
  "tokens":  {thash: {device, code, exp_ms, created_ms, last_ms, ip}},
  "meta":    {"update": {...}},
  "serial":  int
}
"""
import base64
import datetime as dt
import hashlib
import hmac
import secrets
import time

DAY = 86400000
ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
IDX = {c: i for i, c in enumerate(ALPHA)}
EPOCH_MS = int(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
MAX_DEV = 0xFFFFF
MAX_SERIAL = 0x3FFF


def empty_state():
    return {"cards": {}, "devices": {}, "bans": [], "tokens": {}, "meta": {}, "serial": 0}


def now_ms():
    return int(time.time() * 1000)


# ---------------- 卡密 ----------------

def b32(v, w):
    return "".join(ALPHA[(v >> (5 * (w - 1 - i))) & 31] for i in range(w))


def tag_of(payload, key: bytes):
    s = hmac.new(key, ("ZD" + payload).encode(), hashlib.sha256).digest()
    v = ((s[0] << 32) | (s[1] << 24) | (s[2] << 16) | (s[3] << 8) | s[4]) >> 5
    return b32(v & 0x7FFFFFFFF, 7)


def make_code(key: bytes, days, serial, dev=0):
    p = b32((days << 34) | (serial << 20) | dev, 10)
    return "ZD" + p + tag_of(p, key)


def normalize(s):
    u = (s or "").upper().replace("I", "1").replace("L", "1").replace("O", "0")
    return "".join(c for c in u if c.isalnum())


def fmt(code):
    return "%s-%s-%s" % (code[:2], code[2:12], code[12:19]) if len(code) == 19 else code


def parse_code(raw, key: bytes):
    s = normalize(raw)
    if len(s) != 19 or not s.startswith("ZD"):
        return None
    payload, tag = s[2:12], s[12:19]
    if any(c not in IDX for c in payload + tag) or tag_of(payload, key) != tag:
        return None
    pv = 0
    for c in payload:
        pv = (pv << 5) | IDX[c]
    days = (pv >> 34) & 0xFFFF
    return {"code": s, "days": days, "serial": (pv >> 20) & MAX_SERIAL,
            "dev": pv & MAX_DEV, "exp_ms": EPOCH_MS + days * DAY + DAY - 1}


def dev_hash(device):
    h = hashlib.sha256((device or "").strip().upper().encode()).digest()
    return ((h[0] << 12) | (h[1] << 4) | (h[2] >> 4)) & MAX_DEV


def sha256hex(s):
    return hashlib.sha256(s.encode()).hexdigest()


def sign_ed(cfg, msg):
    from cryptography.hazmat.primitives import serialization
    der = base64.b64decode(cfg["ed_priv"])
    return serialization.load_der_private_key(der, None).sign(msg.encode()).hex()


def hmac_hex(cfg, msg):
    return hmac.new(cfg["app_secret"].encode(), msg.encode(), hashlib.sha256).hexdigest()


def err(e, msg):
    return {"ok": False, "e": e, "msg": msg}


# ---------------- 业务 ----------------

def banned_reason(st, device, code, ip):
    for b in st["bans"]:
        if (b["scope"] == "device" and b["value"] == device) or \
           (b["scope"] == "code" and b["value"] == code) or \
           (b["scope"] == "ip" and b["value"] == ip):
            return b.get("reason") or "banned:" + b["scope"]
    d = st["devices"].get(device)
    if d and d.get("status") == "banned":
        return "device_banned"
    return None


def do_activate(st, body, ip, ua, cfg):
    key = cfg["hmac_key"].encode()
    code = normalize(str(body.get("code", "")))
    device = str(body.get("device", "")).upper()
    ver = int(body.get("ver", 0) or 0)
    ts = int(body.get("ts", 0) or 0)
    nonce = str(body.get("nonce", ""))
    sig = str(body.get("sig", "")).lower()

    want = hmac_hex(cfg, "activate\n%s\n%s\n%d\n%d\n%s" % (code, device, ver, ts, nonce))
    if not hmac.compare_digest(want, sig):
        return err("BAD_SIG", "签名校验失败"), False
    if abs(now_ms() - ts) > cfg.get("skew_ms", 600000):
        return err("BAD_TS", "时间戳超差，请校准设备时间"), False
    if len(device) != 16:
        return err("BAD_DEVICE", "设备号应为 16 位"), False
    if nonce and nonce in st.setdefault("_nonces", {}) and now_ms() - st["_nonces"][nonce] < 900000:
        return err("REPLAY", "请求重复"), False
    if nonce:
        st["_nonces"][nonce] = now_ms()
        for k, t in list(st["_nonces"].items()):
            if now_ms() - t > 900000:
                del st["_nonces"][k]

    bad = banned_reason(st, device, code, ip)
    if bad:
        return err("BANNED", "设备或卡密已被封禁"), False

    card = st["cards"].get(code)
    parsed = parse_code(code, key)
    if not card:
        if not cfg.get("allow_legacy", True) or not parsed:
            return err("BAD_CODE", "卡密不存在"), False
        card = {"serial": parsed["serial"], "days": parsed["days"], "dev_hash": parsed["dev"],
                "exp_ms": parsed["exp_ms"], "status": "legacy", "device": None,
                "activate_ms": 0, "last_ms": 0, "note": "", "created_ms": now_ms()}
        st["cards"][code] = card

    if card["status"] in ("banned", "revoked"):
        return err("BANNED", "卡密已作废"), False

    dh = dev_hash(device)
    if card.get("dev_hash") and card["dev_hash"] != dh:
        return err("DEV_MISMATCH", "该卡密绑定了其他设备"), False
    if card.get("device") and card["device"] != device:
        return err("CODE_USED", "该卡密已被其他设备激活"), False

    n = now_ms()
    if card["status"] == "legacy" and card.get("exp_ms"):
        exp = card["exp_ms"]
    else:
        exp = (card.get("activate_ms") or n) + card["days"] * DAY
        if card.get("exp_ms", 0) > 0:
            exp = min(exp, card["exp_ms"])
    if exp <= n:
        return err("EXPIRED", "卡密已过期"), False

    card.update({"status": "active", "device": device, "exp_ms": exp, "last_ms": n,
                 "activate_ms": card.get("activate_ms") or n})
    st["devices"][device] = {"first_ms": st["devices"].get(device, {}).get("first_ms", n),
                             "last_ms": n, "ver": ver, "ip": ip, "ua": ua,
                             "code": code, "status": "ok"}

    token = secrets.token_hex(24)
    st["tokens"][sha256hex(token)] = {"device": device, "code": code, "exp_ms": exp,
                                      "created_ms": n, "last_ms": n, "ip": ip}

    srv = now_ms()
    canon = "A1|%s|%s|%d|%s|%d" % (code, device, exp, token, srv)
    return {"ok": True, "code": fmt(code), "exp": exp, "token": token, "device": device,
            "srv": srv, "plan": max(1, (exp - n) // DAY), "sig": sign_ed(cfg, canon)}, True


def do_heartbeat(st, body, ip, cfg):
    token = str(body.get("token", ""))
    device = str(body.get("device", "")).upper()
    ver = int(body.get("ver", 0) or 0)
    ts = int(body.get("ts", 0) or 0)
    nonce = str(body.get("nonce", ""))
    sig = str(body.get("sig", "")).lower()

    want = hmac_hex(cfg, "heartbeat\n%s\n%s\n%d\n%d\n%s" % (token, device, ver, ts, nonce))
    if not hmac.compare_digest(want, sig):
        return err("BAD_SIG", "签名校验失败"), False
    if abs(now_ms() - ts) > cfg.get("skew_ms", 600000):
        return err("BAD_TS", "时间戳超差"), False

    t = st["tokens"].get(sha256hex(token))
    if not t or t["device"] != device:
        return err("BAD_TOKEN", "会话无效，请重新激活"), False
    if t["exp_ms"] <= now_ms():
        return err("EXPIRED", "授权已到期"), False
    bad = banned_reason(st, device, t["code"], ip)
    if bad:
        st["devices"].setdefault(device, {"first_ms": now_ms()})["status"] = "banned"
        return err("BANNED", "设备已被封禁"), True

    n = now_ms()
    t["last_ms"] = n
    t["ip"] = ip
    d = st["devices"].setdefault(device, {"first_ms": n})
    d.update({"last_ms": n, "ver": ver, "ip": ip})

    srv = now_ms()
    canon = "H1|%s|%s|%d|%d|ok" % (t["code"], device, t["exp_ms"], srv)
    return {"ok": True, "code": fmt(t["code"]), "exp": t["exp_ms"], "srv": srv,
            "update": st["meta"].get("update", {}), "sig": sign_ed(cfg, canon)}, True


def do_admin(st, body, cfg):
    key = cfg["hmac_key"].encode()
    op = str(body.get("op", ""))
    n = now_ms()

    if op == "gen":
        count = max(1, min(int(body.get("count", 1)), 500))
        days = max(1, int(body.get("days", 30)))
        dev = str(body.get("dev", "")).upper()
        if dev and len(dev) != 16:
            return err("BAD_DEVICE", "设备号应为 16 位"), False
        dh = dev_hash(dev) if dev else 0
        serial = max([st.get("serial", 0)] + [c.get("serial", 0) for c in st["cards"].values()]) + 1
        out = []
        for _ in range(count):
            if serial > MAX_SERIAL:
                return err("SERIAL_FULL", "流水号已用尽"), True
            code = make_code(key, days, serial, dh)
            st["cards"][code] = {"serial": serial, "days": days, "dev_hash": dh, "exp_ms": 0,
                                 "status": "stock", "device": None, "activate_ms": 0,
                                 "last_ms": 0, "note": body.get("note", ""), "created_ms": n}
            out.append(fmt(code))
            serial += 1
        st["serial"] = serial - 1
        return {"ok": True, "codes": out, "days": days, "device": dev or None}, True

    if op in ("ban", "unban"):
        scope = str(body.get("scope", "device"))
        if scope not in ("device", "code", "ip"):
            return err("BAD_SCOPE", "scope 只能是 device/code/ip"), False
        value = str(body.get("value", "")).strip()
        if scope == "code":
            value = normalize(value)
        if scope == "device":
            value = value.upper()
        if not value:
            return err("BAD_VALUE", "value 为空"), False
        st["bans"] = [b for b in st["bans"] if not (b["scope"] == scope and b["value"] == value)]
        if op == "ban":
            st["bans"].append({"scope": scope, "value": value,
                               "reason": body.get("reason", ""), "created_ms": n})
            if scope == "device" and value in st["devices"]:
                st["devices"][value]["status"] = "banned"
            if scope == "code" and value in st["cards"]:
                st["cards"][value]["status"] = "banned"
        else:
            if scope == "device" and value in st["devices"]:
                st["devices"][value]["status"] = "ok"
            if scope == "code" and value in st["cards"]:
                st["cards"][value]["status"] = "active"
        return {"ok": True, "scope": scope, "value": value, "op": op}, True

    if op == "bind":
        code, dev = normalize(str(body.get("code", ""))), str(body.get("device", "")).upper()
        if len(dev) != 16:
            return err("BAD_DEVICE", "设备号应为 16 位"), False
        if code in st["cards"]:
            st["cards"][code]["device"] = dev
        return {"ok": True, "code": fmt(code), "device": dev}, True

    if op == "unbind":
        code = normalize(str(body.get("code", "")))
        if code in st["cards"]:
            st["cards"][code]["device"] = None
            st["cards"][code]["activate_ms"] = 0
        return {"ok": True, "code": fmt(code)}, True

    if op == "lookup":
        q = str(body.get("q", ""))
        cq = normalize(q)
        return {"ok": True, "card": st["cards"].get(cq), "device": st["devices"].get(q.upper()),
                "bans": [b for b in st["bans"] if b["value"] in (cq, q.upper())]}, False

    if op == "stats":
        cards = list(st["cards"].values())
        return {"ok": True, "cards": len(cards),
                "active": sum(1 for c in cards if c["status"] == "active"),
                "stock": sum(1 for c in cards if c["status"] == "stock"),
                "devices": len(st["devices"]),
                "banned": sum(1 for b in st["bans"] if b["scope"] == "device")}, False

    if op == "setupdate":
        obj = {"versionCode": int(body.get("versionCode", 0)),
               "versionName": str(body.get("versionName", "")),
               "minVersionCode": int(body.get("minVersionCode", 0)),
               "force": bool(body.get("force")),
               "url": str(body.get("url", "")),
               "urls": body.get("urls") or [],
               "size": int(body.get("size", 0)),
               "sha256": str(body.get("sha256", "")).lower(),
               "note": str(body.get("note", "")), "pubMs": n}
        st["meta"]["update"] = obj
        return {"ok": True, "update": obj}, True

    return err("BAD_OP", "未知操作"), False


def do_update(st, cfg):
    u = st["meta"].get("update", {})
    srv = now_ms()
    canon = "U1|%d|%s|%d" % (u.get("versionCode", 0), u.get("sha256", ""), srv)
    return {"ok": True, "update": u, "srv": srv, "sig": sign_ed(cfg, canon)}
