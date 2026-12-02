# -*- coding: utf-8 -*-
"""
Leadzio AI — Branded HTML Email Notifier (Signup, Service Activation & Admin Alerts).
Uses Gmail SMTP (smtp.gmail.com:465 SSL) with App Password from Env Vars or Admin Panel config.
"""

import os
import hmac
import hashlib
import urllib.parse
import smtplib
import threading
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import cloud_store

SUPPORT_EMAIL = "support.leadzio@gmail.com"
SITE_URL = "https://leadzio.vercel.app"
UNSUB_FILE = cloud_store.resolve_local_path(os.path.join("data", "unsubscribed_emails.json"))
_UNSUB_SECRET = os.environ.get("UNSUB_SECRET", "leadzio-unsub-2026-hmac")


def make_unsub_token(email):
    clean = (email or "").strip().lower()
    return hmac.new(_UNSUB_SECRET.encode("utf-8"), clean.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def verify_unsub_token(email, token):
    if not email or not token:
        return False
    expected = make_unsub_token(email)
    return hmac.compare_digest(expected, str(token).strip())


def get_unsubscribe_url(email):
    clean = (email or "").strip().lower()
    tok = make_unsub_token(clean)
    return f"{SITE_URL}/unsubscribe?email={urllib.parse.quote(clean)}&token={tok}"


def _load_unsubscribed():
    data = cloud_store.read_json("leadzio_unsubscribed", UNSUB_FILE, default=[], force_refresh=True)
    return data if isinstance(data, list) else []


def is_unsubscribed(email):
    clean = (email or "").strip().lower()
    if not clean or clean == SUPPORT_EMAIL:
        return False
    return clean in [str(e).strip().lower() for e in _load_unsubscribed()]


def unsubscribe_email(email):
    clean = (email or "").strip().lower()
    if not clean or "@" not in clean:
        return False
    lst = _load_unsubscribed()
    if clean not in [str(e).strip().lower() for e in lst]:
        lst.append(clean)
        cloud_store.write_json("leadzio_unsubscribed", UNSUB_FILE, lst)
    return True


def resubscribe_email(email):
    clean = (email or "").strip().lower()
    lst = [str(e).strip().lower() for e in _load_unsubscribed() if str(e).strip().lower() != clean]
    cloud_store.write_json("leadzio_unsubscribed", UNSUB_FILE, lst)
    return True


def _get_smtp_credentials():
    import payment_manager
    st = payment_manager._load_site_settings()
    sender = (
        os.environ.get("SMTP_EMAIL")
        or st.get("smtp_email")
        or SUPPORT_EMAIL
    ).strip()
    app_pass = (
        os.environ.get("SMTP_APP_PASSWORD")
        or st.get("smtp_app_password")
        or ""
    ).strip().replace(" ", "")
    return sender, app_pass


def _render_html_shell(badge_text, headline, body_html, cta_text="Open Leadzio Dashboard", cta_url=SITE_URL, recipient_email=""):
    unsub_link = get_unsubscribe_url(recipient_email) if recipient_email else f"{SITE_URL}/unsubscribe"
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background-color:#050810;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#E2E8F0;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#050810;padding:32px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background-color:#0B111E;border:1px solid #1E293B;border-radius:20px;overflow:hidden;">
          <tr>
            <td style="height:4px;background:linear-gradient(90deg,#10B981,#06B6D4);"></td>
          </tr>
          <tr>
            <td style="padding:28px 28px 16px 28px;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
                <tr>
                  <td>
                    <span style="font-size:20px;font-weight:900;color:#FFFFFF;letter-spacing:1px;">LEAD<span style="color:#10B981;">ZIO</span></span>
                    <span style="display:inline-block;margin-left:6px;padding:2px 8px;border-radius:6px;background-color:#064E3B;color:#34D399;font-size:10px;font-weight:800;letter-spacing:1px;">AI</span>
                  </td>
                  <td align="right">
                    <span style="display:inline-block;padding:4px 10px;border-radius:999px;background-color:#0F172A;border:1px solid #1E293B;color:#34D399;font-size:11px;font-weight:700;">{badge_text}</span>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <tr>
            <td style="padding:8px 28px 24px 28px;">
              <h1 style="margin:0 0 14px 0;font-size:22px;line-height:1.3;font-weight:800;color:#FFFFFF;">{headline}</h1>
              <div style="font-size:14px;line-height:1.65;color:#CBD5E1;">
                {body_html}
              </div>
              <div style="margin-top:26px;text-align:center;">
                <a href="{cta_url}" style="display:inline-block;padding:13px 28px;border-radius:12px;background:linear-gradient(90deg,#10B981,#06B6D4);color:#04080F;font-size:14px;font-weight:900;text-decoration:none;">{cta_text} &rarr;</a>
              </div>
            </td>
          </tr>
          <tr>
            <td style="padding:18px 28px;background-color:#070B14;border-top:1px solid #1E293B;font-size:12px;color:#64748B;text-align:center;">
              Need help? Contact us anytime at <a href="mailto:{SUPPORT_EMAIL}" style="color:#34D399;text-decoration:none;font-weight:600;">{SUPPORT_EMAIL}</a><br/>
              <span style="font-size:11px;color:#475569;">Leadzio AI &bull; B2B Lead Intelligence &amp; Cold Outreach</span><br/>
              <a href="{unsub_link}" style="display:inline-block;margin-top:8px;font-size:11px;color:#94A3B8;text-decoration:underline;">Unsubscribe from email notifications</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def send_html_email(to_email, subject, html_body, async_send=True):
    sender, app_pass = _get_smtp_credentials()
    if not to_email or "@" not in str(to_email) or not app_pass:
        return False, "SMTP App Password not configured yet."
    if is_unsubscribed(to_email):
        return False, "Recipient has unsubscribed."

    unsub_url = get_unsubscribe_url(to_email)

    def _dispatch():
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = f"Leadzio AI <{sender}>"
            msg["To"] = str(to_email).strip()
            msg["Reply-To"] = SUPPORT_EMAIL
            msg["List-Unsubscribe"] = f"<{unsub_url}>, <mailto:{SUPPORT_EMAIL}?subject=unsubscribe>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
            msg.attach(MIMEText(html_body, "html", "utf-8"))

            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=12) as server:
                server.login(sender, app_pass)
                server.sendmail(sender, [str(to_email).strip()], msg.as_string())
            return True, "Email sent successfully."
        except Exception as e:
            print(f"[!] Email send error to {to_email}: {e}")
            return False, str(e)

    if async_send and not os.environ.get("VERCEL"):
        threading.Thread(target=_dispatch, daemon=True).start()
        return True, "Queued"
    return _dispatch()


