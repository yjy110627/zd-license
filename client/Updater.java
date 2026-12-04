package com.zd.license;

/*
 * zd-update · 在线更新（GitHub Release 当 CDN）
 * 通道优先级：Worker /v1/update（Ed25519 签名）→ raw.githubusercontent/update.json → 本地缓存
 * 校验：下载后必须 sha256 与 update.json 一致，否则删包重试
 * 强更：force=true 或 versionCode < minVersionCode → 拦在启动页，不允许进主界面
 */

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.util.Base64;

import androidx.core.content.FileProvider;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;

import java.security.KeyFactory;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;

public final class Updater {

    public static final String WORKER = LicenseGate.API;                  // 复用同一域名
    // 国内优先：Gitee raw 通常比 GitHub raw 快；Worker 挂了还有两条兜底
    public static final String[] RAW_SOURCES = {
            "https://gitee.com/OWNER/REPO/raw/main/update.json",
            "https://raw.githubusercontent.com/yjy110627/zd-license/main/update.json",
    };
    public static final String RAW = RAW_SOURCES[0];
    public static final String ED_PUB_RAW_B64 = LicenseGate.ED_PUB_RAW_B64;

    private static final OkHttpClient HTTP = new OkHttpClient();
    private static final Handler UI = new Handler(Looper.getMainLooper());

    public interface Progress { void onProgress(int pct); void onDone(File apk); void onFail(String msg); }

    public static final class Info {
        public int versionCode;
        public String versionName = "";
        public int minVersionCode;
        public boolean force;
        public String url = "";
        public java.util.List<String> urls = new java.util.ArrayList<>();
        public long size;
        public String sha256 = "";
        public String note = "";
    }

    /** 拉元数据：Worker 优先，失败退 raw，再失败返回 null（不阻塞启动） */
    public static Info fetch(Context ctx) {
        Info a = tryWorker(ctx);
        if (a != null) return a;
        return tryRaw();
    }

    private static Info tryWorker(Context ctx) {
        try {
            Request req = new Request.Builder().url(WORKER + "/v1/update").build();
            try (Response r = HTTP.newCall(req).execute()) {
                String s = r.body() == null ? "" : r.body().string();
                JSONObject js = new JSONObject(s);
                if (!js.optBoolean("ok")) return null;
                JSONObject u = js.getJSONObject("update");
                if (u.optInt("versionCode", 0) == 0) return null;
                String canon = "U1|" + u.optInt("versionCode") + "|" + u.optString("sha256") + "|" + js.optLong("srv");
                if (!verify(canon, js.optString("sig"))) return null;   // 签名不对就当失败
                return parse(u);
            }
        } catch (Throwable t) {
            return null;
        }
    }

    private static Info tryRaw() {
        for (String url : RAW_SOURCES) {
            try {
                Request req = new Request.Builder().url(url + "?t=" + (System.currentTimeMillis() / 60000))
                        .header("cache-control", "no-cache").build();
                try (Response r = HTTP.newCall(req).execute()) {
                    String s = r.body() == null ? "" : r.body().string();
                    JSONObject u = new JSONObject(s);
                    if (u.optInt("versionCode", 0) > 0) return parse(u);
                }
            } catch (Throwable ignored) {
            }
        }
        return null;
    }

    private static Info parse(JSONObject u) {
        Info i = new Info();
        i.versionCode = u.optInt("versionCode");
        i.versionName = u.optString("versionName");
        i.minVersionCode = u.optInt("minVersionCode", 0);
        i.force = u.optBoolean("force", false);
        i.url = u.optString("url");
        i.size = u.optLong("size");
        i.sha256 = u.optString("sha256").toLowerCase();
        i.note = u.optString("note");
        // urls 数组：Gitee 主 + GitHub 备，按序回退；兼容只有 url 的旧格式
        if (!i.url.isEmpty()) i.urls.add(i.url);
        org.json.JSONArray arr = u.optJSONArray("urls");
        if (arr != null) {
            for (int k = 0; k < arr.length(); k++) {
                String s = arr.optString(k);
                if (s != null && !s.isEmpty() && !i.urls.contains(s)) i.urls.add(s);
            }
        }
        return i;
    }

