package com.zd.license;

/*
 * 零成本离线授权（Android）——无需服务器、无需联机即可激活
 * 卡密里自带 HMAC 签名：到期日 + 流水号 + 设备指纹，本地验真
 * 封禁读 GitHub/Gitee 上的 ban.txt 快照（缓存 30 分钟，拉不到用 7 天旧缓存）
 *
 * 用法：
 *   OfflineGate g = OfflineGate.get(ctx);
 *   OfflineGate.Result r = g.check(userInput);
 *   if (r.ok) 进主界面；else 提示 r.msg 并退出
 */

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.provider.Settings;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

public final class OfflineGate {

    private static final String ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
    private static final String KEY = "zd-pay-2026-v1-secret-32bytes!";
    private static final long EPOCH_MS = 1767225600000L; // 2026-01-01T00:00:00Z
    private static final long DAY = 86400000L;
    private static final int MAX_DEV = 0xFFFFF;

    private static final String[] BAN_SOURCES = {
            "https://raw.githubusercontent.com/yjy110627/zd-license/main/ban.txt",
            "https://gitee.com/OWNER/REPO/raw/main/ban.txt",
    };

    private static final long BAN_TTL = 30 * 60 * 1000L;
    private static final long BAN_MAX_STALE = 7 * 24 * 3600 * 1000L;

    public static final class Result {
        public final boolean ok;
        public final boolean banned;
        public final long exp;
        public final String msg;
        public Result(boolean ok, boolean banned, long exp, String msg) {
            this.ok = ok; this.banned = banned; this.exp = exp; this.msg = msg;
        }
    }

    private final SharedPreferences sp;
    private final String device;

    private OfflineGate(Context c) {
        sp = c.getApplicationContext().getSharedPreferences("zd_offline", Context.MODE_PRIVATE);
        device = deviceId(c);
    }

    private static OfflineGate inst;
    public static synchronized OfflineGate get(Context c) {
        if (inst == null) inst = new OfflineGate(c);
        return inst;
    }

    public String device() { return device; }
    public int devHash() { return devHashOf(device); }

    /** 16 位大写，与卡密工具 / PC 端一致 */
    public static String deviceId(Context c) {
        String aid = "";
        try {
            aid = Settings.Secure.getString(c.getContentResolver(), Settings.Secure.ANDROID_ID);
        } catch (Throwable ignored) {}
        String raw = (aid == null ? "" : aid) + "|" + Build.BRAND + "|" + Build.MODEL;
        try {
            byte[] d = MessageDigest.getInstance("SHA-256").digest(raw.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 8; i++) sb.append(String.format("%02X", d[i]));
            return sb.toString();
        } catch (Exception e) {
            return "0000000000000000";
        }
    }

    private static int devHashOf(String dev) {
        try {
            byte[] d = MessageDigest.getInstance("SHA-256")
                    .digest(dev.trim().toUpperCase().getBytes(StandardCharsets.UTF_8));
            return ((d[0] << 12) | (d[1] << 4) | (d[2] >> 4)) & MAX_DEV;
        } catch (Exception e) {
            return -1;
        }
    }