def send_welcome_email(to_email, name="there", credits=250):
    safe_name = (name or "there").strip()
    body = f"""
      <p style="margin:0 0 12px 0;">Hi <strong style="color:#FFFFFF;">{safe_name}</strong>,</p>
      <p style="margin:0 0 16px 0;">Welcome to Leadzio! Your account is active and we've added <strong style="color:#34D399;">{credits} Free Bonus Credits</strong> to your balance.</p>
      <div style="background-color:#111827;border:1px solid #1F2937;border-radius:12px;padding:16px;margin:16px 0;">
        <div style="font-size:12px;color:#94A3B8;text-transform:uppercase;font-weight:700;margin-bottom:8px;">What you can do right now:</div>
        <div style="margin-bottom:6px;">&#10003; Extract verified B2B &amp; Google Maps leads in 30 seconds</div>
        <div style="margin-bottom:6px;">&#10003; Get direct phone numbers, WhatsApp links &amp; emails</div>
        <div>&#10003; Generate AI WhatsApp &amp; Cold Call pitch scripts in 1 click</div>
      </div>
    """
    html = _render_html_shell(
        badge_text=f"{credits} FREE CREDITS",
        headline="Your Leadzio Account Is Ready!",
        body_html=body,
        cta_text="Start Extracting Leads",
        recipient_email=to_email
    )
    send_html_email(to_email, f"Welcome to Leadzio — Your {credits} Free Credits Are Ready!", html, async_send=True)

    # Admin signup alert
    admin_html = _render_html_shell(
        badge_text="NEW SIGNUP",
        headline="New User Registered on Leadzio",
        body_html=f"<p><strong>Name:</strong> {safe_name}<br/><strong>Email:</strong> {to_email}<br/><strong>Trial Credits:</strong> {credits}</p>",
        cta_text="Open Admin Panel",
        cta_url=f"{SITE_URL}/admin"
    )
    send_html_email(SUPPORT_EMAIL, f"[Leadzio] New Signup: {to_email}", admin_html, async_send=True)


