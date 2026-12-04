// zd-license · GitHub-as-DB 版（不需要 D1 权限，只要有 Workers Scripts:Edit）
// 状态存在仓库的 zd_state.json，每次写入带 sha 冲突重试；心跳只读不写，避免刷 commit。

import { parseCode, normalizeCode, fmtCode, devHash, hmacHex, sha256hex, makeCode, DAY } from "./crypto";

export interface Env {
  LICENSE_HMAC_KEY: string;
  APP_SECRET: string;
  ADMIN_TOKEN: string;
  ED_PRIV_PKCS8: string;
  GH_TOKEN: string;
  GH_REPO: string;
  GH_BRANCH?: string;
  ALLOW_LEGACY?: string;
  SKEW_MS?: string;
}

interface Card { serial: number; days: number; dev_hash: number; exp_ms: number; status: string;
  device?: string; activate_ms: number; last_ms: number; note?: string; created_ms: number }
interface Dev { first_ms: number; last_ms: number; ver: number; ip: string; ua: string; code: string; status: string }
interface Ban { scope: string; value: string; reason: string; created_ms: number }
interface Tok { device: string; code: string; exp_ms: number; created_ms: number; last_ms: number; ip: string }

interface State {
  cards: Record<string, Card>;
  devices: Record<string, Dev>;
  bans: Ban[];
  tokens: Record<string, Tok>;
  meta: { update?: any };
  serial: number;
}

const EMPTY: State = { cards: {}, devices: {}, bans: [], tokens: {}, meta: {}, serial: 0 };
const PATH = "zd_state.json";

const CORS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "content-type,authorization",
  "access-control-allow-methods": "POST,GET,OPTIONS",
};
const enc = new TextEncoder();
const dec = new TextDecoder();

const J = (o: unknown, s = 200) =>
  new Response(JSON.stringify(o), { status: s, headers: { "content-type": "application/json; charset=utf-8", ...CORS } });
const ERR = (e: string, msg: string, s = 200) => J({ ok: false, e, msg }, s);
const OK = (o: Record<string, unknown>) => J({ ok: true, ...o });

