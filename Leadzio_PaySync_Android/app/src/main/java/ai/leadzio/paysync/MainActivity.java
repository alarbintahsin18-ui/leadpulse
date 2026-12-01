package ai.leadzio.paysync;

import android.Manifest;
import android.app.Activity;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.Gravity;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.OutputStreamWriter;
import java.net.HttpURLConnection;
import java.net.URL;

public class MainActivity extends Activity {
    private TextView statusText;
    private TextView statsText;
    private TextView logText;
    private SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        prefs = getSharedPreferences(PaySyncUploader.PREFS, Context.MODE_PRIVATE);
        String savedUrl = prefs.getString("webhook_url", "https://leadzio.vercel.app/api/sms-sync/receive");
        String savedKey = prefs.getString("sync_key", "LEADZIO-PAYSYNC-2026-8842");

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.parseColor("#04080F"));

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(54, 90, 54, 80);
        scroll.addView(root);

        TextView badge = new TextView(this);
        badge.setText("● 0% FEE • MULTI-CHANNEL AUTO-VERIFY");
        badge.setTextColor(Color.parseColor("#34D399"));
        badge.setTextSize(11f);
        badge.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        root.addView(badge);

        TextView title = new TextView(this);
        title.setText("Leadzio PaySync Pro");
        title.setTextColor(Color.WHITE);
        title.setTextSize(26f);
        title.setTypeface(null, Typeface.BOLD);
        title.setPadding(0, 10, 0, 6);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Instant auto-verification via Live SMS, Push Notifications, 24h Inbox Scan & Offline Retry Queue.");
        sub.setTextColor(Color.parseColor("#94A3B8"));
        sub.setTextSize(13f);
        sub.setPadding(0, 0, 0, 26);
        root.addView(sub);

        statsText = new TextView(this);
        GradientDrawable statBg = new GradientDrawable();
        statBg.setColor(Color.parseColor("#0B1322"));
        statBg.setStroke(2, Color.parseColor("#1E293B"));
        statBg.setCornerRadius(24f);
        statsText.setBackground(statBg);
        statsText.setPadding(32, 26, 32, 26);
        statsText.setTextColor(Color.parseColor("#E2E8F0"));
        statsText.setTextSize(12.5f);
        statsText.setTypeface(Typeface.MONOSPACE);
        root.addView(statsText);

        root.addView(createLabel("Website Webhook URL", 30));
        EditText urlInput = createStyledInput(savedUrl, "https://leadzio.vercel.app/api/sms-sync/receive");
        root.addView(urlInput);

        root.addView(createLabel("Secret PaySync Key (from Admin Panel)", 20));
        EditText keyInput = createStyledInput(savedKey, "LEADZIO-PAYSYNC-2026-8842");
        root.addView(keyInput);

        root.addView(createLabel("Auto-Sync Wallets", 22));
        LinearLayout walletRow = new LinearLayout(this);
        walletRow.setOrientation(LinearLayout.HORIZONTAL);
        CheckBox cbBkash = createWalletCheck("bKash", prefs.getBoolean("allow_bkash", true));
        CheckBox cbNagad = createWalletCheck("Nagad", prefs.getBoolean("allow_nagad", true));
        CheckBox cbRocket = createWalletCheck("Rocket", prefs.getBoolean("allow_rocket", true));
        CheckBox cbUpay = createWalletCheck("Upay", prefs.getBoolean("allow_upay", true));
        walletRow.addView(cbBkash);
        walletRow.addView(cbNagad);
        walletRow.addView(cbRocket);
        walletRow.addView(cbUpay);
        root.addView(walletRow);

        Button saveBtn = createStyledButton("Save & Activate Auto-Sync", "#10B981", "#020617");
        saveBtn.setOnClickListener(v -> {
            prefs.edit()
                    .putString("webhook_url", urlInput.getText().toString().trim())
                    .putString("sync_key", keyInput.getText().toString().trim())
                    .putBoolean("allow_bkash", cbBkash.isChecked())
                    .putBoolean("allow_nagad", cbNagad.isChecked())
                    .putBoolean("allow_rocket", cbRocket.isChecked())
                    .putBoolean("allow_upay", cbUpay.isChecked())
                    .apply();
            requestSmsPermissions();
            statusText.setText("✅ Auto-Sync Active! Listening for bKash, Nagad, Rocket & Upay.");
            statusText.setTextColor(Color.parseColor("#34D399"));
            refreshDashboard();
            Toast.makeText(this, "Leadzio PaySync Activated!", Toast.LENGTH_SHORT).show();
        });
        root.addView(saveBtn);

        Button inboxBtn = createStyledButton("Sync Past 24h Inbox SMS Now", "#0F172A", "#34D399");
        inboxBtn.setOnClickListener(v -> syncPast24hSms());
        root.addView(inboxBtn);

        Button notifBtn = createStyledButton("Enable Push Notification Auto-Sync", "#0F172A", "#FBBF24");
        notifBtn.setOnClickListener(v -> {
            try {
                startActivity(new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS));
                Toast.makeText(this, "Enable 'Leadzio PaySync Listener' for instant notification sync!", Toast.LENGTH_LONG).show();
            } catch (Exception e) {
                Toast.makeText(this, "Open Settings -> Notification Access -> Leadzio PaySync", Toast.LENGTH_LONG).show();
            }
        });
        root.addView(notifBtn);

        Button retryBtn = createStyledButton("Retry Queued Offline Payments", "#0F172A", "#A78BFA");
        retryBtn.setOnClickListener(v -> {
            statusText.setText("⏳ Retrying queued payments...");
            new Thread(() -> {
                int sent = PaySyncUploader.retryQueue(getApplicationContext());
                runOnUiThread(() -> {
                    statusText.setText("✅ Retried queue: " + sent + " synced.");
                    statusText.setTextColor(Color.parseColor("#34D399"));
                    refreshDashboard();
                });
            }).start();
        });
        root.addView(retryBtn);

        Button batteryBtn = createStyledButton("Keep Alive (Disable Battery Saver)", "#0F172A", "#CBD5E1");
        batteryBtn.setOnClickListener(v -> requestBatteryExemption());
        root.addView(batteryBtn);

        Button testBtn = createStyledButton("Test Connection to Website", "#1E293B", "#38BDF8");
        testBtn.setOnClickListener(v -> {
            String u = urlInput.getText().toString().trim();
            String k = keyInput.getText().toString().trim();
            statusText.setText("⏳ Testing connection...");
            statusText.setTextColor(Color.parseColor("#FBBF24"));
            new Thread(() -> {
                try {
                    URL url = new URL(u);
                    HttpURLConnection conn = (HttpURLConnection) url.openConnection();
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(10000);
                    conn.setDoOutput(true);
                    conn.setRequestProperty("Content-Type", "application/json");
                    conn.setRequestProperty("X-PaySync-Key", k);

                    JSONObject payload = new JSONObject();
                    payload.put("ping", true);
                    payload.put("sender", "LeadzioApp");
                    payload.put("message", "Connection Ping Test");
                    payload.put("device", Build.MANUFACTURER + " " + Build.MODEL);

                    OutputStreamWriter out = new OutputStreamWriter(conn.getOutputStream(), "UTF-8");
                    out.write(payload.toString());
                    out.flush();
                    out.close();

                    int code = conn.getResponseCode();
                    conn.disconnect();
                    runOnUiThread(() -> {
                        if (code == 200) {
                            PaySyncUploader.appendLog(getApplicationContext(), "✅ Connection Ping OK (HTTP 200)");
                            statusText.setText("✅ Connected! Website is receiving live from this phone.");
                            statusText.setTextColor(Color.parseColor("#34D399"));
                        } else {
                            PaySyncUploader.appendLog(getApplicationContext(), "⚠️ Connection Ping HTTP " + code);
                            statusText.setText("⚠️ Server returned HTTP " + code + ". Check URL & Secret Key.");
                            statusText.setTextColor(Color.parseColor("#F87171"));
                        }
                        refreshDashboard();
                    });
                } catch (Exception e) {
                    runOnUiThread(() -> {
                        statusText.setText("❌ Connection failed: " + e.getMessage());
                        statusText.setTextColor(Color.parseColor("#F87171"));
                    });
                }
            }).start();
        });
        root.addView(testBtn);

        statusText = new TextView(this);
        statusText.setText("Status: Ready. Allow SMS & Notification permissions for 100% auto-verify.");
        statusText.setTextColor(Color.parseColor("#94A3B8"));
        statusText.setTextSize(12.5f);
        statusText.setPadding(0, 28, 0, 12);
        statusText.setGravity(Gravity.CENTER);
        root.addView(statusText);

        root.addView(createLabel("Recent Sync Activity Log", 22));
        logText = new TextView(this);
        GradientDrawable logBg = new GradientDrawable();
        logBg.setColor(Color.parseColor("#080E1A"));
        logBg.setStroke(2, Color.parseColor("#1E293B"));
        logBg.setCornerRadius(20f);
        logText.setBackground(logBg);
        logText.setPadding(28, 24, 28, 24);
        logText.setTextColor(Color.parseColor("#94A3B8"));
        logText.setTextSize(11f);
        logText.setTypeface(Typeface.MONOSPACE);
        root.addView(logText);

        setContentView(scroll);
        requestSmsPermissions();
        refreshDashboard();
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshDashboard();
    }

    private void refreshDashboard() {
        if (prefs == null) return;
        int synced = prefs.getInt("synced_count", 0);
        int queued = PaySyncUploader.getQueueSize(this);
        boolean notifOn = isNotificationListenerEnabled();
        statsText.setText(
                "Synced Payments : " + synced + "\n" +
                "Offline Queue   : " + queued + "\n" +
                "Push Listener   : " + (notifOn ? "ON (Active)" : "OFF (Tap Enable below)")
        );
        logText.setText(PaySyncUploader.getFormattedLogs(this));
    }

    private boolean isNotificationListenerEnabled() {
        try {
            String flat = Settings.Secure.getString(getContentResolver(), "enabled_notification_listeners");
            if (flat == null) return false;
            ComponentName cn = new ComponentName(this, PayNotificationListener.class);
            return flat.contains(cn.flattenToString());
        } catch (Exception e) {
            return false;
        }
    }

    private void syncPast24hSms() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
                checkSelfPermission(Manifest.permission.READ_SMS) != PackageManager.PERMISSION_GRANTED) {
            requestSmsPermissions();
            Toast.makeText(this, "Please allow SMS permission first.", Toast.LENGTH_SHORT).show();
            return;
        }
        statusText.setText("⏳ Scanning last 24h inbox for bKash/Nagad/Rocket/Upay SMS...");
        statusText.setTextColor(Color.parseColor("#FBBF24"));
        new Thread(() -> {
            int found = 0;
            int synced = 0;
            long cutoff = System.currentTimeMillis() - (24L * 60L * 60L * 1000L);
            try {
                Cursor cursor = getContentResolver().query(
                        Uri.parse("content://sms/inbox"),
                        new String[]{"address", "body", "date"},
                        "date >= ?",
                        new String[]{String.valueOf(cutoff)},
                        "date DESC"
                );
                if (cursor != null) {
                    while (cursor.moveToNext()) {
                        String addr = cursor.getString(0);
                        String body = cursor.getString(1);
                        if (PaySyncUploader.isPaymentMessage(getApplicationContext(), addr, body)) {
                            found++;
                            if (PaySyncUploader.uploadSync(getApplicationContext(), "InboxScan", addr, body)) {
                                synced++;
                            }
                        }
                    }
                    cursor.close();
                }
            } catch (Exception e) {
                PaySyncUploader.appendLog(getApplicationContext(), "❌ InboxScan error: " + e.getMessage());
            }
            final int fFound = found;
            final int fSynced = synced;
            runOnUiThread(() -> {
                statusText.setText("✅ Inbox scan done: " + fSynced + "/" + fFound + " payment SMS synced.");
                statusText.setTextColor(Color.parseColor("#34D399"));
                refreshDashboard();
            });
        }).start();
    }

    private void requestBatteryExemption() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            try {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (pm != null && !pm.isIgnoringBatteryOptimizations(getPackageName())) {
                    Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
                    i.setData(Uri.parse("package:" + getPackageName()));
                    startActivity(i);
                } else {
                    Toast.makeText(this, "Battery optimization is already disabled!", Toast.LENGTH_SHORT).show();
                }
            } catch (Exception e) {
                Toast.makeText(this, "Disable battery saver for Leadzio PaySync in phone settings.", Toast.LENGTH_LONG).show();
            }
        }
    }

    private void requestSmsPermissions() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            if (checkSelfPermission(Manifest.permission.RECEIVE_SMS) != PackageManager.PERMISSION_GRANTED
                    || checkSelfPermission(Manifest.permission.READ_SMS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{
                        Manifest.permission.RECEIVE_SMS,
                        Manifest.permission.READ_SMS
                }, 101);
            }
        }
    }

    private TextView createLabel(String text, int topPad) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextColor(Color.parseColor("#CBD5E1"));
        tv.setTextSize(12.5f);
        tv.setTypeface(null, Typeface.BOLD);
        tv.setPadding(0, topPad, 0, 8);
        return tv;
    }

    private CheckBox createWalletCheck(String label, boolean checked) {
        CheckBox cb = new CheckBox(this);
        cb.setText(label);
        cb.setChecked(checked);
        cb.setTextColor(Color.parseColor("#E2E8F0"));
        cb.setTextSize(12f);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        cb.setLayoutParams(lp);
        return cb;
    }

    private EditText createStyledInput(String value, String hint) {
        EditText et = new EditText(this);
        et.setText(value);
        et.setHint(hint);
        et.setTextColor(Color.WHITE);
        et.setHintTextColor(Color.parseColor("#64748B"));
        et.setTextSize(13f);
        et.setPadding(34, 28, 34, 28);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.parseColor("#0F172A"));
        bg.setStroke(2, Color.parseColor("#1E293B"));
        bg.setCornerRadius(20f);
        et.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 6, 0, 6);
        et.setLayoutParams(lp);
        return et;
    }

    private Button createStyledButton(String text, String bgHex, String fgHex) {
        Button btn = new Button(this);
        btn.setText(text);
        btn.setAllCaps(false);
        btn.setTextColor(Color.parseColor(fgHex));
        btn.setTextSize(13.5f);
        btn.setTypeface(null, Typeface.BOLD);
        btn.setPadding(28, 28, 28, 28);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.parseColor(bgHex));
        bg.setStroke(2, Color.parseColor("#1E293B"));
        bg.setCornerRadius(22f);
        btn.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 18, 0, 0);
        btn.setLayoutParams(lp);
        return btn;
    }
}
