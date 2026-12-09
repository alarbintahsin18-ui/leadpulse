import os
import json
import uuid
from datetime import datetime, timedelta
import cloud_store

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENTERPRISE_FILE = cloud_store.resolve_local_path(os.path.join("data", "enterprise_admin.json"))

DEFAULT_ENTERPRISE_DATA = {
    "campaigns": [],
    "ads": [],
    "sales_team": [],
    "expenses": [],
    "tickets": [],
    "email_campaigns": [],
    "ab_tests": [],
    "admin_roles": [
        {"id": "role_super", "name": "Super Admin", "email": "admin@leadzio.ai", "role": "Super Admin", "2fa": True, "status": "Active"}
    ],
    "admin_audit_logs": [],
    "site_events": {
        "visitors": 0,
        "landing_views": 0,
        "pricing_views": 0,
        "checkout_views": 0
    }
}


def load_enterprise_data():
    data = cloud_store.read_json("leadzio_enterprise_admin", ENTERPRISE_FILE, default=None, force_refresh=True)
    if not isinstance(data, dict):
        data = json.loads(json.dumps(DEFAULT_ENTERPRISE_DATA))
        cloud_store.write_json("leadzio_enterprise_admin", ENTERPRISE_FILE, data)
    for k, v in DEFAULT_ENTERPRISE_DATA.items():
        if k not in data:
            data[k] = json.loads(json.dumps(v)) if isinstance(v, (list, dict)) else v
    return data


def save_enterprise_data(data):
    return cloud_store.write_json("leadzio_enterprise_admin", ENTERPRISE_FILE, data)


def record_admin_audit(actor, action, target="", details=""):
    data = load_enterprise_data()
    data.setdefault("admin_audit_logs", []).insert(0, {
        "id": str(uuid.uuid4())[:8],
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "actor": actor or "Super Admin",
        "action": action,
        "target": target,
        "details": details
    })
    data["admin_audit_logs"] = data["admin_audit_logs"][:300]
    save_enterprise_data(data)


def _parse_dt(ts_str):
    if not ts_str:
        return None
    s = str(ts_str).strip()[:19].replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except Exception:
            pass
    return None


