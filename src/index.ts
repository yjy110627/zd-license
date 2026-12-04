// zd-license · Cloudflare Worker 单文件路由
// 部署： GitHub 仓库 → Actions → wrangler deploy（见 .github/workflows/deploy.yml）

import { parseCode, normalizeCode, fmtCode, devHash, hmacHex, sha256hex, makeCode, DAY } from "./crypto";

export interface Env {
  DB: D1Database;
  LICENSE_HMAC_KEY: string; // 与客户端/卡密工具同一把 32 字节 key
  APP_SECRET: string;       // 客户端请求签名密钥（可换）
  ADMIN_TOKEN: string;      // 管理接口 Bearer
  ED_PRIV_PKCS8: string;    // Ed25519 私钥 base64(PKCS8 DER)
  GH_TOKEN?: string;        // 镜像回写用
  GH_REPO?: string;         // owner/repo
  GH_BRANCH?: string;
  ALLOW_LEGACY?: string;    // "1" 允许未入库的离线码直通
  SKEW_MS?: string;         // 时间戳容差，默认 10 分钟
}

const CORS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "content-type,authorization",
  "access-control-allow-methods": "POST,GET,OPTIONS",
  "access-control-max-age": "86400",
};

const enc = new TextEncoder();

function J(o: unknown, s = 200): Response {
  return new Response(JSON.stringify(o), {
    status: s,
    headers: { "content-type": "application/json; charset=utf-8", ...CORS },
  });
}
const ERR = (e: string, msg: string, s = 200) => J({ ok: false, e, msg }, s);
const OK = (o: Record<string, unknown>) => J({ ok: true, ...o });

