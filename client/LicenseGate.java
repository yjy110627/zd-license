package com.zd.license;

/*
 * zd-license 客户端（Android / Java）
 * 依赖：okhttp3, org.json（系统自带）
 * 说明：
 *   - 激活：POST /v1/activate，请求签名 = HMAC-SHA256(APP_SECRET, "activate\ncode\ndevice\nver\nts\nnonce")
 *   - 心跳：POST /v1/heartbeat，签名串首字段改 "heartbeat"
 *   - 响应签名：Ed25519，公钥内置；A1|code|device|exp|token|srv  或  H1|code|device|exp|srv|ok
 *   - 断网宽限：本地签名票据 + 48h 离线窗口；回拨时钟 >10min 强制联网
 *   - 封禁：服务端返回 e=BANNED → 清票据、置 banned 标记、锁功能
 */

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.provider.Settings;
import android.util.Base64;

import org.json.JSONObject;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.PublicKey;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.concurrent.TimeUnit;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;

public final class LicenseGate {

    // ====== 部署后改这三处 ======
    public static final String API = "https://breakable-blackbird-d2bx6586d54e-1550993840.ap-shanghai.app.tcloudbase.com";
    public static final String APP_SECRET = "4a2e1f0b16a6eb7be79a81b512005b82d2ad96c439201fc22893e006ba20de23";
    public static final String ED_PUB_RAW_B64 = "NdYKIM+l/BHtGYuYleklf5ZL8qIfajXHGfSrlRdRgKM=";

    // ====== 策略 ======
    public static final long OFFLINE_GRACE_MS = 48L * 3600_000L; // 断网宽限
    public static final long CLOCK_TOLERANCE_MS = 10L * 60_000L; // 时钟回拨容差
    public static final long HEARTBEAT_MS = 30L * 60_000L;       // 心跳周期
    public static final int VERSION_CODE = 20103;

    private static final String SP = "zd_license";
    private static final MediaType JSON = MediaType.parse("application/json; charset=utf-8");
    private static final OkHttpClient HTTP = new OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(8, TimeUnit.SECONDS)
            .build();

    private final Context app;
    private final SharedPreferences sp;
    private final String device;
    private static LicenseGate inst;

    public interface Cb { void onState(State s); }

    public static final class State {
        public final boolean licensed;
        public final boolean banned;
        public final long exp;
        public final String msg;
        public State(boolean l, boolean b, long e, String m) {
            licensed = l; banned = b; exp = e; msg = m;
        }
    }

    private LicenseGate(Context c) {
        app = c.getApplicationContext();
        sp = app.getSharedPreferences(SP, Context.MODE_PRIVATE);
        device = deviceId(app);
    }

    public static synchronized LicenseGate get(Context c) {
        if (inst == null) inst = new LicenseGate(c);
        return inst;
    }