function eq(a: string, b: string) {
  if (!a || !b || a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

async function signEd(env: Env, msg: string): Promise<string> {
  const der = Uint8Array.from(atob(env.ED_PRIV_PKCS8), (c) => c.charCodeAt(0));
  const k = await crypto.subtle.importKey("pkcs8", der, { name: "Ed25519" }, false, ["sign"]);
  const s = new Uint8Array(await crypto.subtle.sign({ name: "Ed25519" }, k, enc.encode(msg)));
  let out = "";
  for (const x of s) out += x.toString(16).padStart(2, "0");
  return out;
}

function b64encode(s: string): string {
  const b = enc.encode(s);
  let bin = "";
  for (const x of b) bin += String.fromCharCode(x);
  return btoa(bin);
}
function b64decode(s: string): string {
  const bin = atob(s.replace(/\s/g, ""));
  const b = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) b[i] = bin.charCodeAt(i);
  return dec.decode(b);
}

function ghHeaders(env: Env) {
  return {
    authorization: `Bearer ${env.GH_TOKEN}`,
    accept: "application/vnd.github+json",
    "user-agent": "zd-license-worker",
    "content-type": "application/json",
  };
}

const api = (env: Env) => `https://api.github.com/repos/${env.GH_REPO}/contents/${PATH}`;

async function load(env: Env): Promise<{ st: State; sha: string }> {
  const r = await fetch(`${api(env)}?ref=${env.GH_BRANCH || "main"}&t=${Math.floor(Date.now() / 1000)}`, {
    headers: ghHeaders(env),
  });
  if (r.status === 404) return { st: JSON.parse(JSON.stringify(EMPTY)), sha: "" };
  if (!r.ok) throw new Error("load failed " + r.status);
  const js: any = await r.json();
  const st = JSON.parse(b64decode(js.content));
  for (const k of ["cards", "devices", "tokens"]) if (!st[k]) st[k] = {};
  if (!st.bans) st.bans = [];
  if (!st.meta) st.meta = {};
  if (!st.serial) st.serial = 0;
  return { st, sha: js.sha };
}

async function save(env: Env, st: State, sha: string, msg: string): Promise<boolean> {
  const body: any = {
    message: msg,
    content: b64encode(JSON.stringify(st)),
    branch: env.GH_BRANCH || "main",
  };
  if (sha) body.sha = sha;
  const r = await fetch(api(env), { method: "PUT", headers: ghHeaders(env), body: JSON.stringify(body) });
  return r.ok;
}

/** 读改写：写入冲突（有人在同时写）就重试，最多 3 次 */
type Mutation<T> = { out: T; dirty: boolean; msg: string };

async function mutate<T>(env: Env, fn: (st: State) => Promise<Mutation<T>> | Mutation<T>): Promise<T> {
  for (let i = 0; i < 3; i++) {
    const { st, sha } = await load(env);
    const { out, dirty, msg } = await fn(st);
    if (!dirty) return out;
    if (await save(env, st, sha, msg)) return out;
  }
  throw new Error("写入冲突，请重试");
}

// 重放缓存：isolate 内存，尽力而为
const nonces = new Map<string, number>();
function consumeNonce(k: string): boolean {
  const now = Date.now();
  for (const [key, t] of nonces) if (now - t > 900000) nonces.delete(key);
  if (nonces.has(k)) return false;
  nonces.set(k, now);
  return true;
}

function isBanned(st: State, device: string, code: string, ip: string): string | null {
  const hit = st.bans.find(
    (b) => (b.scope === "device" && b.value === device) || (b.scope === "code" && b.value === code) || (b.scope === "ip" && b.value === ip),
  );
  if (hit) return hit.reason || "banned:" + hit.scope;
  const d = st.devices[device];
  if (d && d.status === "banned") return "device_banned";
  return null;
}

// ---------- 业务 ----------

async function activate(req: Request, env: Env, raw: string): Promise<Response> {
  const ip = req.headers.get("cf-connecting-ip") || "0.0.0.0";
  let b: any;
  try { b = JSON.parse(raw); } catch { return ERR("BAD_JSON", "请求体不是 JSON"); }
  const code = normalizeCode(String(b.code || ""));
  const device = String(b.device || "").toUpperCase();
  const ver = Number(b.ver || 0), ts = Number(b.ts || 0);
  const nonce = String(b.nonce || ""), sig = String(b.sig || "").toLowerCase();

  const want = await hmacHex(env.APP_SECRET, `activate\n${code}\n${device}\n${ver}\n${ts}\n${nonce}`);
  if (!eq(want, sig)) return ERR("BAD_SIG", "签名校验失败");
  if (Math.abs(Date.now() - ts) > Number(env.SKEW_MS || 600000)) return ERR("BAD_TS", "时间戳超差");
  if (!consumeNonce(device + ":" + nonce)) return ERR("REPLAY", "请求重复");
  if (device.length !== 16) return ERR("BAD_DEVICE", "设备号应为 16 位");

  const parsed = await parseCode(code, env.LICENSE_HMAC_KEY);
  const dh = await devHash(device);

  try {
    const res = await mutate(env, (st) => {
      const bad = isBanned(st, device, code, ip);
      if (bad) return { out: ERR("BANNED", "设备或卡密已被封禁"), dirty: false, msg: "" };

      let card = st.cards[code];
      if (!card) {
        if (env.ALLOW_LEGACY !== "1" || !parsed) return { out: ERR("BAD_CODE", "卡密不存在"), dirty: false, msg: "" };
        card = {
          serial: parsed.serial, days: parsed.days, dev_hash: parsed.dev, exp_ms: parsed.expMs,
          status: "legacy", activate_ms: 0, last_ms: 0, created_ms: Date.now(),
        };
        st.cards[code] = card;
      }
      if (card.status === "banned" || card.status === "revoked") return { out: ERR("BANNED", "卡密已作废"), dirty: false, msg: "" };

      if (card.dev_hash && card.dev_hash !== dh) return { out: ERR("DEV_MISMATCH", "该卡密绑定了其他设备"), dirty: false, msg: "" };
      if (card.device && card.device !== device)
        return { out: ERR("CODE_USED", "该卡密已被其他设备激活"), dirty: false, msg: "" };

      const now = Date.now();
      let exp = card.status === "legacy" && card.exp_ms ? card.exp_ms : (card.activate_ms || now) + card.days * DAY;
      if (card.exp_ms > 0) exp = Math.min(exp, card.exp_ms);
      if (exp <= now) return { out: ERR("EXPIRED", "卡密已过期"), dirty: false, msg: "" };

      card.status = "active";
      card.device = device;
      card.activate_ms = card.activate_ms || now;
      card.exp_ms = exp;
      card.last_ms = now;

      st.devices[device] = { first_ms: st.devices[device]?.first_ms || now, last_ms: now, ver, ip,
        ua: req.headers.get("user-agent") || "", code, status: "ok" };

      const token = crypto.randomUUID().replace(/-/g, "") + crypto.randomUUID().replace(/-/g, "").slice(0, 16);
      return { out: { token, exp, now }, dirty: true, msg: `activate ${device}` };
    });

    if (res instanceof Response) return res;
    const thash = await sha256hex(res.token);
    // token 单独落盘（第二次写，频率低，可接受）
    await mutate(env, (st) => {
      st.tokens[thash] = { device, code, exp_ms: res.exp, created_ms: res.now, last_ms: res.now, ip };
      return { out: null, dirty: true, msg: `token ${device}` };
    });

    const srv = Date.now();
    const canon = `A1|${code}|${device}|${res.exp}|${res.token}|${srv}`;
    return OK({ code: fmtCode(code), exp: res.exp, token: res.token, device, srv,
      plan: Math.ceil((res.exp - Date.now()) / DAY), sig: await signEd(env, canon) });
  } catch (e: any) {
    return ERR("SERVER", String(e?.message || e), 500);
  }
}

async function heartbeat(req: Request, env: Env, raw: string): Promise<Response> {
  const ip = req.headers.get("cf-connecting-ip") || "0.0.0.0";
  let b: any;
  try { b = JSON.parse(raw); } catch { return ERR("BAD_JSON", "请求体不是 JSON"); }
  const token = String(b.token || ""), device = String(b.device || "").toUpperCase();
  const ver = Number(b.ver || 0), ts = Number(b.ts || 0);
  const nonce = String(b.nonce || ""), sig = String(b.sig || "").toLowerCase();

  const want = await hmacHex(env.APP_SECRET, `heartbeat\n${token}\n${device}\n${ver}\n${ts}\n${nonce}`);
  if (!eq(want, sig)) return ERR("BAD_SIG", "签名校验失败");
  if (Math.abs(Date.now() - ts) > Number(env.SKEW_MS || 600000)) return ERR("BAD_TS", "时间戳超差");
  if (!consumeNonce(device + ":" + nonce)) return ERR("REPLAY", "请求重复");

  const thash = await sha256hex(token);
  const { st } = await load(env);       // 心跳只读，不产生 commit
  const t = st.tokens[thash];
  if (!t || t.device !== device) return ERR("BAD_TOKEN", "会话无效，请重新激活");
  if (t.exp_ms <= Date.now()) return ERR("EXPIRED", "授权已到期");
  const bad = isBanned(st, device, t.code, ip);
  if (bad) return ERR("BANNED", "设备已被封禁");

  const srv = Date.now();
  const canon = `H1|${t.code}|${device}|${t.exp_ms}|${srv}|ok`;
  return OK({ code: fmtCode(t.code), exp: t.exp_ms, srv, update: st.meta.update || {}, sig: await signEd(env, canon) });
}

async function admin(req: Request, env: Env, raw: string): Promise<Response> {
  const tk = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (!eq(tk, env.ADMIN_TOKEN)) return ERR("NO_AUTH", "管理口令错误", 401);
  let b: any;
  try { b = JSON.parse(raw || "{}"); } catch { return ERR("BAD_JSON", "请求体不是 JSON"); }
  const op = String(b.op || ""), now = Date.now();

  try {
    if (op === "gen") {
      const count = Math.min(Math.max(Number(b.count || 1), 1), 500);
      const days = Math.max(Number(b.days || 30), 1);
      const dev = String(b.dev || "").toUpperCase();
      if (dev && dev.length !== 16) return ERR("BAD_DEVICE", "设备号应为 16 位");
      const dh = dev ? await devHash(dev) : 0;
      const codes = await mutate(env, async (st) => {
        const out: string[] = [];
        let serial = Math.max(st.serial || 0, ...Object.values(st.cards).map((c) => c.serial || 0)) + 1;
        for (let i = 0; i < count; i++) {
          const code = await makeCode(env.LICENSE_HMAC_KEY, days, serial, dh);
          st.cards[code] = { serial, days, dev_hash: dh, exp_ms: 0, status: "stock",
            activate_ms: 0, last_ms: 0, note: b.note || "", created_ms: now };
          out.push(fmtCode(code));
          serial++;
        }
        st.serial = serial - 1;
        return { out, dirty: true, msg: `gen ${count} cards` };
      });
      return OK({ codes, days, device: dev || null });
    }

    if (op === "ban" || op === "unban") {
      const scope = String(b.scope || "device");
      if (!["device", "code", "ip"].includes(scope)) return ERR("BAD_SCOPE", "scope 非法");
      let value = String(b.value || "").trim();
      if (scope === "code") value = normalizeCode(value);
      if (scope === "device") value = value.toUpperCase();
      if (!value) return ERR("BAD_VALUE", "value 为空");
      await mutate(env, (st) => {
        st.bans = st.bans.filter((x) => !(x.scope === scope && x.value === value));
        if (op === "ban") {
          st.bans.push({ scope, value, reason: b.reason || "", created_ms: now });
          if (scope === "device" && st.devices[value]) st.devices[value].status = "banned";
          if (scope === "code" && st.cards[value]) st.cards[value].status = "banned";
        } else {
          if (scope === "device" && st.devices[value]) st.devices[value].status = "ok";
          if (scope === "code" && st.cards[value]) st.cards[value].status = "active";
        }
        return { out: null, dirty: true, msg: `${op} ${scope}:${value}` };
      });
      return OK({ scope, value, op });
    }

    if (op === "bind" || op === "unbind") {
      const code = normalizeCode(String(b.code || ""));
      const dev = String(b.device || "").toUpperCase();
      await mutate(env, (st) => {
        if (st.cards[code]) {
          if (op === "bind") st.cards[code].device = dev;
          else { st.cards[code].device = undefined; st.cards[code].activate_ms = 0; }
        }
        return { out: null, dirty: true, msg: `${op} ${code}` };
      });
      return OK({ code: fmtCode(code), device: dev });
    }

    if (op === "lookup") {
      const { st } = await load(env);
      const q = String(b.q || ""), cq = normalizeCode(q);
      return OK({ card: st.cards[cq] || null, device: st.devices[q.toUpperCase()] || null,
        bans: st.bans.filter((x) => x.value === cq || x.value === q.toUpperCase()) });
    }

    if (op === "stats") {
      const { st } = await load(env);
      const cards = Object.values(st.cards);
      return OK({
        cards: cards.length,
        active: cards.filter((c) => c.status === "active").length,
        stock: cards.filter((c) => c.status === "stock").length,
        devices: Object.keys(st.devices).length,
        banned: st.bans.filter((x) => x.scope === "device").length,
        hb24h: 0,
      });
    }

    if (op === "setupdate") {
      const obj = {
        versionCode: Number(b.versionCode || 0), versionName: String(b.versionName || ""),
        minVersionCode: Number(b.minVersionCode || 0), force: !!b.force,
        url: String(b.url || ""), urls: Array.isArray(b.urls) ? b.urls : [],
        size: Number(b.size || 0), sha256: String(b.sha256 || "").toLowerCase(),
        note: String(b.note || ""), pubMs: now,
      };
      await mutate(env, (st) => { st.meta.update = obj; return { out: null, dirty: true, msg: "setupdate" }; });
      return OK({ update: obj });
    }

    return ERR("BAD_OP", "未知操作");
  } catch (e: any) {
    return ERR("SERVER", String(e?.message || e), 500);
  }
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const p = new URL(req.url).pathname.replace(/\/+$/, "") || "/";
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
    try {
      if (p === "/" || p === "/v1/ping") return J({ ok: true, srv: Date.now(), v: "gh-1.0.0" });
      if (p === "/v1/update") {
        const { st } = await load(env);
        const u = st.meta.update || {};
        const srv = Date.now();
        const canon = `U1|${u.versionCode || 0}|${u.sha256 || ""}|${srv}`;
        return J({ ok: true, update: u, srv, sig: await signEd(env, canon) });
      }
      if (p === "/v1/banlist") {
        const { st } = await load(env);
        return J({ ok: true, list: st.bans.map((b) => ({ scope: b.scope, value: b.value })) });
      }
      if (req.method !== "POST") return ERR("BAD_METHOD", "只接受 POST", 405);
      const raw = await req.text();
      if (p === "/v1/activate") return await activate(req, env, raw);
      if (p === "/v1/heartbeat") return await heartbeat(req, env, raw);
      if (p === "/v1/admin") return await admin(req, env, raw);
      return ERR("NOT_FOUND", "路径不存在", 404);
    } catch (e: any) {
      return ERR("SERVER", String(e?.message || e), 500);
    }
  },
};