def compute_business_overview(clients_data, payments, outreach_logs, saved_leads_count=0, audit_reports_count=0):
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=7)
    month_start = today_start - timedelta(days=30)
    prev_month_start = today_start - timedelta(days=60)
    year_start = today_start - timedelta(days=365)

    clients = clients_data.get("clients", [])
    txs = clients_data.get("transactions", [])
    ent = load_enterprise_data()

    approved_payments = [p for p in payments if p.get("status") == "approved"]
    refunded_payments = [p for p in payments if p.get("status") == "refunded"]

    # Group approved payments by client to identify First-Time vs Repeat Purchase
    client_orders = {}
    for p in sorted(approved_payments, key=lambda x: x.get("created_at", "")):
        cid = p.get("client_id", "")
        client_orders.setdefault(cid, []).append(p)

    total_rev = 0.0
    today_rev = 0.0
    weekly_rev = 0.0
    monthly_rev = 0.0
    prev_monthly_rev = 0.0
    yearly_rev = 0.0
    first_time_rev = 0.0
    repeat_rev = 0.0
    total_credits_sold = 0

    for cid, orders in client_orders.items():
        for idx, p in enumerate(orders):
            amt = float(p.get("amount_bdt", 0) or 0)
            cr = int(p.get("credits", 0) or 0)
            total_rev += amt
            total_credits_sold += cr
            if idx == 0:
                first_time_rev += amt
            else:
                repeat_rev += amt
            dt = _parse_dt(p.get("verified_at") or p.get("created_at"))
            if dt:
                if dt >= today_start:
                    today_rev += amt
                if dt >= week_start:
                    weekly_rev += amt
                if dt >= month_start:
                    monthly_rev += amt
                elif prev_month_start <= dt < month_start:
                    prev_monthly_rev += amt
                if dt >= year_start:
                    yearly_rev += amt

    refund_amt = sum(float(p.get("amount_bdt", 0) or 0) for p in refunded_payments)
    net_rev = max(0.0, total_rev - refund_amt)
    paid_buyer_count = len([cid for cid, orders in client_orders.items() if orders])
    returning_buyers = len([cid for cid, orders in client_orders.items() if len(orders) >= 2])
    total_orders = len(approved_payments)
    aov = round(total_rev / total_orders, 2) if total_orders > 0 else 0.0
    arpu = round(net_rev / len(clients), 2) if clients else 0.0
    growth_pct = round(((monthly_rev - prev_monthly_rev) / prev_monthly_rev) * 100, 1) if prev_monthly_rev > 0 else (100.0 if monthly_rev > 0 else 0.0)

    # Customer Overview
    total_users = len(clients)
    paid_users = len([c for c in clients if c.get("is_paid") or c.get("plan") in ("premium", "pro", "agency")])
    free_users = total_users - paid_users
    new_today = sum(1 for c in clients if (_parse_dt(c.get("created_at")) or datetime.min) >= today_start)
    new_week = sum(1 for c in clients if (_parse_dt(c.get("created_at")) or datetime.min) >= week_start)
    new_month = sum(1 for c in clients if (_parse_dt(c.get("created_at")) or datetime.min) >= month_start)

    # Activity & Credits
    usage_by_client = {}
    credits_used_total = 0
    feature_counts = {"gmaps": 0, "sales_nav": 0, "email_verifier": 0, "ai_email": 0, "outreach": 0, "audit": 0}
    feature_credits = {"gmaps": 0, "sales_nav": 0, "email_verifier": 0, "outreach": 0}
    failed_ops = sum(1 for l in outreach_logs if l.get("status") == "Failed")

    for t in txs:
        cid = t.get("client_id", "")
        if t.get("type") == "deduct":
            amt = abs(int(t.get("amount", 0) or 0))
            credits_used_total += amt
            usage_by_client[cid] = usage_by_client.get(cid, 0) + amt
            reason = str(t.get("reason", "")).lower()
            if "sales nav" in reason or "linkedin" in reason:
                feature_counts["sales_nav"] += 1
                feature_credits["sales_nav"] += amt
            elif "verif" in reason or "ping" in reason:
                feature_counts["email_verifier"] += 1
                feature_credits["email_verifier"] += amt
            elif "copy" in reason or "generate" in reason:
                feature_counts["ai_email"] += 1
                feature_credits["outreach"] += amt
            elif "outreach" in reason or "cold email" in reason:
                feature_counts["outreach"] += 1
                feature_credits["outreach"] += amt
            elif "audit" in reason:
                feature_counts["audit"] += 1
            else:
                feature_counts["gmaps"] += 1
                feature_credits["gmaps"] += amt

    active_users = sum(1 for c in clients if usage_by_client.get(c.get("id"), 0) > 0)
    inactive_users = total_users - active_users
    remaining_credits = sum(int(c.get("credits", 0) or 0) for c in clients)
    low_credit_users = sum(1 for c in clients if 0 < int(c.get("credits", 0) or 0) <= 15)
    zero_credit_users = sum(1 for c in clients if int(c.get("credits", 0) or 0) <= 0)
    avg_credits = round(remaining_credits / total_users, 1) if total_users else 0.0
    repurchase_rate = round((returning_buyers / paid_buyer_count) * 100, 1) if paid_buyer_count > 0 else 0.0

    # Marketing & Expenses
    campaigns = ent.get("campaigns", [])
    ads = ent.get("ads", [])
    expenses = ent.get("expenses", [])
    events = ent.get("site_events", {})

    total_ad_spend = sum(float(c.get("actual_spend", 0) or 0) for c in campaigns)
    fb_ad_spend = sum(float(c.get("actual_spend", 0) or 0) for c in campaigns if "facebook" in str(c.get("platform", "")).lower())
    total_expenses = total_ad_spend + sum(float(e.get("amount", 0) or 0) for e in expenses)
    net_profit = round(net_rev - total_expenses, 2)

    visitors = int(events.get("visitors", 0) or 0)
    landing_views = int(events.get("landing_views", 0) or 0)
    cac = round(total_ad_spend / paid_buyer_count, 2) if paid_buyer_count > 0 else 0.0
    cpr = round(total_ad_spend / total_users, 2) if total_users > 0 else 0.0
    roas = round(total_rev / total_ad_spend, 2) if total_ad_spend > 0 else 0.0
    roi_pct = round(((total_rev - total_ad_spend) / total_ad_spend) * 100, 1) if total_ad_spend > 0 else 0.0
    conv_rate = round((paid_users / total_users) * 100, 1) if total_users > 0 else 0.0

    best_campaign = max(campaigns, key=lambda c: float(c.get("revenue", 0) or 0)).get("name", "None yet") if campaigns else "None yet"
    best_ad = max(ads, key=lambda a: float(a.get("revenue", 0) or 0)).get("name", "None yet") if ads else "None yet"

    distinct_outreach_camps = len(set((l.get("campaign_id") or "general") for l in outreach_logs))

    return {
        "revenue": {
            "total": round(total_rev, 2),
            "today": round(today_rev, 2),
            "weekly": round(weekly_rev, 2),
            "monthly": round(monthly_rev, 2),
            "yearly": round(yearly_rev, 2),
            "first_time": round(first_time_rev, 2),
            "repeat": round(repeat_rev, 2),
            "refunds": round(refund_amt, 2),
            "net_revenue": round(net_rev, 2),
            "total_expenses": round(total_expenses, 2),
            "net_profit": net_profit,
            "arpu": arpu,
            "aov": aov,
            "growth_pct": growth_pct,
            "total_orders": total_orders
        },
        "customers": {
            "total": total_users,
            "free": free_users,
            "paid": paid_users,
            "active": active_users,
            "inactive": inactive_users,
            "new_today": new_today,
            "new_week": new_week,
            "new_month": new_month,
            "returning": returning_buyers,
            "never_purchased": max(0, total_users - paid_buyer_count),
            "high_value": sum(1 for cid, orders in client_orders.items() if sum(float(o.get("amount_bdt", 0) or 0) for o in orders) >= 1500)
        },
        "credits": {
            "sold": total_credits_sold,
            "used": credits_used_total,
            "remaining": remaining_credits,
            "per_feature": feature_credits,
            "avg_per_user": avg_credits,
            "low_credit_users": low_credit_users,
            "zero_credit_users": zero_credit_users,
            "repurchase_rate": repurchase_rate
        },
        "product": {
            "gmaps_searches": feature_counts["gmaps"],
            "sales_nav_usage": feature_counts["sales_nav"],
            "email_verifications": feature_counts["email_verifier"],
            "ai_emails": feature_counts["ai_email"],
            "outreach_campaigns": distinct_outreach_camps,
            "outreach_sent": len(outreach_logs),
            "audit_reports": audit_reports_count,
            "saved_leads": saved_leads_count,
            "failed_ops": failed_ops
        },
        "marketing": {
            "total_budget": sum(float(c.get("budget", 0) or 0) for c in campaigns),
            "total_ad_spend": round(total_ad_spend, 2),
            "fb_ad_spend": round(fb_ad_spend, 2),
            "visitors": visitors,
            "landing_views": landing_views,
            "registrations": total_users,
            "paid_conversions": paid_buyer_count,
            "cost_per_reg": cpr,
            "cac": cac,
            "roas": roas,
            "roi_pct": roi_pct,
            "conversion_rate": conv_rate,
            "best_campaign": best_campaign,
            "best_ad": best_ad,
            "funnel": [
                {"stage": "Website Visitors", "count": visitors},
                {"stage": "Registered Users", "count": total_users},
                {"stage": "Activated Users", "count": active_users},
                {"stage": "Paid Customers", "count": paid_buyer_count},
                {"stage": "Repeat Customers", "count": returning_buyers}
            ]
        }
    }


