'use strict';
/* zd-license CloudBase HTTP 云函数（Nodejs24.11，零第三方依赖）
 * 卡密/激活/心跳/封禁/更新，状态存 CloudBase PostgreSQL。
 * 接口与 server-py / Worker / CloudBase-Python 版完全一致。
 */
const http = require('http');
const crypto = require('crypto');

const DAY = 86400000;
const ALPHA = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const IDX = {}; for (let i = 0; i < ALPHA.length; i++) IDX[ALPHA[i]] = i;
const EPOCH_MS = Date.UTC(2026, 0, 1);
const MAX_DEV = 0xFFFFF, MAX_SERIAL = 0x3FFF;

const CFG = {
  hmac_key: process.env.ZD_HMAC_KEY || '',
  app_secret: process.env.ZD_APP_SECRET || '',
  admin_token: process.env.ZD_ADMIN_TOKEN || '',
  ed_priv: process.env.ZD_ED_PRIV || '',
  allow_legacy: (process.env.ZD_ALLOW_LEGACY || '1') === '1',
  skew_ms: parseInt(process.env.ZD_SKEW_MS || '600000', 10),
};
const CB_ENV = process.env.CB_ENV || '';
const CB_KEY = process.env.CB_APIKEY || '';
const APIBASE = `https://${CB_ENV}.api.tcloudbasegateway.com/v1/rdb/rest/zd_state`;
const PGH = { authorization: 'Bearer ' + CB_KEY, 'content-type': 'application/json',
              'user-agent': 'zd-license/1.0' };

// ---------- 工具 ----------
const now = () => Date.now();
const b32 = (v, w) => { let o = ''; for (let i = w - 1; i >= 0; i--) o += ALPHA[Number((v >> BigInt(5 * i)) & 31n)]; return o; };
function tagOf(payload) {
  const s = crypto.createHmac('sha256', CFG.hmac_key).update('ZD' + payload).digest();
  const v = (BigInt(s[0]) << 32n) | (BigInt(s[1]) << 24n) | (BigInt(s[2]) << 16n) | (BigInt(s[3]) << 8n) | BigInt(s[4]);
  return b32((v >> 5n) & 0x7FFFFFFFFn, 7);
}
function makeCode(days, serial, dev) {
  const p = b32((BigInt(days) << 34n) | (BigInt(serial) << 20n) | BigInt(dev || 0), 10);
  return 'ZD' + p + tagOf(p);
}
function normalize(s) {
  return String(s || '').toUpperCase().replace(/I/g, '1').replace(/L/g, '1').replace(/O/g, '0').replace(/[^A-Z0-9]/g, '');
}
function fmt(code) { return code.length === 19 ? `${code.slice(0,2)}-${code.slice(2,12)}-${code.slice(12)}` : code; }
function parseCode(raw) {
  const s = normalize(raw);
  if (s.length !== 19 || s.slice(0, 2) !== 'ZD') return null;
  const payload = s.slice(2, 12), tag = s.slice(12, 19);
  for (const c of payload + tag) if (!(c in IDX)) return null;
  if (tagOf(payload) !== tag) return null;
  let pv = 0n; for (const c of payload) pv = (pv << 5n) | BigInt(IDX[c]);
  return { code: s, days: Number((pv >> 34n) & 0xFFFFn), serial: Number((pv >> 20n) & BigInt(MAX_SERIAL)),
           dev: Number(pv & BigInt(MAX_DEV)), exp_ms: EPOCH_MS + Number((pv >> 34n) & 0xFFFFn) * DAY + DAY - 1 };
}
function devHash(device) {
  const h = crypto.createHash('sha256').update(String(device || '').trim().toUpperCase()).digest();
  return ((h[0] << 12) | (h[1] << 4) | (h[2] >> 4)) & MAX_DEV;
}
const sha256hex = s => crypto.createHash('sha256').update(s).digest('hex');
const hmacHex = msg => crypto.createHmac('sha256', CFG.app_secret).update(msg).digest('hex');
function signEd(msg) {
  const der = Buffer.from(CFG.ed_priv, 'base64');
  const key = crypto.createPrivateKey({ key: der, format: 'der', type: 'pkcs8' });
  return crypto.sign(null, Buffer.from(msg), key).toString('hex');
}
function eq(a, b) {
  a = String(a || ''); b = String(b || '');
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(Buffer.from(a), Buffer.from(b));
}
const err = (e, msg) => ({ ok: false, e, msg });
const emptyState = () => ({ cards: {}, devices: {}, bans: [], tokens: {}, meta: {}, serial: 0 });