    // ---------- 卡密校验 ----------
    public Result check(String input) {
        String s = norm(input);
        if (s.length() != 19 || !s.startsWith("ZD"))
            return new Result(false, false, 0, "卡密格式不正确");
        String payload = s.substring(2, 12), tag = s.substring(12, 19);
        for (char ch : (payload + tag).toCharArray())
            if (ALPHA.indexOf(ch) < 0) return new Result(false, false, 0, "卡密含非法字符");
        if (!tagOf(payload).equals(tag))
            return new Result(false, false, 0, "卡密校验失败（可能抄错或被改动）");

        long pv = 0;
        for (char ch : payload.toCharArray()) pv = (pv << 5) | ALPHA.indexOf(ch);
        int days = (int) ((pv >>> 34) & 0xFFFFL);
        int dev = (int) (pv & MAX_DEV);
        long exp = EPOCH_MS + days * DAY + DAY - 1;

        if (dev != 0 && dev != devHashOf(device))
            return new Result(false, false, exp, "该卡密绑定的是另一台设备\n本机设备号：" + device);
        if (exp <= System.currentTimeMillis())
            return new Result(false, false, exp, "卡密已到期");

        List<String> ban = loadBan();
        if (ban.contains("D:" + device) || ban.contains("C:" + s))
            return new Result(false, true, exp, "该卡密或设备已被封禁");

        sp.edit().putString("code", s).putLong("exp", exp)
          .putLong("seen", System.currentTimeMillis()).apply();

        long left = (exp - System.currentTimeMillis()) / DAY;
        return new Result(true, false, exp, "剩余 " + left + " 天");
    }

    /** 已激活的本地态（不读网络，用于启动页快速判断） */
    public Result local() {
        String code = sp.getString("code", "");
        long exp = sp.getLong("exp", 0);
        if (code.isEmpty()) return new Result(false, false, 0, "未激活");
        if (exp <= System.currentTimeMillis()) return new Result(false, false, exp, "已到期");
        List<String> ban = loadBan();
        if (ban.contains("D:" + device) || ban.contains("C:" + code))
            return new Result(false, true, exp, "已被封禁");
        return new Result(true, false, exp, "已授权");
    }

    // ---------- 封禁快照 ----------
    private List<String> loadBan() {
        long now = System.currentTimeMillis();
        long ts = sp.getLong("ban_ts", 0);
        String cached = sp.getString("ban_body", "");
        if (!cached.isEmpty() && now - ts < BAN_TTL) return parse(cached);

        for (String base : BAN_SOURCES) {
            String body = httpGet(base + "?t=" + (now / 60000));
            if (body != null) {
                sp.edit().putString("ban_body", body).putLong("ban_ts", now).apply();
                return parse(body);
            }
        }
        if (!cached.isEmpty() && now - ts < BAN_MAX_STALE) return parse(cached);
        return new ArrayList<>();
    }

    private static List<String> parse(String text) {
        List<String> out = new ArrayList<>();
        for (String raw : text.split("\n")) {
            String line = raw.trim();
            if (line.isEmpty() || line.startsWith("#")) continue;
            int i = line.indexOf('#');
            if (i >= 0) line = line.substring(0, i).trim();
            if (line.length() > 2 && line.charAt(1) == ':')
                out.add(line.charAt(0) + ":" + line.substring(2).trim().toUpperCase());
        }
        return out;
    }

    private static String httpGet(String url) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(6000);
            c.setReadTimeout(6000);
            c.setRequestProperty("user-agent", "zd-offline/1.0");
            if (c.getResponseCode() != 200) return null;
            InputStream in = c.getInputStream();
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
            in.close();
            return new String(bo.toByteArray(), StandardCharsets.UTF_8);
        } catch (Throwable t) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    // ---------- 工具 ----------
    private static String norm(String s) {
        return (s == null ? "" : s).toUpperCase()
                .replace("I", "1").replace("L", "1").replace("O", "0")
                .replace("-", "").replace(" ", "");
    }

    private static String tagOf(String payload) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(KEY.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            byte[] s = mac.doFinal(("ZD" + payload).getBytes(StandardCharsets.UTF_8));
            long v = ((long) (s[0] & 0xFF) << 32) | ((long) (s[1] & 0xFF) << 24)
                    | ((long) (s[2] & 0xFF) << 16) | ((long) (s[3] & 0xFF) << 8) | (s[4] & 0xFF);
            v = (v >>> 5) & 0x7FFFFFFFFL;
            StringBuilder sb = new StringBuilder();
            for (int i = 6; i >= 0; i--) sb.append(ALPHA.charAt((int) ((v >>> (5 * i)) & 31)));
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }
}
