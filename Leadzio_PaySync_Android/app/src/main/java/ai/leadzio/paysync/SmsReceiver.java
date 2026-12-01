package ai.leadzio.paysync;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.provider.Telephony;
import android.telephony.SmsMessage;

public class SmsReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (!Telephony.Sms.Intents.SMS_RECEIVED_ACTION.equals(intent.getAction())) {
            return;
        }
        SmsMessage[] messages = Telephony.Sms.Intents.getMessagesFromIntent(intent);
        if (messages == null || messages.length == 0) {
            return;
        }

        String sender = messages[0].getDisplayOriginatingAddress();
        if (sender == null) sender = "";
        StringBuilder bodyBuilder = new StringBuilder();
        for (SmsMessage m : messages) {
            if (m.getDisplayMessageBody() != null) {
                bodyBuilder.append(m.getDisplayMessageBody());
            }
        }
        final String fullBody = bodyBuilder.toString();
        if (PaySyncUploader.isPaymentMessage(context, sender, fullBody)) {
            PaySyncUploader.uploadAsync(context, "LiveSMS", sender, fullBody);
        }
    }
}