def send_service_activated_email(to_email, name="Customer", plan_name="Premium Plan", credits=500, amount_bdt=500, trx_id=""):
    safe_name = (name or "Customer").strip()
    body = f"""
      <p style="margin:0 0 12px 0;">Hi <strong style="color:#FFFFFF;">{safe_name}</strong>,</p>
      <p style="margin:0 0 16px 0;">Your payment has been verified and your <strong style="color:#34D399;">{plan_name}</strong> is now active!</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#111827;border:1px solid #1F2937;border-radius:12px;padding:14px;font-size:13px;">
        <tr><td style="padding:6px 0;color:#94A3B8;">Plan</td><td align="right" style="color:#FFFFFF;font-weight:700;">{plan_name}</td></tr>
        <tr><td style="padding:6px 0;color:#94A3B8;">Credits Added</td><td align="right" style="color:#34D399;font-weight:800;">+{credits} Credits</td></tr>
        <tr><td style="padding:6px 0;color:#94A3B8;">Amount Paid</td><td align="right" style="color:#FFFFFF;font-weight:700;">BDT {amount_bdt}</td></tr>
        {f'<tr><td style="padding:6px 0;color:#94A3B8;">Transaction ID</td><td align="right" style="color:#22D3EE;font-family:monospace;">{trx_id}</td></tr>' if trx_id else ''}
      </table>
      <p style="margin:16px 0 0 0;">All Pro tools (<strong>Sales Navigator, Zero-Bounce Email Verifier, and AI Cold Outreach</strong>) are now unlocked on your account.</p>
    """
    html = _render_html_shell(
        badge_text="PRO UNLOCKED",
        headline="Payment Verified & Plan Activated!",
        body_html=body,
        cta_text="Launch Leadzio Pro",
        recipient_email=to_email
    )
    send_html_email(to_email, f"Leadzio Pro Activated — +{credits} Credits Added!", html, async_send=True)


def send_payment_pending_alert(client_name, client_email, gateway, amount_bdt, trx_id, pkg_name):
    admin_html = _render_html_shell(
        badge_text="PAYMENT SUBMITTED",
        headline="New Payment Pending Approval",
        body_html=f"""
          <p><strong>Client:</strong> {client_name} ({client_email})<br/>
          <strong>Package:</strong> {pkg_name}<br/>
          <strong>Amount:</strong> BDT {amount_bdt}<br/>
          <strong>Gateway:</strong> {gateway.upper()}<br/>
          <strong>TrxID:</strong> <code>{trx_id}</code></p>
        """,
        cta_text="Review in Admin Panel",
        cta_url=f"{SITE_URL}/admin"
    )
    send_html_email(SUPPORT_EMAIL, f"[Leadzio Payment] BDT {amount_bdt} ({trx_id}) from {client_name}", admin_html, async_send=True)


def send_low_credit_reminder(to_email, name="there", remaining_credits=20):
    safe_name = (name or "there").strip()
    body = f"""
      <p style="margin:0 0 12px 0;">Hi <strong style="color:#FFFFFF;">{safe_name}</strong>,</p>
      <p style="margin:0 0 16px 0;">Heads up! Your Leadzio credit balance is running low — you currently have <strong style="color:#FBBF24;">{remaining_credits} Credits</strong> remaining.</p>
      <p style="margin:0 0 16px 0;">Top up anytime via <strong>bKash</strong> or <strong>Nagad</strong> in 30 seconds to keep extracting verified B2B leads without interruption.</p>
    """
    html = _render_html_shell(
        badge_text="LOW CREDITS",
        headline=f"Only {remaining_credits} Credits Left on Your Account",
        body_html=body,
        cta_text="Top Up Credits Now",
        cta_url=SITE_URL,
        recipient_email=to_email
    )
    send_html_email(to_email, f"Leadzio Reminder: {remaining_credits} Credits Remaining", html, async_send=True)


def send_weekly_digest_email(to_email, name="there", total_leads=0, credits_left=0):
    safe_name = (name or "there").strip()
    body = f"""
      <p style="margin:0 0 12px 0;">Hi <strong style="color:#FFFFFF;">{safe_name}</strong>,</p>
      <p style="margin:0 0 16px 0;">Here is your weekly Leadzio activity summary:</p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#111827;border:1px solid #1F2937;border-radius:12px;padding:14px;font-size:13px;">
        <tr><td style="padding:6px 0;color:#94A3B8;">Saved Leads</td><td align="right" style="color:#34D399;font-weight:800;">{total_leads} Leads</td></tr>
        <tr><td style="padding:6px 0;color:#94A3B8;">Available Credits</td><td align="right" style="color:#FFFFFF;font-weight:700;">{credits_left} Cr</td></tr>
      </table>
    """
    html = _render_html_shell(
        badge_text="WEEKLY DIGEST",
        headline="Your Weekly Leadzio Growth Report",
        body_html=body,
        cta_text="Find More Clients",
        cta_url=SITE_URL,
        recipient_email=to_email
    )
    send_html_email(to_email, "Your Weekly Leadzio Growth Summary", html, async_send=True)