// ---------- PG 存储（读改乐观锁，冲突重试） ----------
async function loadState() {
  const r = await fetch(APIBASE + '?id=eq.main', { headers: PGH });
  if (!r.ok) throw new Error('PG read ' + r.status);
  const j = await r.json();
  if (!j.length) return { st: emptyState(), ver: 0 };
  const row = j[0];
  const st = row.data || emptyState();
  if (!st.cards) st.cards = {}; if (!st.devices) st.devices = {};
  if (!st.bans) st.bans = []; if (!st.tokens) st.tokens = {}; if (!st.meta) st.meta = {};
  return { st, ver: row.ver || 0 };
}
async function saveState(st, ver) {
  const r = await fetch(APIBASE + `?id=eq.main&ver=eq.${ver}`, {
    method: 'PATCH',
    headers: { ...PGH, Prefer: 'return=representation' },
    body: JSON.stringify({ data: st, ver: ver + 1 }),
  });
  if (!r.ok) return false;
  try { const j = await r.json(); return Array.isArray(j) ? j.length > 0 : true; }
  catch (_) { return true; }
}
async function mutate(fn) {
  for (let i = 0; i < 5; i++) {
    const { st, ver } = await loadState();
    const { out, dirty } = fn(st);
    if (!dirty) return out;
    if (await saveState(st, ver)) return out;
  }
  throw new Error('状态写入冲突，请重试');
}

