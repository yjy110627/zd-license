# -*- coding: utf-8 -*-
"""zd-license 自建版 · 单文件零依赖服务（Python 3.9+，只需 cryptography）
接口与 Cloudflare Worker 版完全一致：/v1/ping /v1/activate /v1/heartbeat /v1/admin /v1/update /v1/banlist

启动：
    set ZD_HMAC_KEY=zd-pay-2026-v1-secret-32bytes!
    set ZD_APP_SECRET=<32 hex>
    set ZD_ADMIN_TOKEN=<24 hex>
    set ZD_ED_PRIV=<base64 PKCS8 DER>
    python zd_server.py 8787

国内落地：宝塔/Nginx 反代到 127.0.0.1:8787，或腾讯云函数 SCF 自定义镜像，或任意一台 1 核 1G 小鸡。
封禁镜像与 update.json 会写到 ./public/，Nginx 直接把 /public 挂成静态目录，客户端断网也能拿快照。
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

DAY = 86400000
ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
IDX = {c: i for i, c in enumerate(ALPHA)}
EPOCH_MS = int(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
MAX_DEV = 0xFFFFF
MAX_SERIAL = 0x3FFF
MAX_DAYS = 0xFFFF
SKEW = int(os.environ.get("ZD_SKEW_MS", "600000"))

DB_PATH = os.environ.get("ZD_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "zd.db"))
PUB = os.environ.get("ZD_PUBLIC", os.path.join(os.path.dirname(os.path.abspath(__file__)), "public"))
HMAC_KEY = os.environ.get("ZD_HMAC_KEY", "").encode()
APP_SECRET = os.environ.get("ZD_APP_SECRET", "").encode()
ADMIN_TOKEN = os.environ.get("ZD_ADMIN_TOKEN", "")
ALLOW_LEGACY = os.environ.get("ZD_ALLOW_LEGACY", "1") == "1"

_lock = threading.Lock()


def now_ms():
    return int(time.time() * 1000)


def db():
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
  code TEXT PRIMARY KEY, serial INTEGER NOT NULL, days INTEGER NOT NULL,
  dev_hash INTEGER NOT NULL DEFAULT 0, exp_ms INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'stock', device TEXT,
  activate_ms INTEGER NOT NULL DEFAULT 0, last_ms INTEGER NOT NULL DEFAULT 0,
  note TEXT, created_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_cards_device ON cards(device);
CREATE TABLE IF NOT EXISTS devices (
  device TEXT PRIMARY KEY, first_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL,
  ver INTEGER DEFAULT 0, ip TEXT, ua TEXT, code TEXT, status TEXT DEFAULT 'ok');
CREATE TABLE IF NOT EXISTS bans (
  scope TEXT NOT NULL, value TEXT NOT NULL, reason TEXT, created_ms INTEGER NOT NULL,
  PRIMARY KEY (scope, value));
CREATE TABLE IF NOT EXISTS tokens (
  thash TEXT PRIMARY KEY, device TEXT NOT NULL, code TEXT NOT NULL,
  exp_ms INTEGER NOT NULL, created_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL, ip TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL,
  device TEXT, code TEXT, ip TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_events_ip ON events(ip, ts);
CREATE TABLE IF NOT EXISTS nonces (k TEXT PRIMARY KEY, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def init_db():
    os.makedirs(PUB, exist_ok=True)
    with db() as c:
        c.executescript(SCHEMA)
        c.execute("INSERT OR IGNORE INTO meta(k,v) VALUES('update',?)",
                  (json.dumps({"versionCode": 20103, "versionName": "2.01.03", "minVersionCode": 20103,
                               "force": False, "url": "", "size": 0, "sha256": "",
                               "note": "初始版本", "pubMs": now_ms()}, ensure_ascii=False),))


# ---------------- 卡密算法（与 APK / 卡密工具一致） ----------------

def b32(v, w):
    return "".join(ALPHA[(v >> (5 * (w - 1 - i))) & 31] for i in range(w))


def unb32(s):
    v = 0
    for ch in s:
        v = (v << 5) | IDX[ch]
    return v


def tag_of(payload):
    sig = hmac.new(HMAC_KEY, ("ZD" + payload).encode(), hashlib.sha256).digest()
    v = ((sig[0] << 32) | (sig[1] << 24) | (sig[2] << 16) | (sig[3] << 8) | sig[4]) >> 5
    return b32(v & 0x7FFFFFFFF, 7)


def normalize(s):
    u = (s or "").upper().replace("I", "1").replace("L", "1").replace("O", "0")
    return "".join(ch for ch in u if ch.isalnum())


def fmt(code):
    return "%s-%s-%s" % (code[:2], code[2:12], code[12:19]) if len(code) == 19 else code


def make_code(days, serial, dev):
    payload = b32((days << 34) | (serial << 20) | dev, 10)
    return "ZD" + payload + tag_of(payload)


def parse_code(raw):
    s = normalize(raw)
    if len(s) != 19 or not s.startswith("ZD"):
        return None
    payload, tag = s[2:12], s[12:19]
    if any(c not in IDX for c in payload + tag):
        return None
    if tag_of(payload) != tag:
        return None
    pv = unb32(payload)
    return {"code": s, "days": (pv >> 34) & 0xFFFF, "serial": (pv >> 20) & 0x3FFF,
            "dev": pv & MAX_DEV, "exp_ms": EPOCH_MS + ((pv >> 34) & 0xFFFF) * DAY + DAY - 1}


def dev_hash(device):
    h = hashlib.sha256((device or "").strip().upper().encode()).digest()
    return ((h[0] << 12) | (h[1] << 4) | (h[2] >> 4)) & MAX_DEV


def hmac_hex(msg):
    return hmac.new(APP_SECRET, msg.encode(), hashlib.sha256).hexdigest()


def sign_ed(msg):
    from cryptography.hazmat.primitives import serialization
    der = base64.b64decode(os.environ["ZD_ED_PRIV"])
    return serialization.load_der_private_key(der, None).sign(msg.encode()).hex()


# ---------------- 业务 ----------------

def log(conn, kind, device, code, ip, detail):
    conn.execute("INSERT INTO events(ts,kind,device,code,ip,detail) VALUES(?,?,?,?,?,?)",
                 (now_ms(), kind, device or "", code or "", ip or "", json.dumps(detail, ensure_ascii=False)))


def rate_ok(conn, ip):
    n = conn.execute("SELECT COUNT(*) FROM events WHERE ip=? AND ts>? AND kind IN ('act','hb')",
                     (ip, now_ms() - 60000)).fetchone()[0]
    return n < 120


def banned_reason(conn, device, code, ip):
    r = conn.execute("""SELECT scope, value, reason FROM bans
        WHERE (scope='device' AND value=?) OR (scope='code' AND value=?) OR (scope='ip' AND value=?)
        LIMIT 1""", (device, code, ip)).fetchone()
    if r:
        return r["reason"] or "banned:" + r["scope"]
    d = conn.execute("SELECT status FROM devices WHERE device=?", (device,)).fetchone()
    if d and d["status"] == "banned":
        return "device_banned"
    return None


def consume_nonce(conn, device, nonce):
    if not nonce or len(nonce) < 8:
        return False
    try:
        conn.execute("INSERT INTO nonces(k,ts) VALUES(?,?)", (device + ":" + nonce, now_ms()))
    except sqlite3.IntegrityError:
        return False
    conn.execute("DELETE FROM nonces WHERE ts < ?", (now_ms() - 900000,))
    return True


def err(e, msg):
    return {"ok": False, "e": e, "msg": msg}


def do_activate(body, ip, ua):
    code = normalize(str(body.get("code", "")))
    device = str(body.get("device", "")).upper()
    ver = int(body.get("ver", 0) or 0)
    ts = int(body.get("ts", 0) or 0)
    nonce = str(body.get("nonce", ""))
    sig = str(body.get("sig", "")).lower()

    want = hmac_hex("activate\n%s\n%s\n%d\n%d\n%s" % (code, device, ver, ts, nonce))
    if not hmac.compare_digest(want, sig):
        return err("BAD_SIG", "签名校验失败")
    if abs(now_ms() - ts) > SKEW:
        return err("BAD_TS", "时间戳超差，请校准设备时间")
    if len(device) != 16:
        return err("BAD_DEVICE", "设备号应为 16 位")

    with db() as conn:
        if not consume_nonce(conn, device, nonce):
            return err("REPLAY", "请求重复")
        if not rate_ok(conn, ip):
            return err("RATE", "请求过于频繁")
        rs = banned_reason(conn, device, code, ip)
        if rs:
            log(conn, "act_ban", device, code, ip, {"banned": rs})
            return err("BANNED", "设备或卡密已被封禁")

        row = conn.execute("SELECT * FROM cards WHERE code=?", (code,)).fetchone()
        parsed = parse_code(code)
        if row is None:
            if not (ALLOW_LEGACY and parsed):
                log(conn, "act_fail", device, code, ip, {"why": "no_card"})
                return err("BAD_CODE", "卡密不存在")
            conn.execute("""INSERT INTO cards(code,serial,days,dev_hash,exp_ms,status,created_ms)
                            VALUES(?,?,?,?,?,'legacy',?)""",
                         (parsed["code"], parsed["serial"], parsed["days"], parsed["dev"],
                          parsed["exp_ms"], now_ms()))
            row = conn.execute("SELECT * FROM cards WHERE code=?", (code,)).fetchone()

        if row["status"] in ("banned", "revoked"):
            return err("BANNED", "卡密已作废")
        dh = dev_hash(device)
        if row["dev_hash"] and row["dev_hash"] != dh:
            log(conn, "act_fail", device, code, ip, {"why": "dev_mismatch"})
            return err("DEV_MISMATCH", "该卡密绑定了其他设备")
        if row["device"] and row["device"] != device:
            log(conn, "act_fail", device, code, ip, {"why": "code_used", "bound": row["device"]})
            return err("CODE_USED", "该卡密已被其他设备激活")

        n = now_ms()
        if row["status"] == "legacy" and row["exp_ms"]:
            exp = row["exp_ms"]
        else:
            exp = (row["activate_ms"] or n) + row["days"] * DAY
            if row["exp_ms"] > 0:
                exp = min(exp, row["exp_ms"])
        if exp <= n:
            log(conn, "act_expired", device, code, ip, {"exp": exp})
            return err("EXPIRED", "卡密已过期")

        conn.execute("""INSERT INTO devices(device,first_ms,last_ms,ver,ip,ua,code,status)
                        VALUES(?,?,?,?,?,?,?,'ok')
                        ON CONFLICT(device) DO UPDATE SET last_ms=excluded.last_ms, ver=excluded.ver,
                          ip=excluded.ip, ua=excluded.ua, code=excluded.code""",
                     (device, n, n, ver, ip, ua, code))
        conn.execute("""UPDATE cards SET status='active', device=?, 
                        activate_ms=CASE WHEN activate_ms=0 THEN ? ELSE activate_ms END,
                        exp_ms=?, last_ms=? WHERE code=?""", (device, n, exp, n, code))

        token = secrets.token_hex(24)
        thash = hashlib.sha256(token.encode()).hexdigest()
        conn.execute("INSERT INTO tokens(thash,device,code,exp_ms,created_ms,last_ms,ip) VALUES(?,?,?,?,?,?,?)",
                     (thash, device, code, exp, n, n, ip))
        log(conn, "act", device, code, ip, {"ver": ver})

    srv = now_ms()
    canon = "A1|%s|%s|%d|%s|%d" % (code, device, exp, token, srv)
    return {"ok": True, "code": fmt(code), "exp": exp, "token": token, "device": device,
            "srv": srv, "plan": max(1, (exp - now_ms()) // DAY), "sig": sign_ed(canon)}


def do_heartbeat(body, ip, ua):
    token = str(body.get("token", ""))
    device = str(body.get("device", "")).upper()
    ver = int(body.get("ver", 0) or 0)
    ts = int(body.get("ts", 0) or 0)
    nonce = str(body.get("nonce", ""))
    sig = str(body.get("sig", "")).lower()

    want = hmac_hex("heartbeat\n%s\n%s\n%d\n%d\n%s" % (token, device, ver, ts, nonce))
    if not hmac.compare_digest(want, sig):
        return err("BAD_SIG", "签名校验失败")
    if abs(now_ms() - ts) > SKEW:
        return err("BAD_TS", "时间戳超差")

    with db() as conn:
        if not consume_nonce(conn, device, nonce):
            return err("REPLAY", "请求重复")
        if not rate_ok(conn, ip):
            return err("RATE", "请求过于频繁")
        thash = hashlib.sha256(token.encode()).hexdigest()
        t = conn.execute("SELECT * FROM tokens WHERE thash=?", (thash,)).fetchone()
        if not t or t["device"] != device:
            return err("BAD_TOKEN", "会话无效，请重新激活")
        if t["exp_ms"] <= now_ms():
            return err("EXPIRED", "授权已到期")
        rs = banned_reason(conn, device, t["code"], ip)
        if rs:
            conn.execute("UPDATE devices SET status='banned' WHERE device=?", (device,))
            log(conn, "hb_ban", device, t["code"], ip, {"banned": rs})
            return err("BANNED", "设备已被封禁")

        n = now_ms()
        conn.execute("UPDATE tokens SET last_ms=?, ip=? WHERE thash=?", (n, ip, thash))
        conn.execute("UPDATE devices SET last_ms=?, ver=?, ip=? WHERE device=?", (n, ver, ip, device))
        log(conn, "hb", device, t["code"], ip, {"ver": ver})
        upd = conn.execute("SELECT v FROM meta WHERE k='update'").fetchone()
        update = json.loads(upd["v"]) if upd else {}

    srv = now_ms()
    canon = "H1|%s|%s|%d|%d|ok" % (t["code"], device, t["exp_ms"], srv)
    return {"ok": True, "code": fmt(t["code"]), "exp": t["exp_ms"], "srv": srv,
            "update": update, "sig": sign_ed(canon)}


def do_admin(body, ip):
    op = str(body.get("op", ""))
    n = now_ms()

    with db() as conn:
        if op == "gen":
            count = max(1, min(int(body.get("count", 1)), 500))
            days = max(1, int(body.get("days", 30)))
            dev = str(body.get("dev", "")).upper()
            if dev and len(dev) != 16:
                return err("BAD_DEVICE", "设备号应为 16 位")
            dh = dev_hash(dev) if dev else 0
            mx = conn.execute("SELECT COALESCE(MAX(serial),0) FROM cards").fetchone()[0]
            serial = mx + 1
            out = []
            for _ in range(count):
                if serial > MAX_SERIAL:
                    return err("SERIAL_FULL", "流水号已用尽")
                code = make_code(days, serial, dh)
                conn.execute("""INSERT INTO cards(code,serial,days,dev_hash,exp_ms,status,note,created_ms)
                                VALUES(?,?,?,?,0,'stock',?,?)""",
                             (code, serial, days, dh, body.get("note", ""), n))
                out.append(fmt(code))
                serial += 1
            log(conn, "gen", "", "", ip, {"count": count, "days": days})
            return {"ok": True, "codes": out, "days": days, "device": dev or None}

        if op in ("ban", "unban"):
            scope = str(body.get("scope", "device"))
            if scope not in ("device", "code", "ip"):
                return err("BAD_SCOPE", "scope 只能是 device/code/ip")
            value = str(body.get("value", "")).strip()
            if scope == "code":
                value = normalize(value)
            if scope == "device":
                value = value.upper()
            if not value:
                return err("BAD_VALUE", "value 为空")
            if op == "ban":
                conn.execute("INSERT OR REPLACE INTO bans(scope,value,reason,created_ms) VALUES(?,?,?,?)",
                             (scope, value, body.get("reason", ""), n))
                if scope == "device":
                    conn.execute("UPDATE devices SET status='banned' WHERE device=?", (value,))
                if scope == "code":
                    conn.execute("UPDATE cards SET status='banned' WHERE code=?", (value,))
            else:
                conn.execute("DELETE FROM bans WHERE scope=? AND value=?", (scope, value))
                if scope == "device":
                    conn.execute("UPDATE devices SET status='ok' WHERE device=?", (value,))
                if scope == "code":
                    conn.execute("UPDATE cards SET status='active' WHERE code=?", (value,))
            log(conn, op, value if scope == "device" else "", value if scope == "code" else "", ip,
                {"scope": scope})
            mirror_ban(conn)
            return {"ok": True, "scope": scope, "value": value, "op": op}

        if op == "bind":
            code = normalize(str(body.get("code", "")))
            dev = str(body.get("device", "")).upper()
            if len(dev) != 16:
                return err("BAD_DEVICE", "设备号应为 16 位")
            conn.execute("UPDATE cards SET device=? WHERE code=?", (dev, code))
            return {"ok": True, "code": fmt(code), "device": dev}

        if op == "unbind":
            code = normalize(str(body.get("code", "")))
            conn.execute("UPDATE cards SET device=NULL, activate_ms=0 WHERE code=?", (code,))
            return {"ok": True, "code": fmt(code)}

        if op == "lookup":
            q = str(body.get("q", ""))
            cq = normalize(q)
            card = conn.execute("SELECT * FROM cards WHERE code=?", (cq,)).fetchone()
            dv = conn.execute("SELECT * FROM devices WHERE device=?", (q.upper(),)).fetchone()
            bs = conn.execute("SELECT * FROM bans WHERE value IN (?,?)", (cq, q.upper())).fetchall()
            return {"ok": True, "card": dict(card) if card else None,
                    "device": dict(dv) if dv else None, "bans": [dict(x) for x in bs]}

        if op == "stats":
            one = lambda s: conn.execute(s).fetchone()[0]
            return {"ok": True, "cards": one("SELECT COUNT(*) FROM cards"),
                    "active": one("SELECT COUNT(*) FROM cards WHERE status='active'"),
                    "stock": one("SELECT COUNT(*) FROM cards WHERE status='stock'"),
                    "devices": one("SELECT COUNT(*) FROM devices"),
                    "banned": one("SELECT COUNT(*) FROM bans WHERE scope='device'"),
                    "hb24h": one("SELECT COUNT(*) FROM events WHERE kind='hb' AND ts>%d" % (n - DAY))}

        if op == "setupdate":
            obj = {"versionCode": int(body.get("versionCode", 0)),
                   "versionName": str(body.get("versionName", "")),
                   "minVersionCode": int(body.get("minVersionCode", 0)),
                   "force": bool(body.get("force")),
                   "url": str(body.get("url", "")),
                   "size": int(body.get("size", 0)),
                   "sha256": str(body.get("sha256", "")).lower(),
                   "note": str(body.get("note", "")),
                   "pubMs": n}
            conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('update',?)",
                         (json.dumps(obj, ensure_ascii=False),))
            write_public("update.json", json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
            return {"ok": True, "update": obj}

    return err("BAD_OP", "未知操作")


def write_public(name, text):
    try:
        with open(os.path.join(PUB, name), "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def mirror_ban(conn):
    rows = conn.execute("SELECT scope,value,reason FROM bans ORDER BY created_ms DESC LIMIT 5000").fetchall()
    lines = ["# zd ban list (auto-generated)"]
    for r in rows:
        tag = {"device": "D", "code": "C", "ip": "I"}[r["scope"]]
        lines.append("%s:%s%s" % (tag, r["value"], ("  # " + r["reason"]) if r["reason"] else ""))
    write_public("ban.txt", "\n".join(lines) + "\n")


def get_update(conn):
    row = conn.execute("SELECT v FROM meta WHERE k='update'").fetchone()
    return json.loads(row["v"]) if row else {}


class H(BaseHTTPRequestHandler):
    server_version = "zd-license/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def _send(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(raw)))
        self.send_header("access-control-allow-origin", "*")
        self.send_header("access-control-allow-headers", "content-type,authorization")
        self.send_header("access-control-allow-methods", "POST,GET,OPTIONS")
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return None

    def ip(self):
        xff = self.headers.get("x-forwarded-for", "")
        return (xff.split(",")[0].strip() if xff else self.client_address[0]) or "0.0.0.0"

    def do_OPTIONS(self):
        self._send(204, {})

    def do_GET(self):
        p = urlparse(self.path).path.rstrip("/") or "/"
        if p in ("/", "/v1/ping"):
            return self._send(200, {"ok": True, "srv": now_ms(), "v": "1.0.0"})
        if p == "/v1/update":
            with db() as conn:
                u = get_update(conn)
            srv = now_ms()
            canon = "U1|%d|%s|%d" % (u.get("versionCode", 0), u.get("sha256", ""), srv)
            return self._send(200, {"ok": True, "update": u, "srv": srv, "sig": sign_ed(canon)})
        if p == "/v1/banlist":
            with db() as conn:
                rows = conn.execute("SELECT scope,value FROM bans LIMIT 5000").fetchall()
            return self._send(200, {"ok": True, "list": [dict(r) for r in rows]})
        return self._send(404, err("NOT_FOUND", "路径不存在"))

    def do_POST(self):
        p = urlparse(self.path).path.rstrip("/") or "/"
        body = self._body()
        if body is None:
            return self._send(200, err("BAD_JSON", "请求体不是 JSON"))
        ip = self.ip()

        if p == "/v1/activate":
            return self._send(200, do_activate(body, ip, self.headers.get("user-agent", "")))
        if p == "/v1/heartbeat":
            return self._send(200, do_heartbeat(body, ip, self.headers.get("user-agent", "")))
        if p == "/v1/admin":
            tk = (self.headers.get("authorization") or "").replace("Bearer ", "").strip()
            if not ADMIN_TOKEN or not hmac.compare_digest(tk, ADMIN_TOKEN):
                return self._send(401, err("NO_AUTH", "管理口令错误"))
            with _lock:
                return self._send(200, do_admin(body, ip))
        return self._send(404, err("NOT_FOUND", "路径不存在"))


def main():
    if not HMAC_KEY or not APP_SECRET or not ADMIN_TOKEN or not os.environ.get("ZD_ED_PRIV"):
        print("缺少环境变量：ZD_HMAC_KEY / ZD_APP_SECRET / ZD_ADMIN_TOKEN / ZD_ED_PRIV")
        sys.exit(2)
    init_db()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("ZD_PORT", "8787"))
    host = os.environ.get("ZD_HOST", "0.0.0.0")
    print("zd-license 已启动  http://%s:%d   db=%s   public=%s" % (host, port, DB_PATH, PUB))
    ThreadingHTTPServer((host, port), H).serve_forever()


if __name__ == "__main__":
    main()
