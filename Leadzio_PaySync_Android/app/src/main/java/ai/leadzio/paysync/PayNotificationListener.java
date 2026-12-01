package ai.leadzio.paysync;

import android.app.Notification;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import java.util.Locale;

public class PayNotificationListener extends NotificationListenerService {
    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        if (sbn == null || sbn.getNotification() == null) return;
        String pkg = (sbn.getPackageName() == null ? "" : sbn.getPackageName()).toLowerCase(Locale.US);
        Bundle extras = sbn.getNotification().extras;
        if (extras == null) return;

        CharSequence titleCs = extras.getCharSequence(Notification.EXTRA_TITLE);
        CharSequence textCs = extras.getCharSequence(Notification.EXTRA_BIG_TEXT);
        if (textCs == null) textCs = extras.getCharSequence(Notification.EXTRA_TEXT);

        String title = titleCs == null ? "" : titleCs.toString();
        String body = textCs == null ? "" : textCs.toString();
        if (body.trim().isEmpty()) return;

        boolean fromWalletApp = pkg.contains("bkash") || pkg.contains("nagad")
                || pkg.contains("rocket") || pkg.contains("dbbl") || pkg.contains("upay")
                || pkg.contains("binance") || pkg.contains("messaging") || pkg.contains("mms");

        if (fromWalletApp && PaySyncUploader.isPaymentMessage(getApplicationContext(), title, body)) {
            PaySyncUploader.uploadAsync(getApplicationContext(), "PushNotify", title, body);
        }
    }
}
