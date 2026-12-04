// 与 卡密工具.py / APK 内 PayLicense 完全一致的位布局
// code = "ZD" + payload(10 位 base32) + tag(7 位 base32) = 19 字符
// payload(50bit) = days(16) << 34 | serial(14) << 20 | devhash(20)

export const ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
export const IDX: Record<string, number> = {};
for (let i = 0; i < ALPHA.length; i++) IDX[ALPHA[i]] = i;

export const MAX_DEV = 0xfffff;
export const MAX_SERIAL = 0x3fff;
export const MAX_DAYS = 0xffff;
export const EPOCH_MS = Date.UTC(2026, 0, 1);
export const DAY = 86400000;

const enc = new TextEncoder();

export function hex(buf: ArrayBuffer | Uint8Array): string {
  const b = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  let s = "";
  for (const x of b) s += x.toString(16).padStart(2, "0");
  return s;
}

export function b32(v: bigint, width: number): string {
  let out = "";
  for (let i = width - 1; i >= 0; i--) out += ALPHA[Number((v >> BigInt(5 * i)) & 31n)];
  return out;
}

export function unb32(s: string): bigint {
  let v = 0n;
  for (const c of s) v = (v << 5n) | BigInt(IDX[c] ?? 0);
  return v;
}

export async function hmacHex(key: string, msg: string): Promise<string> {
  const k = await crypto.subtle.importKey(
    "raw",
    enc.encode(key),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  return hex(await crypto.subtle.sign("HMAC", k, enc.encode(msg)));
}

export async function sha256hex(s: string): Promise<string> {
  return hex(await crypto.subtle.digest("SHA-256", enc.encode(s)));
}

// 20bit 设备指纹，和卡密工具 dev_hash() 一致
export async function devHash(device: string): Promise<number> {
  const d = await crypto.subtle.digest("SHA-256", enc.encode((device || "").trim().toUpperCase()));
  const h = new Uint8Array(d);
  return ((h[0] << 12) | (h[1] << 4) | (h[2] >> 4)) & MAX_DEV;
}

export async function tagOf(payload: string, key: string): Promise<string> {
  const k = await crypto.subtle.importKey(
    "raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"],
  );
  const b = new Uint8Array(await crypto.subtle.sign("HMAC", k, enc.encode("ZD" + payload)));
  const v = (BigInt(b[0]) << 32n) | (BigInt(b[1]) << 24n) | (BigInt(b[2]) << 16n) | (BigInt(b[3]) << 8n) | BigInt(b[4]);
  const t = (v >> 5n) & 0x7ffffffffn; // 35bit
  return b32(t, 7);
}

export function normalizeCode(s: string): string {
  const u = (s || "").toUpperCase().replace(/[IL]/g, "1").replace(/O/g, "0");
  return u.replace(/[^0-9A-Z]/g, "");
}

export function fmtCode(c: string): string {
  return c.length === 19 ? `${c.slice(0, 2)}-${c.slice(2, 12)}-${c.slice(12, 19)}` : c;
}

export interface ParsedCode {
  code: string;
  days: number;
  serial: number;
  dev: number;
  expMs: number;
}

export async function parseCode(raw: string, key: string): Promise<ParsedCode | null> {
  const s = normalizeCode(raw);
  if (s.length !== 19 || !s.startsWith("ZD")) return null;
  const payload = s.slice(2, 12);
  const tag = s.slice(12, 19);
  if ([...payload, ...tag].some((c) => IDX[c] === undefined)) return null;
  if ((await tagOf(payload, key)) !== tag) return null;
  const pv = unb32(payload);
  const days = Number((pv >> 34n) & 0xffffn);
  const serial = Number((pv >> 20n) & 0x3fffn);
  const dev = Number(pv & 0xfffffn);
  return { code: s, days, serial, dev, expMs: EPOCH_MS + days * DAY + DAY - 1 };
}

export async function makeCode(
  key: string,
  days: number,
  serial: number,
  dev: number,
): Promise<string> {
  if (days < 0 || days > MAX_DAYS) throw new Error("days 越界");
  if (serial < 0 || serial > MAX_SERIAL) throw new Error("serial 越界");
  if (dev < 0 || dev > MAX_DEV) throw new Error("dev 越界");
  const payload = b32((BigInt(days) << 34n) | (BigInt(serial) << 20n) | BigInt(dev), 10);
  return "ZD" + payload + (await tagOf(payload, key));
}