function eq(a: string, b: string): boolean {
  if (!a || !b || a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

function b64utf8(s: string): string {
  const b = enc.encode(s);
  let bin = "";
  for (const x of b) bin += String.fromCharCode(x);
  return btoa(bin);
}

async function signEd(env: Env, msg: string): Promise<string> {
  const der = Uint8Array.from(atob(env.ED_PRIV_PKCS8), (c) => c.charCodeAt(0));
  const k = await crypto.subtle.importKey("pkcs8", der, { name: "Ed25519" }, false, ["sign"]);
  const s = new Uint8Array(await crypto.subtle.sign({ name: "Ed25519" }, k, enc.encode(msg)));
  let out = "";
  for (const x of s) out += x.toString(16).padStart(2, "0");
  return out;
}

function ipOf(req: Request): string {
  return req.headers.get("cf-connecting-ip") || req.headers.get("x-real-ip") || "0.0.0.0";
}

async function ev(env: Env, kind: string, device: string, code: string, ip: string, detail: unknown) {
  await env.DB.prepare("INSERT INTO events(ts,kind,device,code,ip,detail) VALUES(?1,?2,?3,?4,?5,?6)")
    .bind(Date.now(), kind, device || "", code || "", ip || "", JSON.stringify(detail ?? {})).run();
}

async function rateOk(env: Env, ip: string): Promise<boolean> {
  const r = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM events WHERE ip=?1 AND ts>?2 AND kind IN ('act','hb')",
  ).bind(ip, Date.now() - 60000).first<{ n: number }>();
  return (r?.n ?? 0) < 90;
}

async function isBanned(env: Env, device: string, code: string, ip: string): Promise<string | null> {
  const r = await env.DB.prepare(
    `SELECT scope, value, reason FROM bans
      WHERE (scope='device' AND value=?1) OR (scope='code' AND value=?2) OR (scope='ip' AND value=?3)
      LIMIT 1`,
  ).bind((device || "").toUpperCase(), normalizeCode(code), ip).first<{ scope: string; value: string; reason: string }>();
  if (r) return r.reason || `banned:${r.scope}`;
  const d = await env.DB.prepare("SELECT status FROM devices WHERE device=?1")
    .bind((device || "").toUpperCase()).first<{ status: string }>();
  if (d && d.status === "banned") return "device_banned";
  return null;
}

async function checkSig(env: Env, kind: string, fields: string[], sig: string): Promise<boolean> {
  const msg = [kind, ...fields].join("\n");
  const want = await hmacHex(env.APP_SECRET, msg);
  return eq(want, (sig || "").toLowerCase());
}

async function consumeNonce(env: Env, device: string, nonce: string): Promise<boolean> {
  if (!nonce || nonce.length < 8) return false;
  const k = `${device}:${nonce}`;
  const now = Date.now();
  const r = await env.DB.prepare("INSERT OR IGNORE INTO nonces(k,ts) VALUES(?1,?2)").bind(k, now).run();
  if (!r.meta.changes) return false;
  await env.DB.prepare("DELETE FROM nonces WHERE ts < ?1").bind(now - 900000).run();
  return true;
}

// ---------------- 业务 ----------------

async function activate(req: Request, env: Env, raw: string): Promise<Response> {
  const ip = ipOf(req);
  let b: any;
  try { b = JSON.parse(raw); } catch { return ERR("BAD_JSON", "请求体不是 JSON"); }
  const code = normalizeCode(String(b.code || ""));
  const device = String(b.device || "").toUpperCase();
  const ver = Number(b.ver || 0);
  const ts = Number(b.ts || 0);
  const nonce = String(b.nonce || "");
  const sig = String(b.sig || "");

  if (!(await checkSig(env, "activate", [code, device, String(ver), String(ts), nonce], sig)))
    return ERR("BAD_SIG", "签名校验失败");
  if (Math.abs(Date.now() - ts) > Number(env.SKEW_MS || 600000))
    return ERR("BAD_TS", "时间戳超差，请校准设备时间");
  if (!(await consumeNonce(env, device, nonce))) return ERR("REPLAY", "请求重复");
  if (!(await rateOk(env, ip))) return ERR("RATE", "请求过于频繁", 429);
  if (device.length !== 16) return ERR("BAD_DEVICE", "设备号应为 16 位");

  const banned = await isBanned(env, device, code, ip);
  if (banned) {
    await ev(env, "act_ban", device, code, ip, { banned });
    return ERR("BANNED", "设备或卡密已被封禁");
  }

  const now = Date.now();
  let row = await env.DB.prepare("SELECT * FROM cards WHERE code=?1").bind(code).first<any>();
  const parsed = await parseCode(code, env.LICENSE_HMAC_KEY);

  if (!row) {
    if (env.ALLOW_LEGACY !== "1" || !parsed) {
      await ev(env, "act_fail", device, code, ip, { why: "no_card" });
      return ERR("BAD_CODE", "卡密不存在");
    }
    await env.DB.prepare(
      `INSERT INTO cards(code,serial,days,dev_hash,exp_ms,status,created_ms)
       VALUES(?1,?2,?3,?4,?5,'legacy',?6)`,
    ).bind(parsed.code, parsed.serial, parsed.days, parsed.dev, parsed.expMs, now).run();
    row = await env.DB.prepare("SELECT * FROM cards WHERE code=?1").bind(code).first<any>();
  }

  if (row.status === "banned" || row.status === "revoked")
    return ERR("BANNED", "卡密已作废");

  const dh = await devHash(device);
  if (row.dev_hash !== 0 && row.dev_hash !== dh) {
    await ev(env, "act_fail", device, code, ip, { why: "dev_mismatch" });
    return ERR("DEV_MISMATCH", "该卡密绑定了其他设备");
  }
  if (row.device && row.device !== device) {
    await ev(env, "act_fail", device, code, ip, { why: "code_used", bound: row.device });
    return ERR("CODE_USED", "该卡密已被其他设备激活，请使用原设备或联系客服解绑");
  }

  let exp = row.exp_ms && row.status === "legacy" ? row.exp_ms : 0;
  if (!exp) {
    const base = row.activate_ms || now;
    exp = base + row.days * DAY;
    if (row.exp_ms > 0) exp = Math.min(exp, row.exp_ms);
  }
  if (exp <= now) {
    await ev(env, "act_expired", device, code, ip, { exp });
    return ERR("EXPIRED", "卡密已过期");
  }

  await env.DB.prepare(
    `INSERT INTO devices(device,first_ms,last_ms,ver,ip,ua,code,status)
     VALUES(?1,?2,?2,?3,?4,?5,?6,'ok')
     ON CONFLICT(device) DO UPDATE SET last_ms=excluded.last_ms, ver=excluded.ver,
       ip=excluded.ip, ua=excluded.ua, code=excluded.code`,
  ).bind(device, now, ver, ip, req.headers.get("user-agent") || "", code).run();

  await env.DB.prepare(
    `UPDATE cards SET status='active', device=?2, activate_ms=CASE WHEN activate_ms=0 THEN ?3 ELSE activate_ms END,
       exp_ms=?4, last_ms=?3 WHERE code=?1`,
  ).bind(code, device, now, exp).run();

  const token = crypto.randomUUID().replace(/-/g, "") + crypto.randomUUID().replace(/-/g, "").slice(0, 16);
  const thash = await sha256hex(token);
  await env.DB.prepare(
    "INSERT INTO tokens(thash,device,code,exp_ms,created_ms,last_ms,ip) VALUES(?1,?2,?3,?4,?5,?5,?6)",
  ).bind(thash, device, code, exp, now, ip).run();

  await ev(env, "act", device, code, ip, { ver });

  const srv = Date.now();
  const canon = `A1|${code}|${device}|${exp}|${token}|${srv}`;
  return OK({
    code: fmtCode(code), exp, token, device, srv,
    plan: Math.ceil((exp - now) / DAY), sig: await signEd(env, canon),
  });
}

async function heartbeat(req: Request, env: Env, raw: string): Promise<Response> {
  const ip = ipOf(req);
  let b: any;
  try { b = JSON.parse(raw); } catch { return ERR("BAD_JSON", "请求体不是 JSON"); }
  const token = String(b.token || "");
  const device = String(b.device || "").toUpperCase();
  const ver = Number(b.ver || 0);
  const ts = Number(b.ts || 0);
  const nonce = String(b.nonce || "");
  const sig = String(b.sig || "");

  if (!(await checkSig(env, "heartbeat", [token, device, String(ver), String(ts), nonce], sig)))
    return ERR("BAD_SIG", "签名校验失败");
  if (Math.abs(Date.now() - ts) > Number(env.SKEW_MS || 600000))
    return ERR("BAD_TS", "时间戳超差");
  if (!(await consumeNonce(env, device, nonce))) return ERR("REPLAY", "请求重复");
  if (!(await rateOk(env, ip))) return ERR("RATE", "请求过于频繁", 429);

  const thash = await sha256hex(token);
  const t = await env.DB.prepare("SELECT * FROM tokens WHERE thash=?1").bind(thash).first<any>();
  if (!t || t.device !== device) return ERR("BAD_TOKEN", "会话无效，请重新激活");
  if (t.exp_ms <= Date.now()) return ERR("EXPIRED", "授权已到期");

  const banned = await isBanned(env, device, t.code, ip);
  if (banned) {
    await env.DB.prepare("UPDATE devices SET status='banned' WHERE device=?1").bind(device).run();
    await ev(env, "hb_ban", device, t.code, ip, { banned });
    return ERR("BANNED", "设备已被封禁");
  }

  const now = Date.now();
  await env.DB.prepare("UPDATE tokens SET last_ms=?2, ip=?3 WHERE thash=?1").bind(thash, now, ip).run();
  await env.DB.prepare("UPDATE devices SET last_ms=?2, ver=?3, ip=?4 WHERE device=?1")
    .bind(device, now, ver, ip).run();
  await ev(env, "hb", device, t.code, ip, { ver });

  const upd = await env.DB.prepare("SELECT v FROM meta WHERE k='update'").first<{ v: string }>();
  let update: any = {};
  try { update = JSON.parse(upd?.v || "{}"); } catch { update = {}; }

  const srv = Date.now();
  const canon = `H1|${t.code}|${device}|${t.exp_ms}|${srv}|ok`;
  return OK({
    code: fmtCode(t.code), exp: t.exp_ms, srv,
    update, sig: await signEd(env, canon),
  });
}

// ---------------- 管理 ----------------

async function ghPut(env: Env, path: string, content: string, msg: string): Promise<void> {
  if (!env.GH_TOKEN || !env.GH_REPO) return;
  const branch = env.GH_BRANCH || "main";
  const api = `https://api.github.com/repos/${env.GH_REPO}/contents/${path}`;
  const h = {
    authorization: `Bearer ${env.GH_TOKEN}`,
    accept: "application/vnd.github+json",
    "user-agent": "zd-license-worker",
    "content-type": "application/json",
  };
  let sha: string | undefined;
  const g = await fetch(`${api}?ref=${branch}`, { headers: h });
  if (g.ok) sha = ((await g.json()) as any).sha;
  const body: any = { message: msg, content: b64utf8(content), branch };
  if (sha) body.sha = sha;
  await fetch(api, { method: "PUT", headers: h, body: JSON.stringify(body) });
}

async function mirror(env: Env): Promise<void> {
  const r = await env.DB.prepare("SELECT scope,value,reason FROM bans ORDER BY created_ms DESC LIMIT 5000").all<any>();
  const lines = ["# zd ban list  (auto-generated by zd-license)"];
  for (const x of r.results || []) {
    const tag = x.scope === "device" ? "D" : x.scope === "code" ? "C" : "I";
    lines.push(`${tag}:${x.value}${x.reason ? "  # " + x.reason : ""}`);
  }
  await ghPut(env, "ban.txt", lines.join("\n") + "\n", "sync ban list");
  const upd = await env.DB.prepare("SELECT v FROM meta WHERE k='update'").first<{ v: string }>();
  if (upd) await ghPut(env, "update.json", JSON.stringify(JSON.parse(upd.v), null, 2) + "\n", "sync update.json");
}

async function admin(req: Request, env: Env, raw: string, ctx: ExecutionContext): Promise<Response> {
  const auth = req.headers.get("authorization") || "";
  const tk = auth.replace(/^Bearer\s+/i, "");
  if (!eq(tk, env.ADMIN_TOKEN)) return ERR("NO_AUTH", "管理口令错误", 401);

  let b: any;
  try { b = JSON.parse(raw || "{}"); } catch { return ERR("BAD_JSON", "请求体不是 JSON"); }
  const op = String(b.op || "");
  const now = Date.now();

  if (op === "gen") {
    const count = Math.min(Math.max(Number(b.count || 1), 1), 500);
    const days = Math.max(Number(b.days || 30), 1);
    const dev = String(b.dev || "").toUpperCase();
    const dh = dev ? await devHash(dev) : 0;
    if (dev && dev.length !== 16) return ERR("BAD_DEVICE", "设备号应为 16 位");
    const mx = await env.DB.prepare("SELECT COALESCE(MAX(serial),0) AS s FROM cards").first<{ s: number }>();
    let serial = (mx?.s ?? 0) + 1;
    const out: string[] = [];
    for (let i = 0; i < count; i++) {
      if (serial > 16383) return ERR("SERIAL_FULL", "流水号已用尽");
      const code = await makeCode(env.LICENSE_HMAC_KEY, days, serial, dh);
      await env.DB.prepare(
        `INSERT INTO cards(code,serial,days,dev_hash,exp_ms,status,note,created_ms)
         VALUES(?1,?2,?3,?4,0,'stock',?5,?6)`,
      ).bind(code, serial, days, dh, b.note || "", now).run();
      out.push(fmtCode(code));
      serial++;
    }
    await ev(env, "gen", "", "", ipOf(req), { count, days, dev });
    return OK({ codes: out, days, device: dev || null });
  }

  if (op === "ban" || op === "unban") {
    const scope = String(b.scope || "device");
    if (!["device", "code", "ip"].includes(scope)) return ERR("BAD_SCOPE", "scope 只能是 device/code/ip");
    let value = String(b.value || "").trim();
    if (scope === "code") value = normalizeCode(value);
    if (scope === "device") value = value.toUpperCase();
    if (!value) return ERR("BAD_VALUE", "value 为空");

    if (op === "ban") {
      await env.DB.prepare("INSERT OR REPLACE INTO bans(scope,value,reason,created_ms) VALUES(?1,?2,?3,?4)")
        .bind(scope, value, b.reason || "", now).run();
      if (scope === "device")
        await env.DB.prepare("UPDATE devices SET status='banned' WHERE device=?1").bind(value).run();
      if (scope === "code")
        await env.DB.prepare("UPDATE cards SET status='banned' WHERE code=?1").bind(value).run();
    } else {
      await env.DB.prepare("DELETE FROM bans WHERE scope=?1 AND value=?2").bind(scope, value).run();
      if (scope === "device")
        await env.DB.prepare("UPDATE devices SET status='ok' WHERE device=?1").bind(value).run();
      if (scope === "code")
        await env.DB.prepare("UPDATE cards SET status='active' WHERE code=?1").bind(value).run();
    }
    await ev(env, op, scope === "device" ? value : "", scope === "code" ? value : "", ipOf(req), { scope, value });
    ctx.waitUntil(mirror(env));
    return OK({ scope, value, op });
  }

  if (op === "bind") {
    const code = normalizeCode(String(b.code || ""));
    const dev = String(b.device || "").toUpperCase();
    if (dev.length !== 16) return ERR("BAD_DEVICE", "设备号应为 16 位");
    await env.DB.prepare("UPDATE cards SET device=?2 WHERE code=?1").bind(code, dev).run();
    await ev(env, "bind", dev, code, ipOf(req), {});
    return OK({ code: fmtCode(code), device: dev });
  }

  if (op === "unbind") {
    const code = normalizeCode(String(b.code || ""));
    await env.DB.prepare("UPDATE cards SET device=NULL, activate_ms=0 WHERE code=?1").bind(code).run();
    return OK({ code: fmtCode(code) });
  }

  if (op === "lookup") {
    const q = String(b.q || "");
    const cq = normalizeCode(q);
    const card = await env.DB.prepare("SELECT * FROM cards WHERE code=?1").bind(cq).first<any>();
    const dev = await env.DB.prepare("SELECT * FROM devices WHERE device=?1").bind(q.toUpperCase()).first<any>();
    const bd = await env.DB.prepare("SELECT * FROM bans WHERE value IN (?1,?2)").bind(cq, q.toUpperCase()).all<any>();
    return OK({ card, device: dev, bans: bd.results || [] });
  }

  if (op === "stats") {
    const one = async (sql: string) => (await env.DB.prepare(sql).first<{ n: number }>())?.n ?? 0;
    return OK({
      cards: await one("SELECT COUNT(*) n FROM cards"),
      active: await one("SELECT COUNT(*) n FROM cards WHERE status='active'"),
      stock: await one("SELECT COUNT(*) n FROM cards WHERE status='stock'"),
      devices: await one("SELECT COUNT(*) n FROM devices"),
      banned: await one("SELECT COUNT(*) n FROM bans WHERE scope='device'"),
      hb24h: await one(`SELECT COUNT(*) n FROM events WHERE kind='hb' AND ts>${Date.now() - DAY}`),
    });
  }

  if (op === "setupdate") {
    const obj = {
      versionCode: Number(b.versionCode || 0),
      versionName: String(b.versionName || ""),
      minVersionCode: Number(b.minVersionCode || 0),
      force: !!b.force,
      url: String(b.url || ""),
      size: Number(b.size || 0),
      sha256: String(b.sha256 || "").toLowerCase(),
      note: String(b.note || ""),
      pubMs: now,
    };
    await env.DB.prepare("INSERT OR REPLACE INTO meta(k,v) VALUES('update',?1)")
      .bind(JSON.stringify(obj)).run();
    ctx.waitUntil(mirror(env));
    return OK({ update: obj });
  }

  return ERR("BAD_OP", "未知操作");
}

// ---------------- 入口 ----------------

export default {
  async fetch(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(req.url);
    const p = url.pathname.replace(/\/+$/, "") || "/";
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
    try {
      if (p === "/" || p === "/v1/ping")
        return J({ ok: true, srv: Date.now(), v: "1.0.0" });
      if (p === "/v1/banlist") {
        const r = await env.DB.prepare("SELECT scope,value FROM bans LIMIT 5000").all<any>();
        return J({ ok: true, list: r.results || [] });
      }
      if (p === "/v1/update") {
        const row = await env.DB.prepare("SELECT v FROM meta WHERE k='update'").first<{ v: string }>();
        let u: any = {};
        try { u = JSON.parse(row?.v || "{}"); } catch { u = {}; }
        const srv = Date.now();
        const canon = `U1|${u.versionCode || 0}|${u.sha256 || ""}|${srv}`;
        return J({ ok: true, update: u, srv, sig: await signEd(env, canon) });
      }
      if (req.method !== "POST") return ERR("BAD_METHOD", "只接受 POST", 405);
      const raw = await req.text();
      if (p === "/v1/activate") return await activate(req, env, raw);
      if (p === "/v1/heartbeat") return await heartbeat(req, env, raw);
      if (p === "/v1/admin") return await admin(req, env, raw, ctx);
      return ERR("NOT_FOUND", "路径不存在", 404);
    } catch (e: any) {
      return ERR("SERVER", String(e?.message || e), 500);
    }
  },
};