    public static boolean hasUpdate(Info i, int currentVer) {
        return i != null && i.versionCode > currentVer;
    }

    public static boolean mustUpdate(Info i, int currentVer) {
        return i != null && (i.force || (i.minVersionCode > 0 && currentVer < i.minVersionCode)
                || i.versionCode > currentVer && i.force);
    }

    /** 弹窗 → 下载 → 校验 → 安装。force=true 时取消按钮直接退出 App */
    public static void prompt(final Activity act, final Info info, final int currentVer, final boolean force) {
        if (!hasUpdate(info, currentVer)) return;
        String msg = "新版本 " + info.versionName + "\n\n" + (info.note.isEmpty() ? "建议更新以获得最新功能" : info.note);
        AlertDialog.Builder b = new AlertDialog.Builder(act)
                .setTitle(force ? "必须更新" : "发现新版本")
                .setMessage(msg)
                .setCancelable(!force)
                .setPositiveButton("立即更新", (d, w) -> download(act, info, force));
        if (force) b.setNegativeButton("退出", (d, w) -> act.finishAffinity());
        else b.setNegativeButton("以后", null);
        b.show();
    }

    public interface Prog { void on(int pct, long got, long total); }

    public static void download(final Activity act, final Info info, final boolean force) {
        final AlertDialog dlg = new AlertDialog.Builder(act)
                .setTitle("正在下载更新").setMessage("0%").setCancelable(false).create();
        dlg.show();
        final java.util.List<String> urls = info.urls.isEmpty()
                ? java.util.Collections.singletonList(info.url) : info.urls;
        new Thread(() -> {
            File out = new File(act.getCacheDir(), "zd_update.apk");
            String lastErr = "没有可用下载源";
            for (String url : urls) {
                try {
                    if (out.exists() && !out.delete()) { /* ignore */ }
                    Prog cb = (p, g, t) -> UI.post(() ->
                            dlg.setMessage(p + "%  " + (g >> 20) + "MB / " + (t >> 20) + "MB"));
                    if (info.size > (8L << 20)) {
                        try {
                            rangedDownload(url, out, info.size, 6, cb);
                        } catch (Throwable te) {
                            singleDownload(url, out, info.size, cb);   // 服务端不支持 Range 时退回
                        }
                    } else {
                        singleDownload(url, out, info.size, cb);
                    }
                    String hex = sha256File(out);
                    if (!info.sha256.isEmpty() && !hex.equalsIgnoreCase(info.sha256)) {
                        out.delete();
                        throw new Exception("sha256 不匹配");
                    }
                    UI.post(() -> { dlg.dismiss(); install(act, out); });
                    return;
                } catch (Throwable t) {
                    lastErr = url + " → " + t.getMessage();
                }
            }
            final String msg = lastErr;
            UI.post(() -> {
                dlg.dismiss();
                new AlertDialog.Builder(act).setTitle("更新失败").setMessage(msg)
                        .setPositiveButton("重试", (d, w) -> download(act, info, force))
                        .setNegativeButton(force ? "退出" : "取消",
                                (d, w) -> { if (force) act.finishAffinity(); }).show();
            });
        }).start();
    }

    /** 多线程 Range 下载：单连接被限速时通常快 3~8 倍 */
    private static void rangedDownload(String url, File out, long total, int threads, Prog cb) throws Exception {
        long chunk = Math.max(1L << 20, total / threads);
        java.util.List<long[]> ranges = new java.util.ArrayList<>();
        for (long s = 0; s < total; s += chunk) ranges.add(new long[]{s, Math.min(s + chunk - 1, total - 1)});
        final byte[][] parts = new byte[ranges.size()][];
        java.util.concurrent.ExecutorService ex =
                java.util.concurrent.Executors.newFixedThreadPool(Math.min(threads, ranges.size()));
        final java.util.concurrent.atomic.AtomicLong done = new java.util.concurrent.atomic.AtomicLong();
        java.util.List<java.util.concurrent.Future<?>> fs = new java.util.ArrayList<>();
        for (int i = 0; i < ranges.size(); i++) {
            final int idx = i;
            final long a = ranges.get(i)[0], b = ranges.get(i)[1];
            fs.add(ex.submit(() -> {
                byte[] buf = fetchRange(url, a, b);
                parts[idx] = buf;
                long d = done.addAndGet(buf.length);
                if (cb != null) cb.on((int) (d * 100 / total), d, total);
            }));
        }
        ex.shutdown();
        for (java.util.concurrent.Future<?> f : fs) f.get();
        try (FileOutputStream fo = new FileOutputStream(out)) {
            for (byte[] p : parts) fo.write(p);
        }
    }