// ---------- 业务 ----------
function bannedReason(st, device, code, ip) {
  for (const b of st.bans) {
    if ((b.scope === 'device' && b.value === device) || (b.scope === 'code' && b.value === code) ||
        (b.scope === 'ip' && b.value === ip)) return b.reason || 'banned:' + b.scope;
  }
  const d = st.devices[device];
  if (d && d.status === 'banned') return 'device_banned';
  return null;
}
function doActivate(st, body, ip, ua) {
  const code = normalize(body.code), device = String(body.device || '').toUpperCase();
  const ver = parseInt(body.ver || 0, 10), ts = parseInt(body.ts || 0, 10);
  const nonce = String(body.nonce || ''), sig = String(body.sig || '').toLowerCase();
  if (!eq(hmacHex(`activate\n${code}\n${device}\n${ver}\n${ts}\n${nonce}`), sig)) return { out: err('BAD_SIG', '签名校验失败'), dirty: false };
  if (Math.abs(now() - ts) > CFG.skew_ms) return { out: err('BAD_TS', '时间戳超差，请校准设备时间'), dirty: false };
  if (device.length !== 16) return { out: err('BAD_DEVICE', '设备号应为 16 位'), dirty: false };
  st._nonces = st._nonces || {};
  if (nonce && st._nonces[nonce] && now() - st._nonces[nonce] < 900000) return { out: err('REPLAY', '请求重复'), dirty: false };
  if (nonce) { st._nonces[nonce] = now(); for (const k of Object.keys(st._nonces)) if (now() - st._nonces[k] > 900000) delete st._nonces[k]; }
  if (bannedReason(st, device, code, ip)) return { out: err('BANNED', '设备或卡密已被封禁'), dirty: false };
  let card = st.cards[code]; const parsed = parseCode(code);
  if (!card) {
    if (!CFG.allow_legacy || !parsed) return { out: err('BAD_CODE', '卡密不存在'), dirty: false };
    card = { serial: parsed.serial, days: parsed.days, dev_hash: parsed.dev, exp_ms: parsed.exp_ms,
             status: 'legacy', device: null, activate_ms: 0, last_ms: 0, note: '', created_ms: now() };
    st.cards[code] = card;
  }
  if (card.status === 'banned' || card.status === 'revoked') return { out: err('BANNED', '卡密已作废'), dirty: false };
  const dh = devHash(device);
  if (card.dev_hash && card.dev_hash !== dh) return { out: err('DEV_MISMATCH', '该卡密绑定了其他设备'), dirty: false };
  if (card.device && card.device !== device) return { out: err('CODE_USED', '该卡密已被其他设备激活'), dirty: false };
  const n = now();
  let exp;
  if (card.status === 'legacy' && card.exp_ms) exp = card.exp_ms;
  else { exp = (card.activate_ms || n) + card.days * DAY; if (card.exp_ms > 0) exp = Math.min(exp, card.exp_ms); }
  if (exp <= n) return { out: err('EXPIRED', '卡密已过期'), dirty: false };
  Object.assign(card, { status: 'active', device, exp_ms: exp, last_ms: n, activate_ms: card.activate_ms || n });
  st.devices[device] = { first_ms: (st.devices[device] || {}).first_ms || n, last_ms: n, ver, ip, ua, code, status: 'ok' };
  const token = crypto.randomBytes(24).toString('hex');
  st.tokens[sha256hex(token)] = { device, code, exp_ms: exp, created_ms: n, last_ms: n, ip };
  const srv = now();
  const canon = `A1|${code}|${device}|${exp}|${token}|${srv}`;
  return { out: { ok: true, code: fmt(code), exp, token, device, srv,
                  plan: Math.max(1, Math.floor((exp - n) / DAY)), sig: signEd(canon) }, dirty: true };
}
function doHeartbeat(st, body, ip) {
  const token = String(body.token || ''), device = String(body.device || '').toUpperCase();
  const ver = parseInt(body.ver || 0, 10), ts = parseInt(body.ts || 0, 10);
  const nonce = String(body.nonce || ''), sig = String(body.sig || '').toLowerCase();
  if (!eq(hmacHex(`heartbeat\n${token}\n${device}\n${ver}\n${ts}\n${nonce}`), sig)) return { out: err('BAD_SIG', '签名校验失败'), dirty: false };
  if (Math.abs(now() - ts) > CFG.skew_ms) return { out: err('BAD_TS', '时间戳超差'), dirty: false };
  const t = st.tokens[sha256hex(token)];
  if (!t || t.device !== device) return { out: err('BAD_TOKEN', '会话无效，请重新激活'), dirty: false };
  if (t.exp_ms <= now()) return { out: err('EXPIRED', '授权已到期'), dirty: false };
  if (bannedReason(st, device, t.code, ip)) {
    if (!st.devices[device]) st.devices[device] = { first_ms: now() };
    st.devices[device].status = 'banned';
    return { out: err('BANNED', '设备已被封禁'), dirty: true };
  }
  const n = now(); t.last_ms = n; t.ip = ip;
  const d = st.devices[device] || (st.devices[device] = { first_ms: n });
  Object.assign(d, { last_ms: n, ver, ip });
  const srv = now();
  const canon = `H1|${t.code}|${device}|${t.exp_ms}|${srv}|ok`;
  return { out: { ok: true, code: fmt(t.code), exp: t.exp_ms, srv,
                  update: st.meta.update || {}, sig: signEd(canon) }, dirty: false };
}
function doAdmin(st, body) {
  const op = String(body.op || ''), n = now();
  if (op === 'gen') {
    const count = Math.max(1, Math.min(parseInt(body.count || 1, 10), 500));
    const days = Math.max(1, parseInt(body.days || 30, 10));
    const dev = String(body.dev || '').toUpperCase();
    if (dev && dev.length !== 16) return { out: err('BAD_DEVICE', '设备号应为 16 位'), dirty: false };
    const dh = dev ? devHash(dev) : 0;
    let serial = Math.max(st.serial || 0, ...Object.values(st.cards).map(c => c.serial || 0)) + 1;
    const out = [];
    for (let i = 0; i < count; i++) {
      if (serial > MAX_SERIAL) return { out: err('SERIAL_FULL', '流水号已用尽'), dirty: true };
      const code = makeCode(days, serial, dh);
      st.cards[code] = { serial, days, dev_hash: dh, exp_ms: 0, status: 'stock', device: null,
                         activate_ms: 0, last_ms: 0, note: body.note || '', created_ms: n };
      out.push(fmt(code)); serial++;
    }
    st.serial = serial - 1;
    return { out: { ok: true, codes: out, days, device: dev || null }, dirty: true };
  }
  if (op === 'ban' || op === 'unban') {
    let scope = String(body.scope || 'device');
    if (!['device', 'code', 'ip'].includes(scope)) return { out: err('BAD_SCOPE', 'scope 只能是 device/code/ip'), dirty: false };
    let value = String(body.value || '').trim();
    if (scope === 'code') value = normalize(value);
    if (scope === 'device') value = value.toUpperCase();
    if (!value) return { out: err('BAD_VALUE', 'value 为空'), dirty: false };
    st.bans = st.bans.filter(b => !(b.scope === scope && b.value === value));
    if (op === 'ban') {
      st.bans.push({ scope, value, reason: body.reason || '', created_ms: n });
      if (scope === 'device' && st.devices[value]) st.devices[value].status = 'banned';
      if (scope === 'code' && st.cards[value]) st.cards[value].status = 'banned';
    } else {
      if (scope === 'device' && st.devices[value]) st.devices[value].status = 'ok';
      if (scope === 'code' && st.cards[value]) st.cards[value].status = 'active';
    }
    return { out: { ok: true, scope, value, op }, dirty: true };
  }
  if (op === 'bind' || op === 'unbind') {
    const code = normalize(body.code);
    if (op === 'bind') {
      const dev = String(body.device || '').toUpperCase();
      if (dev.length !== 16) return { out: err('BAD_DEVICE', '设备号应为 16 位'), dirty: false };
      if (st.cards[code]) st.cards[code].device = dev;
      return { out: { ok: true, code: fmt(code), device: dev }, dirty: true };
    }
    if (st.cards[code]) { st.cards[code].device = null; st.cards[code].activate_ms = 0; }
    return { out: { ok: true, code: fmt(code) }, dirty: true };
  }
  if (op === 'lookup') {
    const q = String(body.q || ''), cq = normalize(q);
    return { out: { ok: true, card: st.cards[cq] || null, device: st.devices[q.toUpperCase()] || null,
                    bans: st.bans.filter(b => b.value === cq || b.value === q.toUpperCase()) }, dirty: false };
  }
  if (op === 'stats') {
    const cards = Object.values(st.cards);
    return { out: { ok: true, cards: cards.length, active: cards.filter(c => c.status === 'active').length,
                    stock: cards.filter(c => c.status === 'stock').length, devices: Object.keys(st.devices).length,
                    banned: st.bans.filter(b => b.scope === 'device').length }, dirty: false };
  }
  if (op === 'setupdate') {
    const obj = { versionCode: parseInt(body.versionCode || 0, 10), versionName: String(body.versionName || ''),
                  minVersionCode: parseInt(body.minVersionCode || 0, 10), force: !!body.force,
                  url: String(body.url || ''), urls: body.urls || [], size: parseInt(body.size || 0, 10),
                  sha256: String(body.sha256 || '').toLowerCase(), note: String(body.note || ''), pubMs: n };
    st.meta.update = obj;
    return { out: { ok: true, update: obj }, dirty: true };
  }
  return { out: err('BAD_OP', '未知操作'), dirty: false };
}
function doUpdate(st) {
  const u = st.meta.update || {}, srv = now();
  const canon = `U1|${u.versionCode || 0}|${u.sha256 || ''}|${srv}`;
  return { ok: true, update: u, srv, sig: signEd(canon) };
}

