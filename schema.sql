-- zd-license / D1 结构
-- 执行： wrangler d1 execute zd --remote --file=./schema.sql

PRAGMA foreign_keys = ON;

-- 卡密池：offline 码与在线码共用一张表，code 为主键
CREATE TABLE IF NOT EXISTS cards (
  code        TEXT PRIMARY KEY,          -- ZD-XXXXXXXXXX-XXXXXXX（19 位原样）
  serial      INTEGER NOT NULL,          -- 0..16383
  days        INTEGER NOT NULL,          -- 有效天数（相对激活时间）
  dev_hash    INTEGER NOT NULL DEFAULT 0,-- 0 = 通用码；否则 20bit 设备指纹
  exp_ms      INTEGER NOT NULL DEFAULT 0,-- >0 时为绝对到期上限，0 = 仅按 days 计算
  status      TEXT    NOT NULL DEFAULT 'stock', -- stock|active|banned|revoked|legacy
  device      TEXT,                      -- 绑定设备号（16 位）
  activate_ms INTEGER NOT NULL DEFAULT 0,
  last_ms     INTEGER NOT NULL DEFAULT 0,
  note        TEXT,
  created_ms  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cards_device ON cards(device);
CREATE INDEX IF NOT EXISTS idx_cards_status ON cards(status);

-- 设备表：每台机器一行，封禁走 status
CREATE TABLE IF NOT EXISTS devices (
  device    TEXT PRIMARY KEY,
  first_ms  INTEGER NOT NULL,
  last_ms   INTEGER NOT NULL,
  ver       INTEGER NOT NULL DEFAULT 0,
  ip        TEXT,
  ua        TEXT,
  code      TEXT,
  status    TEXT NOT NULL DEFAULT 'ok'   -- ok|banned
);

-- 封禁表：scope = device|code|ip
CREATE TABLE IF NOT EXISTS bans (
  scope      TEXT NOT NULL,
  value      TEXT NOT NULL,
  reason     TEXT,
  created_ms INTEGER NOT NULL,
  PRIMARY KEY (scope, value)
);

-- 会话令牌：客户端只拿到明文 token，库里只存 sha256
CREATE TABLE IF NOT EXISTS tokens (
  thash      TEXT PRIMARY KEY,
  device     TEXT NOT NULL,
  code       TEXT NOT NULL,
  exp_ms     INTEGER NOT NULL,
  created_ms INTEGER NOT NULL,
  last_ms    INTEGER NOT NULL,
  ip         TEXT
);
CREATE INDEX IF NOT EXISTS idx_tokens_device ON tokens(device);

-- 审计流水：激活 / 心跳 / 封禁 / 出卡
CREATE TABLE IF NOT EXISTS events (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  ts     INTEGER NOT NULL,
  kind   TEXT NOT NULL,
  device TEXT, code TEXT, ip TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_ip ON events(ip, ts);

-- 防重放
CREATE TABLE IF NOT EXISTS nonces (
  k  TEXT PRIMARY KEY,
  ts INTEGER NOT NULL
);

-- 键值：update.json 等内容
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);

INSERT OR IGNORE INTO meta(k, v) VALUES
  ('update', '{"versionCode":20103,"versionName":"2.01.03","minVersionCode":20103,"force":false,"url":"","note":"初始版本"}');