    private static byte[] fetchRange(String url, long start, long end) throws Exception {
        Exception last = null;
        for (int attempt = 0; attempt < 3; attempt++) {
            HttpURLConnection c = null;
            try {
                c = (HttpURLConnection) new URL(url).openConnection();
                c.setConnectTimeout(10000);
                c.setReadTimeout(30000);
                c.setRequestProperty("Range", "bytes=" + start + "-" + end);
                c.setRequestProperty("user-agent", "zd-client/20103");
                if (c.getResponseCode() != 206) throw new Exception("服务端不支持 Range: " + c.getResponseCode());
                int want = (int) (end - start + 1);
                byte[] buf = new byte[want];
                InputStream in = c.getInputStream();
                int off = 0, n;
                while (off < want && (n = in.read(buf, off, want - off)) > 0) off += n;
                in.close();
                if (off != want) throw new Exception("短读 " + off + "/" + want);
                return buf;
            } catch (Exception e) {
                last = e;
            } finally {
                if (c != null) c.disconnect();
            }
        }
        throw last == null ? new Exception("分片失败") : last;
    }

    private static void singleDownload(String url, File out, long knownSize, Prog cb) throws Exception {
        Request req = new Request.Builder().url(url).build();
        try (Response r = HTTP.newCall(req).execute()) {
            if (!r.isSuccessful() || r.body() == null) throw new Exception("HTTP " + r.code());
            long total = r.body().contentLength() > 0 ? r.body().contentLength() : knownSize;
            InputStream in = r.body().byteStream();
            FileOutputStream fo = new FileOutputStream(out);
            byte[] buf = new byte[65536];
            long got = 0;
            int n, lastPct = -1;
            while ((n = in.read(buf)) > 0) {
                fo.write(buf, 0, n);
                got += n;
                if (total > 0) {
                    int pct = (int) (got * 100 / total);
                    if (pct != lastPct) { lastPct = pct; if (cb != null) cb.on(pct, got, total); }
                }
            }
            fo.close();
            in.close();
        }
    }

    private static String sha256File(File f) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            java.io.FileInputStream in = new java.io.FileInputStream(f);
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
            in.close();
            return hex(md.digest());
        } catch (Throwable t) {
            return "";
        }
    }

    private static void install(Activity act, File apk) {
        Uri uri = FileProvider.getUriForFile(act, act.getPackageName() + ".fileprovider", apk);
        Intent i = new Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        act.startActivity(i);
    }

    private static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format("%02x", x));
        return sb.toString();
    }

    private static boolean verify(String msg, String sigHex) {
        try {
            byte[] raw = Base64.decode(ED_PUB_RAW_B64, Base64.DEFAULT);
            byte[] prefix = {0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00};
            byte[] spki = new byte[prefix.length + raw.length];
            System.arraycopy(prefix, 0, spki, 0, prefix.length);
            System.arraycopy(raw, 0, spki, prefix.length, raw.length);
            PublicKey pk = KeyFactory.getInstance("Ed25519").generatePublic(new X509EncodedKeySpec(spki));
            Signature v = Signature.getInstance("Ed25519");
            v.initVerify(pk);
            v.update(msg.getBytes("UTF-8"));
            byte[] sig = new byte[sigHex.length() / 2];
            for (int i = 0; i < sig.length; i++)
                sig[i] = (byte) Integer.parseInt(sigHex.substring(i * 2, i * 2 + 2), 16);
            return v.verify(sig);
        } catch (Throwable t) {
            return false;
        }
    }
}