    // ---------- 设备指纹：16 位大写 hex，与卡密工具 dev_hash 对齐 ----------
    public static String deviceId(Context c) {
        String androidId = "";
        try {
            androidId = Settings.Secure.getString(c.getContentResolver(), Settings.Secure.ANDROID_ID);
        } catch (Throwable ignored) {}
        String raw = (androidId == null ? "" : androidId) + "|" + Build.BRAND + "|" + Build.MODEL;
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] d = md.digest(raw.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 8; i++) sb.append(String.format("%02X", d[i]));
            return sb.toString(); // 16 位
        } catch (Exception e) {
            return "0000000000000000";
        }
    }

    public String device() { return device; }

    // ---------- 本地票据 ----------
    private String canonActivate(JSONObject js) {
        return "A1|" + strip(js.optString("code")) + "|" + device + "|" + js.optLong("exp")
                + "|" + js.optString("token") + "|" + js.optLong("srv");
    }

    private boolean saveFromActivate(JSONObject js) {
        String canon = canonActivate(js);
        if (!verifyEd(canon, js.optString("sig"))) return false;
        sp.edit()
          .putString("code", strip(js.optString("code")))
          .putString("token", js.optString("token"))
          .putLong("exp", js.optLong("exp"))
          .putLong("srv", js.optLong("srv"))
          .putLong("seen", System.currentTimeMillis())
          .putString("blob", canon + "|" + js.optString("sig"))
          .putBoolean("banned", false)
          .apply();
        return true;
    }

    /** 冷启动：先用本地票据放行（宽限期内），再后台拉心跳 */
    public State localState() {
        if (sp.getBoolean("banned", false))
            return new State(false, true, 0, sp.getString("banMsg", "设备已被封禁"));
        String blob = sp.getString("blob", "");
        if (blob.isEmpty()) return new State(false, false, 0, "未激活");
        String[] p = blob.split("\\|");
        if (p.length != 7) return new State(false, false, 0, "票据损坏");
        String canon = p[0] + "|" + p[1] + "|" + p[2] + "|" + p[3] + "|" + p[4] + "|" + p[5];
        if (!verifyEd(canon, p[6])) return new State(false, false, 0, "票据签名无效");
        if (!p[2].equals(device)) return new State(false, false, 0, "票据与设备不符");
        long exp = Long.parseLong(p[3]);
        long now = System.currentTimeMillis();
        long seen = sp.getLong("seen", 0);
        if (now < seen - CLOCK_TOLERANCE_MS) return new State(false, false, exp, "检测到时间回拨，请联网校验");
        if (exp <= now) return new State(false, false, exp, "授权已到期");
        if (now - seen > OFFLINE_GRACE_MS) return new State(false, false, exp, "离线过久，请联网");
        return new State(true, false, exp, "本地票据有效");
    }

    // ---------- 联网 ----------
    public State activate(String userCode) {
        try {
            String code = strip(userCode);
            long ts = System.currentTimeMillis();
            String nonce = nonce();
            JSONObject body = new JSONObject()
                    .put("code", code).put("device", device).put("ver", VERSION_CODE)
                    .put("ts", ts).put("nonce", nonce)
                    .put("sig", hmac("activate", code, device, String.valueOf(VERSION_CODE),
                            String.valueOf(ts), nonce));
            JSONObject js = post("/v1/activate", body);
            if (!js.optBoolean("ok")) return fail(js);
            if (!saveFromActivate(js)) return new State(false, false, 0, "服务端签名无效");
            State s = new State(true, false, js.optLong("exp"), "激活成功");
            return s;
        } catch (Exception e) {
            return new State(false, false, 0, "网络异常: " + e.getMessage());
        }
    }

    public State heartbeat() {
        String token = sp.getString("token", "");
        if (token.isEmpty()) return new State(false, false, 0, "未激活");
        try {
            long ts = System.currentTimeMillis();
            String nonce = nonce();
            JSONObject body = new JSONObject()
                    .put("token", token).put("device", device).put("ver", VERSION_CODE)
                    .put("ts", ts).put("nonce", nonce)
                    .put("sig", hmac("heartbeat", token, device, String.valueOf(VERSION_CODE),
                            String.valueOf(ts), nonce));
            JSONObject js = post("/v1/heartbeat", body);
            if (!js.optBoolean("ok")) return fail(js);

            long exp = js.optLong("exp");
            long srv = js.optLong("srv");
            String canon = "H1|" + sp.getString("code", "") + "|" + device + "|" + exp + "|" + srv + "|ok";
            if (!verifyEd(canon, js.optString("sig")))
                return new State(false, false, exp, "心跳签名无效");
            if (Math.abs(srv - ts) > CLOCK_TOLERANCE_MS)
                return new State(false, false, exp, "设备时间异常");

            sp.edit().putLong("exp", exp).putLong("seen", System.currentTimeMillis())
              .putString("blob", "A1|" + sp.getString("code", "") + "|" + device + "|" + exp + "|"
                      + token + "|" + srv + "|" + js.optString("sig"))
              .apply();

            JSONObject up = js.optJSONObject("update");
            if (up != null) sp.edit().putString("update", up.toString()).apply();

            return new State(true, false, exp, "在线校验通过");
        } catch (Exception e) {
            State local = localState();   // 网络挂了走宽限
            return local.licensed ? local : new State(false, false, 0, "网络异常且本地票据失效");
        }
    }

    private State fail(JSONObject js) {
        String e = js.optString("e");
        String msg = js.optString("msg", "校验失败");
        if ("BANNED".equals(e)) {
            sp.edit().putBoolean("banned", true).putString("banMsg", msg)
              .remove("token").remove("blob").apply();
            return new State(false, true, 0, msg);
        }
        if ("EXPIRED".equals(e)) {
            sp.edit().remove("token").remove("blob").apply();
        }
        if ("BAD_TOKEN".equals(e) || "DEV_MISMATCH".equals(e) || "CODE_USED".equals(e)) {
            sp.edit().remove("token").remove("blob").apply();
        }
        return new State(false, false, 0, msg);
    }

    // ---------- 工具 ----------
    private static String strip(String s) {
        return (s == null ? "" : s).toUpperCase().replace("-", "").replace(" ", "")
                .replace("I", "1").replace("L", "1").replace("O", "0");
    }

    private static String nonce() {
        byte[] b = new byte[12];
        new SecureRandom().nextBytes(b);
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format("%02x", x));
        return sb.toString();
    }

    private static String hmac(String kind, String... fields) throws Exception {
        StringBuilder m = new StringBuilder(kind);
        for (String f : fields) m.append('\n').append(f == null ? "" : f);
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(APP_SECRET.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        byte[] d = mac.doFinal(m.toString().getBytes(StandardCharsets.UTF_8));
        StringBuilder sb = new StringBuilder();
        for (byte x : d) sb.append(String.format("%02x", x));
        return sb.toString();
    }

    /** Ed25519 校验：Android 13+ 走 JCA；低版本需引入 BouncyCastle（见 README） */
    private static boolean verifyEd(String msg, String sigHex) {
        try {
            byte[] raw = Base64.decode(ED_PUB_RAW_B64, Base64.DEFAULT);
            // 30 2a 30 05 06 03 2b 65 70 03 21 00 || raw32
            byte[] prefix = {0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00};
            byte[] spki = new byte[prefix.length + raw.length];
            System.arraycopy(prefix, 0, spki, 0, prefix.length);
            System.arraycopy(raw, 0, spki, prefix.length, raw.length);
            PublicKey pk = KeyFactory.getInstance("Ed25519").generatePublic(new X509EncodedKeySpec(spki));
            Signature v = Signature.getInstance("Ed25519");
            v.initVerify(pk);
            v.update(msg.getBytes(StandardCharsets.UTF_8));
            return v.verify(hex(sigHex));
        } catch (Throwable t) {
            return Bc.verify(msg, sigHex, ED_PUB_RAW_B64);
        }
    }

    private static byte[] hex(String s) {
        int n = s.length() / 2;
        byte[] b = new byte[n];
        for (int i = 0; i < n; i++)
            b[i] = (byte) Integer.parseInt(s.substring(i * 2, i * 2 + 2), 16);
        return b;
    }

    private static JSONObject post(String path, JSONObject body) throws IOException {
        Request req = new Request.Builder()
                .url(API + path)
                .post(RequestBody.create(body.toString(), JSON))
                .header("user-agent", "zd-client/" + VERSION_CODE)
                .build();
        try (Response r = HTTP.newCall(req).execute()) {
            String s = r.body() == null ? "{}" : r.body().string();
            try { return new JSONObject(s); }
            catch (Exception e) { throw new IOException("服务端返回非 JSON: " + s); }
        }
    }

    /** BouncyCastle 兜底（可选依赖，gradle: implementation 'org.bouncycastle:bcprov-jdk15on:1.70'） */
    private static final class Bc {
        static boolean verify(String msg, String sigHex, String pubB64) {
            try {
                byte[] pk = Base64.decode(pubB64, Base64.DEFAULT);
                org.bouncycastle.crypto.params.Ed25519PublicKeyParameters k =
                        new org.bouncycastle.crypto.params.Ed25519PublicKeyParameters(pk, 0);
                org.bouncycastle.crypto.signers.Ed25519Signer s =
                        new org.bouncycastle.crypto.signers.Ed25519Signer();
                s.init(false, k);
                byte[] m = msg.getBytes(StandardCharsets.UTF_8);
                s.update(m, 0, m.length);
                return s.verifySignature(hex(sigHex));
            } catch (Throwable t) {
                return false;
            }
        }
    }
}
