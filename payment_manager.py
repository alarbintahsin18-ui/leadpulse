import os
import json
import uuid
from datetime import datetime
import cloud_store

PAYMENTS_FILE = cloud_store.resolve_local_path(os.path.join("data", "payments.json"))
_CONFIG_FILE = cloud_store.resolve_local_path("config.json")


def get_firebase_db_url():
    return cloud_store.get_firebase_db_url()


def has_cloud_db():
    return cloud_store.has_cloud_db()


def _load_site_settings(force_refresh=False):
    val = cloud_store.read_json("leadzio_site_settings", _CONFIG_FILE, default={}, force_refresh=force_refresh)
    if isinstance(val, dict) and "site_settings" in val and isinstance(val["site_settings"], dict):
        return val["site_settings"]
    return val if isinstance(val, dict) else {}


def _save_site_settings(site_settings_dict):
    # Write local config.json preserving other keys (branding, paysync, etc.)
    cfg = {}
    if os.path.exists(_CONFIG_FILE):
        try:
            with open(_CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
    cfg["site_settings"] = site_settings_dict
    try:
        os.makedirs(os.path.dirname(os.path.abspath(_CONFIG_FILE)), exist_ok=True)
        with open(_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass
    return cloud_store.write_json("leadzio_site_settings", _CONFIG_FILE + ".cloud_cache", site_settings_dict) if cloud_store.has_cloud_db() else True

def get_live_packages():
    """Returns packages merged with live Admin Panel overrides from config.json."""
    settings = _load_site_settings()
    overrides = settings.get("packages", {})
    merged = {}
    for pid, base in PACKAGES.items():
        p = dict(base)
        ov = overrides.get(pid, {})
        if ov.get("name"):
            p["name"] = str(ov["name"]).strip()
        if ov.get("credits") is not None:
            p["credits"] = int(ov["credits"])
        if ov.get("price_bdt") is not None:
            p["price_bdt"] = int(ov["price_bdt"])
        if ov.get("price_usd") is not None:
            p["price_usd"] = int(ov["price_usd"])
        merged[pid] = p
    return merged

def get_live_offer():
    """Returns live Promotional / First-Time Offer configuration from config.json."""
    settings = _load_site_settings()
    raw = settings.get("promo_offer") if isinstance(settings.get("promo_offer"), dict) else None
    if not raw:
        raw = {
            "enabled": True,
            "title": "Global Launch Offer",
            "target_pkg": "all",
            "discount_type": "percent",
            "discount_value": 40,
            "first_time_only": False,
            "promo_code": "LAUNCH40",
            "expires_at": "2027-01-01T23:59:59"
        }
    enabled = bool(raw.get("enabled", False))
    expires_at = str(raw.get("expires_at", "")).strip()
    expired = False
    if enabled and expires_at:
        try:
            exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00").split("+")[0])
            if datetime.now() > exp_dt:
                expired = True
        except Exception:
            pass
    return {
        "enabled": enabled,
        "is_active": bool(enabled and not expired),
        "expired": expired,
        "title": str(raw.get("title", "First-Time Launch Offer")).strip() or "Special Offer",
        "target_pkg": str(raw.get("target_pkg", "starter_500")).strip() or "starter_500",
        "discount_type": str(raw.get("discount_type", "custom_price")).strip() or "custom_price",
        "discount_value": max(0, int(raw.get("discount_value", 250) or 0)),
        "first_time_only": bool(raw.get("first_time_only", True)),
        "promo_code": str(raw.get("promo_code", "")).strip().upper(),
        "expires_at": expires_at
    }

def calculate_package_price(package_id, is_first_time_buyer=True, promo_code=""):
    """Computes final BDT price for a package considering any active Admin promotional offer."""
    live_pkgs = get_live_packages()
    pkg = live_pkgs.get(package_id) or live_pkgs["starter_500"]
    orig_price = max(1, int(pkg.get("price_bdt", 500)))
    offer = get_live_offer()

    result = {
        "package_id": pkg["id"],
        "original_price": orig_price,
        "final_price": orig_price,
        "discount_amount": 0,
        "discount_pct": 0,
        "offer_applied": False,
        "offer_title": "",
        "promo_code_used": ""
    }

    if not offer.get("is_active"):
        return result

    target = offer.get("target_pkg", "all")
    if target != "all" and target != pkg["id"]:
        return result

    if offer.get("first_time_only") and not is_first_time_buyer:
        return result

    req_code = offer.get("promo_code", "")
    entered_code = (promo_code or "").strip().upper()
    if req_code and entered_code != req_code:
        return result

    dtype = offer.get("discount_type", "custom_price")
    dval = offer.get("discount_value", 0)
    if dtype == "custom_price":
        final_price = max(1, min(orig_price, dval)) if dval > 0 else orig_price
    elif dtype == "percent":
        pct = max(0, min(95, dval))
        final_price = max(1, int(round(orig_price * (100 - pct) / 100.0)))
    elif dtype == "fixed":
        final_price = max(1, orig_price - dval)
    else:
        final_price = orig_price

    if final_price < orig_price:
        disc_amt = orig_price - final_price
        disc_pct = int(round((disc_amt / orig_price) * 100))
        result.update({
            "final_price": final_price,
            "discount_amount": disc_amt,
            "discount_pct": disc_pct,
            "offer_applied": True,
            "offer_title": offer.get("title", "Special Offer"),
            "promo_code_used": req_code if req_code else ""
        })
    return result

def get_live_payment_methods():
    """Returns payment methods merged with live Admin Panel numbers."""
    settings = _load_site_settings()
    methods = {k: dict(v) for k, v in PAYMENT_METHODS.items()}
    if settings.get("bkash_number"):
        methods["bkash"]["number"] = str(settings["bkash_number"]).strip()
    if settings.get("nagad_number"):
        methods["nagad"]["number"] = str(settings["nagad_number"]).strip()
    methods["bkash"]["enabled"] = bool(settings.get("bkash_enabled", True))
    methods["nagad"]["enabled"] = bool(settings.get("nagad_enabled", True))
    return methods

PACKAGES = {
    "starter_500": {
        "id": "starter_500",
        "name": "Starter Plan",
        "credits": 500,
        "price_bdt": 500,
        "price_usd": 5,
        "features": ["500 Verified Leads", "Email Verifier Unlocked", "Cold Outreach Unlocked", "Up to 50 Leads / Batch"]
    },
    "growth_2000": {
        "id": "growth_2000",
        "name": "Growth Pro (Best Value)",
        "credits": 2000,
        "price_bdt": 1800,
        "price_usd": 18,
        "features": ["2,000 Verified Leads", "Email Verifier Unlocked", "Cold Outreach Unlocked", "Up to 100 Leads / Batch", "Priority Tech Detector"]
    },
    "agency_5000": {
        "id": "agency_5000",
        "name": "Agency Unlimited",
        "credits": 5000,
        "price_bdt": 4000,
        "price_usd": 40,
        "features": ["5,000 Verified Leads", "All Features Unlocked", "Unlimited Batch Scrapes", "10 SMTP Mailbox Sender", "Lifetime Priority Support"]
    }
}

PAYMENT_METHODS = {
    "bkash": {
        "name": "bKash (Send Money)",
        "number": "01820575753",
        "type": "Personal (Send Money)",
        "logo_color": "#E2136E",
        "instructions": "Open bKash App or dial *247# and choose 'Send Money' to the number above."
    },
    "nagad": {
        "name": "Nagad (Send Money)",
        "number": "01820575753",
        "type": "Personal (Send Money)",
        "logo_color": "#F7931E",
        "instructions": "Open Nagad App or dial *167# and choose 'Send Money' to the number above."
    }
}

def ensure_payments_file():
    os.makedirs(os.path.dirname(PAYMENTS_FILE), exist_ok=True)
    if not os.path.exists(PAYMENTS_FILE):
        with open(PAYMENTS_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, indent=2)

def load_payments():
    data = cloud_store.read_json("leadzio_payments", PAYMENTS_FILE, default=[], force_refresh=True)
    return data if isinstance(data, list) else []

def save_payments(payments):
    cloud_store.write_json("leadzio_payments", PAYMENTS_FILE, payments if isinstance(payments, list) else [])

def submit_payment(client_id, client_name, client_email, gateway, sender_number, trx_id, package_id, is_first_time_buyer=True, promo_code=""):
    """
    Submits a payment and verifies it in real time against live incoming bKash/Nagad SMS
    synced from the owner's Android phone via Leadzio PaySync.
    """
    import sms_payment_sync

    payments = load_payments()
    live_pkgs = get_live_packages()
    pkg = live_pkgs.get(package_id) or live_pkgs["starter_500"]
    pricing = calculate_package_price(pkg["id"], is_first_time_buyer=is_first_time_buyer, promo_code=promo_code)
    expected_bdt = pricing["final_price"]

    trx_clean = trx_id.strip().upper()
    sender_clean = sender_number.strip()
    
    # Prevent duplicate TrxID reuse (both approved and pending)
    for p in payments:
        if p.get("trx_id") == trx_clean and p.get("status") in ("approved", "pending"):
            if p.get("status") == "approved":
                return False, "This Transaction ID has already been used and approved.", None
            return False, "This Transaction ID is already submitted and pending verification.", None

    # Live Mobile SMS Verification via Leadzio PaySync
    matched, code, sync_msg, sms_rec = sms_payment_sync.verify_and_claim_sms(
        trx_id=trx_clean,
        expected_amount=expected_bdt,
        sender_number=sender_clean,
        gateway=gateway
    )

    if not matched and gateway != "binance":
        return False, sync_msg or "Invalid Transaction ID — Transaction ID did not match.", None

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payment_id = f"PAY-{uuid.uuid4().hex[:8].upper()}"
    status = "approved" if matched else "pending"

    record = {
        "id": payment_id,
        "client_id": client_id,
        "client_name": client_name,
        "client_email": client_email,
        "gateway": gateway,
        "sender_number": sender_clean,
        "trx_id": trx_clean,
        "package_id": pkg["id"],
        "package_name": pkg["name"],
        "amount_bdt": expected_bdt,
        "original_amount_bdt": pricing["original_price"],
        "discount_amount_bdt": pricing["discount_amount"],
        "offer_applied": pricing["offer_title"] if pricing["offer_applied"] else "",
        "credits": pkg["credits"],
        "status": status,
        "verification_method": "Auto SMS Sync" if matched else "Waiting for SMS / Admin",
        "created_at": now_str,
        "verified_at": now_str if matched else None
    }
    payments.insert(0, record)
    save_payments(payments)

    if matched:
        return True, f"🎉 {sync_msg} {pkg['credits']} Credits added & PRO features unlocked!", record
    return True, "Binance Pay order submitted! Your Order ID is queued for quick verification.", record


def record_and_approve_gateway_payment(client_id, client_name, client_email, gateway, sender_number, trx_id, invoice_id="", package_id="starter_500", amount_bdt=0):
    """
    Idempotently records and approves a verified gateway payment (e.g., UddoktaPay).
    Returns: (newly_approved: bool, message: str, record: dict | None, already_processed: bool)
    """
    payments = load_payments()
    trx_clean = (trx_id or "").strip().upper()
    inv_clean = (invoice_id or "").strip()

    for p in payments:
        same_trx = bool(trx_clean and (p.get("trx_id") or "").strip().upper() == trx_clean)
        same_inv = bool(inv_clean and (p.get("invoice_id") or "").strip() == inv_clean)
        if same_trx or same_inv:
            if p.get("status") == "approved":
                return False, "Payment already verified and credited.", p, True
            # Upgrade existing pending gateway record once
            p["status"] = "approved"
            if inv_clean:
                p["invoice_id"] = inv_clean
            p["verified_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            p["verification_method"] = f"{gateway.title()} API Verified"
            save_payments(payments)
            return True, "Payment verified successfully!", p, False

    live_pkgs = get_live_packages()
    pkg = live_pkgs.get(package_id) or live_pkgs.get("starter_500") or PACKAGES["starter_500"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    record = {
        "id": f"PAY-{uuid.uuid4().hex[:8].upper()}",
        "client_id": client_id,
        "client_name": client_name or "Client",
        "client_email": client_email or "",
        "gateway": gateway,
        "sender_number": (sender_number or "Automated Checkout").strip(),
        "trx_id": trx_clean or inv_clean,
        "invoice_id": inv_clean,
        "package_id": pkg["id"],
        "package_name": pkg["name"],
        "amount_bdt": float(amount_bdt or pkg.get("price_bdt", 0)),
        "credits": int(pkg.get("credits", 500)),
        "status": "approved",
        "verification_method": f"{gateway.title()} API Verified",
        "created_at": now_str,
        "verified_at": now_str
    }
    payments.insert(0, record)
    save_payments(payments)
    return True, "Payment verified successfully!", record, False

def get_payment_stats():
    payments = load_payments()
    approved = [p for p in payments if p.get("status") == "approved"]
    pending = [p for p in payments if p.get("status") == "pending"]
    rejected = [p for p in payments if p.get("status") == "rejected"]
    
    total_rev = sum(p.get("amount_bdt", 0) for p in approved)
    bkash_rev = sum(p.get("amount_bdt", 0) for p in approved if p.get("gateway") == "bkash")
    nagad_rev = sum(p.get("amount_bdt", 0) for p in approved if p.get("gateway") == "nagad")
    total_credits = sum(p.get("credits", 0) for p in approved)

    return {
        "total_revenue_bdt": total_rev,
        "bkash_revenue_bdt": bkash_rev,
        "nagad_revenue_bdt": nagad_rev,
        "total_credits_sold": total_credits,
        "total_orders": len(payments),
        "approved_count": len(approved),
        "pending_count": len(pending),
        "rejected_count": len(rejected)
    }

def approve_payment(payment_id):
    payments = load_payments()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for p in payments:
        if p.get("id") == payment_id:
            p["status"] = "approved"
            p["verified_at"] = now_str
            save_payments(payments)
            return True, p
    return False, None

def reject_payment(payment_id, reason="Invalid Transaction"):
    payments = load_payments()
    for p in payments:
        if p.get("id") == payment_id:
            p["status"] = "rejected"
            p["rejection_reason"] = reason
            save_payments(payments)
            return True, p
    return False, None

def delete_payment(payment_id):
    payments = load_payments()
    new_payments = [p for p in payments if p.get("id") != payment_id]
    if len(new_payments) != len(payments):
        save_payments(new_payments)
        return True
    return False
