package ai.leadzio.paysync;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

public class PaySyncUploader {
    public static final String PREFS = "LeadzioPaySync";

    public static boolean isPaymentMessage(Context ctx, String sender, String body) {
        String combined = ((sender == null ? "" : sender) + " " + (body == null ? "" : body)).toLowerCase(Locale.US);
        boolean looksLikeMoney = combined.contains("trxid") || combined.contains("txnid")
                || combined.contains("received tk") || combined.contains("money received")
                || combined.contains("have received") || combined.contains("cash in")
                || combined.contains("payment received") || combined.contains("credited")
                || combined.contains("usdt") || combined.contains("binance");
        if (!looksLikeMoney) return false;

        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (combined.contains("bkash") && !prefs.getBoolean("allow_bkash", true)) return false;
        if (combined.contains("nagad") && !prefs.getBoolean("allow_nagad", true)) return false;
        if ((combined.contains("rocket") || combined.contains("dbbl")) && !prefs.getBoolean("allow_rocket", true)) return false;
        if (combined.contains("upay") && !prefs.getBoolean("allow_upay", true)) return false;
        return true;
    }

    public static void uploadAsync(Context ctx, String source, String sender, String body) {
        new Thread(() -> uploadSync(ctx, source, sender, body)).start();
    }

    public static boolean uploadSync(Context ctx, String source, String sender, String body) {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String webhookUrl = prefs.getString("webhook_url", "https://leadzio.vercel.app/api/sms-sync/receive").trim();
        String syncKey = prefs.getString("sync_key", "").trim();
        if (webhookUrl.isEmpty() || syncKey.isEmpty()) {
            appendLog(ctx, "[" + source + "] Skipped: Webhook URL or PaySync Key missing.");
            return false;
        }

        for (int attempt = 1; attempt <= 3; attempt++) {
            try {
                URL url = new URL(webhookUrl);
                HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(12000);
                conn.setReadTimeout(12000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json");
                conn.setRequestProperty("X-PaySync-Key", syncKey);

                JSONObject payload = new JSONObject();
                payload.put("sender", sender == null ? "" : sender);
                payload.put("message", body == null ? "" : body);
                payload.put("source", source);
                payload.put("device", Build.MANUFACTURER + " " + Build.MODEL);

                OutputStreamWriter out = new OutputStreamWriter(conn.getOutputStream(), "UTF-8");
                out.write(payload.toString());
                out.flush();
                out.close();

                int code = conn.getResponseCode();
                String respText = "";
                try {
                    BufferedReader br = new BufferedReader(new InputStreamReader(
                            code >= 400 ? conn.getErrorStream() : conn.getInputStream()));
                    StringBuilder sb = new StringBuilder();
                    String line;
                    while ((line = br.readLine()) != null) sb.append(line);
                    respText = sb.toString();
                } catch (Exception ignored) {}
                conn.disconnect();

                if (code == 200) {
                    int cnt = prefs.getInt("synced_count", 0) + 1;
                    prefs.edit().putInt("synced_count", cnt).apply();
                    String shortBody = body != null && body.length() > 48 ? body.substring(0, 48) + "..." : body;
                    appendLog(ctx, "✅ [" + source + "] HTTP 200 • " + shortBody);
                    return true;
                } else if (code == 401) {
                    appendLog(ctx, "❌ [" + source + "] HTTP 401 Invalid PaySync Key!");
                    return false;
                } else {
                    appendLog(ctx, "⚠️ [" + source + "] HTTP " + code + " " + respText);
                }
            } catch (Exception e) {
                if (attempt == 3) {
                    enqueueFailed(ctx, source, sender, body);
                    appendLog(ctx, "❌ [" + source + "] Queued offline (" + e.getMessage() + ")");
                }
            }
            try { Thread.sleep(1500L * attempt); } catch (InterruptedException ignored) {}
        }
        return false;
    }

    public static synchronized void enqueueFailed(Context ctx, String source, String sender, String body) {
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            JSONArray arr = new JSONArray(prefs.getString("failed_queue", "[]"));
            JSONObject item = new JSONObject();
            item.put("source", source);
            item.put("sender", sender);
            item.put("body", body);
            arr.put(item);
            prefs.edit().putString("failed_queue", arr.toString()).apply();
        } catch (Exception ignored) {}
    }

    public static synchronized int retryQueue(Context ctx) {
        SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        int sent = 0;
        try {
            JSONArray arr = new JSONArray(prefs.getString("failed_queue", "[]"));
            JSONArray remaining = new JSONArray();
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.getJSONObject(i);
                if (uploadSync(ctx, o.optString("source", "Retry"), o.optString("sender", ""), o.optString("body", ""))) {
                    sent++;
                } else {
                    remaining.put(o);
                }
            }
            prefs.edit().putString("failed_queue", remaining.toString()).apply();
        } catch (Exception ignored) {}
        return sent;
    }

    public static int getQueueSize(Context ctx) {
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            return new JSONArray(prefs.getString("failed_queue", "[]")).length();
        } catch (Exception e) {
            return 0;
        }
    }

    public static synchronized void appendLog(Context ctx, String line) {
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            String ts = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date());
            JSONArray logs = new JSONArray(prefs.getString("sync_logs", "[]"));
            JSONArray next = new JSONArray();
            next.put("[" + ts + "] " + line);
            for (int i = 0; i < Math.min(logs.length(), 19); i++) {
                next.put(logs.getString(i));
            }
            prefs.edit().putString("sync_logs", next.toString()).apply();
        } catch (Exception ignored) {}
    }

    public static String getFormattedLogs(Context ctx) {
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            JSONArray logs = new JSONArray(prefs.getString("sync_logs", "[]"));
            if (logs.length() == 0) return "No sync activity yet.";
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < logs.length(); i++) {
                sb.append(logs.getString(i)).append("\n");
            }
            return sb.toString().trim();
        } catch (Exception e) {
            return "No sync activity yet.";
        }
    }
}