def build_customer_timeline(client_obj, clients_data, payments):
    cid = client_obj.get("id")
    events = []
    if client_obj.get("created_at"):
        events.append({
            "title": "Account Created",
            "detail": f"Registered via {client_obj.get('auth_provider', 'google').title()}",
            "timestamp": client_obj.get("created_at"),
            "color": "cyan"
        })
    if client_obj.get("last_login_at"):
        events.append({
            "title": "Last Login",
            "detail": f"IP: {client_obj.get('ip_address', 'N/A')}",
            "timestamp": client_obj.get("last_login_at"),
            "color": "blue"
        })

    for p in payments:
        if p.get("client_id") == cid:
            events.append({
                "title": f"Payment ({p.get('status', '').title()})",
                "detail": f"৳{p.get('amount_bdt', 0)} • {p.get('credits', 0)} Credits ({p.get('gateway', '').upper()})",
                "timestamp": p.get("verified_at") or p.get("created_at") or "",
                "color": "emerald" if p.get("status") == "approved" else "amber"
            })

    for t in clients_data.get("transactions", []):
        if t.get("client_id") == cid:
            is_deduct = t.get("type") == "deduct"
            events.append({
                "title": "Credits Used" if is_deduct else "Credits Added",
                "detail": f"{abs(int(t.get('amount', 0) or 0))} Cr — {t.get('reason', '')}",
                "timestamp": t.get("timestamp", ""),
                "color": "purple" if is_deduct else "emerald"
            })

    if int(client_obj.get("credits", 0) or 0) <= 15:
        events.append({
            "title": "Low / Zero Credit Alert",
            "detail": f"Remaining balance: {client_obj.get('credits', 0)} Credits",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "color": "red"
        })

    events.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return events[:60]


def get_growth_recommendations(overview):
    recs = []
    mkt = overview["marketing"]
    cr = overview["credits"]
    rev = overview["revenue"]

    if cr["zero_credit_users"] > 0:
        recs.append({
            "type": "Repurchase Opportunity",
            "text": f"{cr['zero_credit_users']} customers have 0 credits left. Trigger a targeted refill offer with a 15% promo code."
        })
    if cr["low_credit_users"] > 0:
        recs.append({
            "type": "Retention Alert",
            "text": f"{cr['low_credit_users']} active customers are below 15 credits — ideal time for a starter/growth top-up reminder."
        })
    if mkt["total_ad_spend"] > 0 and mkt["roas"] < 1.5:
        recs.append({
            "type": "Ad Efficiency",
            "text": f"Current ROAS is {mkt['roas']}x. Pause high-CAC ads and reallocate budget to {mkt['best_ad']}."
        })
    if rev["repeat"] > 0:
        recs.append({
            "type": "Forecast (Estimate)",
            "text": f"Projected next-30-day revenue estimate: ৳{int(rev['monthly'] * 1.15):,} based on {cr['repurchase_rate']}% repurchase rate."
        })
    if not recs:
        recs.append({
            "type": "Growth Tip",
            "text": "Create your first tracked UTM campaign in Marketing Command Center to measure real CAC and ROAS."
        })
    return recs