// ---------- HTTP ----------
function send(res, code, obj) {
  const body = Buffer.from(JSON.stringify(obj));
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'content-length': body.length });
  res.end(body);
}
function readBody(req) {
  return new Promise(resolve => {
    let raw = ''; req.on('data', c => raw += c);
    req.on('end', () => { try { resolve(raw ? JSON.parse(raw) : {}); } catch (_) { resolve({}); } });
    req.on('error', () => resolve({}));
  });
}
const server = http.createServer(async (req, res) => {
  try {
    if (req.method === 'OPTIONS') { res.writeHead(204); res.end(); return; }
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const path = url.pathname.replace(/\/+$/, '') || '/';
    const ip = (req.headers['x-forwarded-for'] || '').split(',')[0].trim() || req.headers['x-real-ip'] || '0.0.0.0';
    const ua = req.headers['user-agent'] || '';

    if (path === '/v1/ping' || path === '/') return send(res, 200, { ok: true, srv: now(), v: 'cb-node-1.0.0' });

    if (path === '/v1/update') {
      const { st } = await loadState();
      return send(res, 200, doUpdate(st));
    }
    if (path === '/v1/banlist') {
      const { st } = await loadState();
      return send(res, 200, { ok: true, list: st.bans.map(b => ({ scope: b.scope, value: b.value })) });
    }

    const body = await readBody(req);
    if (path === '/v1/activate') return send(res, 200, await mutate(st => doActivate(st, body, ip, ua)));
    if (path === '/v1/heartbeat') return send(res, 200, await mutate(st => doHeartbeat(st, body, ip)));
    if (path === '/v1/admin') {
      const token = String(req.headers.authorization || '').replace(/^Bearer\s+/i, '').trim();
      if (!CFG.admin_token || !eq(token, CFG.admin_token)) return send(res, 401, err('NO_AUTH', '管理口令错误'));
      return send(res, 200, await mutate(st => doAdmin(st, body)));
    }
    return send(res, 404, err('NOT_FOUND', '路径不存在'));
  } catch (e) {
    return send(res, 500, err('SERVER', String(e && e.message || e)));
  }
});
server.listen(9000, '0.0.0.0');
