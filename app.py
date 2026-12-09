import os
import sys
import io
import csv
import json
import base64
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file, Response, redirect
from hunter_engine import (
    HunterIntelligenceEngine,
    clean_phone,
    validate_email_mx,
    generate_email_permutations
)
from storage import HunterStorageManager
from gmaps_scraper import LocalB2BScraper
from email_verifier import verify_email_smtp_ping, bulk_verify_emails, check_domain_deliverability
from outreach_sender import (
    load_accounts,
    save_accounts,
    test_smtp_account,
    send_cold_email,
    send_bulk_cold_emails,
    load_logs,
    AI_PITCH_TEMPLATES,
    generate_personalized_copy,
    generate_all_personalized_emails,
    generate_multi_step_sequence,
    analyze_spam_score
)
from tech_detector import detect_technologies
import client_manager
import payment_manager
import database
import uddoktapay_gateway
from email_tracker import PIXEL_GIF, record_email_open, record_email_click
from linkedin_scraper import linkedin_navigator

# Initialize production SQLite database and migrations
database.init_database()

app = Flask(__name__, template_folder="templates", static_folder="static")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
storage_mgr = HunterStorageManager(BASE_DIR)
engine = HunterIntelligenceEngine()
local_scraper = LocalB2BScraper()

# ── Helper Functions for Client & Credit System ──
def get_request_client_id():
    """Extract client ID from API key, headers, json body, or query params."""
    # 1. API Key Auth (X-API-Key or Authorization Bearer)
    api_key = request.headers.get("X-API-Key")
    if not api_key:
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr.startswith("Bearer "):
            api_key = auth_hdr.split("Bearer ")[1].strip()
    if not api_key:
        api_key = request.args.get("api_key")

    if api_key:
        cl = client_manager.get_client_by_api_key(api_key.strip())
        if cl:
            return cl.get("id")

    # 2. Direct client ID in headers, body or params
    cid = request.headers.get("X-Client-Id")
    if not cid and request.is_json:
        try:
            cid = (request.json or {}).get("client_id")
        except Exception:
            pass
    if not cid:
        cid = request.args.get("client_id")
    cid = (cid or "").strip()

    # 3. Vercel cold-container safety net: auto-rehydrate client if missing from ephemeral /tmp
    if cid and cid not in ("admin", "superadmin") and not client_manager.get_client(cid):
        hdr_email = (request.headers.get("X-Client-Email") or "").strip().lower()
        hdr_name = (request.headers.get("X-Client-Name") or "").strip()
        if hdr_email:
            cl, _, _, _ = client_manager.get_or_create_google_client(
                email=hdr_email,
                name=hdr_name or hdr_email.split("@")[0]
            )
            if cl and cl.get("id"):
                return cl.get("id")
    return cid

def check_and_deduct_credits(cost, reason="Service Usage"):
    """
    Checks if active client has enough credits and deducts them.
    Admins have unlimited credits.
    Guests must log in to get 250 bonus credits.
    Returns (success, balance, message).
    """
    cid = get_request_client_id()
    if cid in ("admin", "superadmin"):
        return True, 999999, "Admin mode (unlimited credits)"
    if not cid:
        return False, 0, "Please sign in with Google to claim your 50 Free Credits and start extracting leads!"
    return client_manager.deduct_credits(cid, cost, reason)

def check_feature_access(feature_name):
    """
    Checks if active client can use the feature.
    Respects live Super Admin feature lock toggles from config.json.
    """
    cid = get_request_client_id()
    if cid in ("admin", "superadmin"):
        return True, "Admin mode"
    if not cid:
        return False, "Please sign in with Google to claim your free trial credits."
    cl = client_manager.get_client(cid)
    if not cl:
        return False, "Client account not found."

    is_paid = client_manager.is_client_paid(cid)
    if not is_paid:
        st = payment_manager._load_site_settings()
        lock_map = {
            "email_verifier": bool(st.get("lock_verifier", False)),
            "outreach_mailer": bool(st.get("lock_outreach", False)),
            "sales_navigator": bool(st.get("lock_sales_nav", False)),
        }
        if lock_map.get(feature_name, False):
            return False, "🔒 This feature is exclusively for Premium subscribers. Free 250 credits cover Lead Extractor (G-Maps & Search). Upgrade via bKash or Nagad to unlock."
    return True, "OK"

def decode_google_jwt(jwt_token):
    try:
        parts = jwt_token.split(".")
        if len(parts) >= 2:
            payload = parts[1]
            payload += "=" * ((4 - len(payload) % 4) % 4)
            decoded_bytes = base64.urlsafe_b64decode(payload)
            return json.loads(decoded_bytes.decode("utf-8"))
    except Exception as e:
        print("[!] JWT decode error:", e)
    return {}

# ── Authentication Endpoints (Google Sign-In & Admin Login) ──
@app.route("/api/auth/google", methods=["POST"])
def auth_google():
    data = request.json or {}
    credential = data.get("credential", "").strip()
    email = data.get("email", "").strip()
    name = data.get("name", "").strip()
    picture = data.get("picture", "").strip()
    
    if credential:
        jwt_info = decode_google_jwt(credential)
        if jwt_info.get("email"):
            email = jwt_info.get("email", "").strip()
            name = jwt_info.get("name", name or "Google User").strip()
            picture = jwt_info.get("picture", picture or "")
            
    if not email:
        return jsonify({"success": False, "message": "Email is required for Google Sign-In."}), 400
        
    device_id = data.get("device_id", "").strip()
    google_uid = data.get("google_uid", "").strip()
    email_verified = data.get("email_verified", True)
    ip_address = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()

    ref_code = data.get("ref_code", "").strip()
    client, is_new, is_admin, trial_abused = client_manager.get_or_create_google_client(
        email, 
        name=name, 
        picture=picture, 
        device_id=device_id, 
        ip_address=ip_address, 
        google_uid=google_uid, 
        email_verified=email_verified,
        ref_code=ref_code
    )
    
    if trial_abused:
        msg = "⚠️ Notice: A free trial (50 credits) has already been claimed on this device or network. To prevent abuse, each user/device is limited to 1 trial. Please purchase a credit pack to recharge your account."
    elif is_new:
        msg = "🎉 Congratulations! 50 Free Bonus Credits have been added to your account!"
        try:
            import email_notifier
            email_notifier.send_welcome_email(
                client.get("email"),
                name=client.get("name", "there"),
                credits=client.get("credits", 50)
            )
        except Exception:
            pass
    else:
        msg = f"Welcome back, {client.get('name')}!"

    return jsonify({
        "success": True,
        "is_new": is_new,
        "is_admin": is_admin,
        "trial_abused": trial_abused,
        "client": client,
        "message": msg
    })

@app.route("/api/auth/admin-login", methods=["POST"])
def auth_admin_login():
    data = request.json or {}
    passcode = data.get("passcode", "").strip()
    if not client_manager.verify_admin_passcode(passcode):
        return jsonify({"success": False, "message": "Incorrect Admin Passcode. Default is 'admin123'."}), 401
        
    admin_info = client_manager.load_clients_data().get("admin", {})
    return jsonify({
        "success": True,
        "is_admin": True,
        "client": {
            "id": "admin",
            "name": admin_info.get("name", "Super Admin"),
            "email": admin_info.get("email", "admin@leadpulse.ai"),
            "role": "admin",
            "unlimited": True
        },
        "message": "Super Admin access granted."
    })

@app.route("/api/auth/send-email-code", methods=["POST"])
def auth_send_email_code():
    import email_auth_manager
    data = request.json or {}
    email = data.get("email", "").strip()
    password = data.get("password", "").strip()

    if not email:
        return jsonify({"success": False, "message": "Email is required."}), 400

    ok, msg, dev_code = email_auth_manager.generate_and_send_code(email, password)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    return jsonify({
        "success": True,
        "message": msg,
        "dev_code": dev_code
    })

@app.route("/api/auth/verify-email-code", methods=["POST"])
def auth_verify_email_code():
    import email_auth_manager
    data = request.json or {}
    email = data.get("email", "").strip()
    code = data.get("code", "").strip()
    device_id = data.get("device_id", "").strip()
    ip_address = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()

    if not email or not code:
        return jsonify({"success": False, "message": "Email and 6-digit verification code are required."}), 400

    ok, msg, client = email_auth_manager.verify_code_and_login(email, code, device_id=device_id, ip_address=ip_address)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    return jsonify({
        "success": True,
        "message": msg,
        "client": client,
        "client_id": client.get("id")
    })

@app.route("/api/client/my-account-summary", methods=["GET"])
def get_my_account_summary():
    cid = get_request_client_id()
    if not cid or cid in ("admin", "superadmin"):
        if cid in ("admin", "superadmin"):
            return jsonify({
                "success": True,
                "is_admin": True,
                "message": "Admin mode"
            })
        return jsonify({"success": False, "message": "No active client session."}), 401

    summary = client_manager.get_client_usage_summary(cid)
    return jsonify(summary)

@app.route("/api/auth/me", methods=["GET"])
def auth_me():
    cid = get_request_client_id()
    if cid in ("admin", "superadmin"):
        admin_info = client_manager.load_clients_data().get("admin", {})
        return jsonify({
            "authenticated": True,
            "is_admin": True,
            "client": {
                "id": "admin",
                "name": admin_info.get("name", "Super Admin"),
                "email": admin_info.get("email", "admin@leadpulse.ai"),
                "unlimited": True
            }
        })
    elif cid:
        cl = client_manager.get_client(cid)
        if cl:
            return jsonify({
                "authenticated": True,
                "is_admin": False,
                "client": cl
            })
    return jsonify({"authenticated": False})

@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Client-Id, X-API-Key, X-Client-Email, X-Client-Name"
    return response

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/admin")
def admin_page():
    return redirect("/?admin=1")

@app.route("/privacy")
def privacy_page():
    return render_template("privacy.html")

@app.route("/terms")
def terms_page():
    return render_template("terms.html")

# ── Client & Credit Management Endpoints (Admin Protected) ──
@app.route("/api/clients", methods=["GET"])
def get_clients_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        # Client requesting data: only return their own account details
        cl = client_manager.get_client(cid)
        txs = client_manager.get_credit_transactions(client_id=cid, limit=20)
        return jsonify({
            "success": True,
            "is_admin": False,
            "client": cl,
            "transactions": txs
        })

    # Admin requesting data: return full management list and totals
    clients = client_manager.get_all_clients()
    stats = client_manager.get_overview_stats()
    txs = client_manager.get_credit_transactions(limit=25)
    return jsonify({
        "success": True,
        "is_admin": True,
        "clients": clients,
        "stats": stats,
        "transactions": txs
    })

@app.route("/api/clients/create", methods=["POST"])
def create_client_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Access Denied: Only Administrators can create client accounts."}), 403

    data = request.json or {}
    name = data.get("name", "").strip()
    email = data.get("email", "").strip()
    company = data.get("company", "").strip()
    credits = int(data.get("credits", 250))
    notes = data.get("notes", "").strip()

    if not name or not email:
        return jsonify({"success": False, "message": "Client Name and Email are required."}), 400

    new_client = client_manager.create_client(name, email, company=company, initial_credits=credits, notes=notes)
    return jsonify({
        "success": True,
        "message": f"Client '{new_client['company']}' created with {credits} credits!",
        "client": new_client
    })

@app.route("/api/clients/update-credits", methods=["POST"])
def update_credits_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Access Denied: Only Administrators can adjust or gift credits."}), 403

    data = request.json or {}
    client_id = data.get("client_id", "").strip()
    amount = int(data.get("amount", 0))
    action = data.get("action", "add").strip() # 'add', 'deduct', 'set'
    note = data.get("note", "").strip()
    is_paid = data.get("is_paid")
    plan = data.get("plan")

    if not client_id:
        return jsonify({"success": False, "message": "Client ID is required."}), 400

    ok, new_bal, msg = client_manager.update_client_credits(
        client_id, amount, action=action, note=note, is_paid=is_paid, plan=plan
    )
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    return jsonify({
        "success": True,
        "message": msg,
        "client_id": client_id,
        "new_balance": new_bal
    })

@app.route("/api/clients/delete", methods=["POST"])
def delete_client_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Access Denied: Only Administrators can delete clients."}), 403

    data = request.json or {}
    client_id = data.get("client_id", "").strip()
    if not client_id:
        return jsonify({"success": False, "message": "Client ID is required."}), 400

    ok, msg = client_manager.delete_client(client_id)
    return jsonify({"success": ok, "message": msg})

@app.route("/api/clients/transactions", methods=["GET"])
def get_transactions_route():
    client_id = request.args.get("client_id")
    limit = int(request.args.get("limit", 50))
    txs = client_manager.get_credit_transactions(client_id=client_id, limit=limit)
    return jsonify({"success": True, "transactions": txs})

@app.route("/api/clients/me", methods=["GET"])
def get_me_route():
    client_id = get_request_client_id()
    client = client_manager.get_client(client_id)
    if not client:
        return jsonify({"success": False, "message": "Client not found."}), 404
    return jsonify({"success": True, "client": client})

# ── Core Search & Lead Intel Routes (with Credit Protection) ──
@app.route("/api/search", methods=["POST"])
def search():
    data = request.json or {}
    query = data.get("query", "").strip()
    search_type = data.get("type", "auto").strip().lower()

    if not query:
        return jsonify({"success": False, "message": "Search query is required."}), 400

    # Credit Check & Deduction (1 credit per single search)
    ok, bal, msg = check_and_deduct_credits(1, f"Single Lead Search: {query}")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    # Auto detect query type if not specified
    if search_type == "auto":
        cleaned_digits = "".join(filter(str.isdigit, query))
        if len(cleaned_digits) >= 7 and ("-" in query or "(" in query or query.startswith("+") or cleaned_digits == query):
            search_type = "phone"
        elif "." in query and not " " in query:
            search_type = "domain"
        else:
            search_type = "company"

    result = {}
    if search_type == "phone":
        result = engine.reverse_phone_lookup(query)
    elif search_type == "domain":
        result = engine.domain_intelligence(query)
    else:
        result = engine.company_lookup(query)

    # Save to history & Excel
    cid = get_request_client_id()
    storage_mgr.save_lead(result, query=query, query_type=search_type, client_id=cid)

    return jsonify({
        "success": True,
        "query": query,
        "type": search_type,
        "data": result,
        "credits_remaining": bal
    })

@app.route("/api/verify-email", methods=["POST"])
def verify_email():
    """Validates email RFC syntax, disposable domains, and DNS MX records."""
    data = request.json or {}
    email = data.get("email", "").strip()
    if not email:
        return jsonify({"success": False, "message": "Email is required."}), 400

    intel = validate_email_mx(email)
    return jsonify({
        "success": True,
        "data": intel
    })

@app.route("/api/email-permutations", methods=["POST"])
def email_permutations():
    """Generates corporate B2B email permutations and tests domain MX."""
    data = request.json or {}
    first_name = data.get("first_name", "").strip()
    last_name = data.get("last_name", "").strip()
    domain = data.get("domain", "").strip()

    if not domain:
        return jsonify({"success": False, "message": "Domain is required."}), 400

    perms = generate_email_permutations(first_name, last_name, domain)
    return jsonify({
        "success": True,
        "domain": domain,
        "first_name": first_name,
        "last_name": last_name,
        "count": len(perms),
        "data": perms
    })

@app.route("/api/bulk", methods=["POST"])
def bulk_enrich():
    """Enriches a batch of queries (1 credit per item)."""
    queries = []

    if "file" in request.files:
        uploaded_file = request.files["file"]
        if uploaded_file.filename.endswith(".csv"):
            content = uploaded_file.stream.read().decode("utf-8-sig", errors="ignore")
            reader = csv.reader(io.StringIO(content))
            for row in reader:
                if row and row[0].strip():
                    queries.append(row[0].strip())
        elif uploaded_file.filename.endswith((".xlsx", ".xls")):
            try:
                import openpyxl
                wb = openpyxl.load_workbook(uploaded_file)
                ws = wb.active
                for r in ws.iter_rows(values_only=True):
                    if r and r[0] and str(r[0]).strip():
                        queries.append(str(r[0]).strip())
            except Exception as e:
                return jsonify({"success": False, "message": f"Excel read error: {e}"}), 400
    else:
        data = request.json or {}
        queries = data.get("queries", [])
        if isinstance(queries, str):
            queries = [q.strip() for q in queries.splitlines() if q.strip()]

    cid = get_request_client_id()
    is_paid = client_manager.is_client_paid(cid)
    free_batch_limit = int(payment_manager._load_site_settings().get("free_batch_limit", 25))
    max_batch = 50 if is_paid else free_batch_limit
    queries = [q for q in queries if q][:max_batch]
    if not queries:
        return jsonify({"success": False, "message": "No valid queries provided."}), 400

    # Credit Check & Deduction (1 credit per item)
    ok, bal, msg = check_and_deduct_credits(len(queries), f"Bulk Lead Enrichment ({len(queries)} items)")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    results = engine.bulk_enrich(queries)
    storage_mgr.save_bulk_leads(results, client_id=cid)

    return jsonify({
        "success": True,
        "total": len(results),
        "data": results,
        "credits_remaining": bal
    })

@app.route("/api/history", methods=["GET"])
def history():
    cid = get_request_client_id()
    records = storage_mgr.get_history(client_id=cid if cid else None)
    return jsonify({"success": True, "history": records})

@app.route("/api/clear-history", methods=["POST"])
def clear_history():
    storage_mgr.clear_history()
    return jsonify({"success": True, "message": "History cleared successfully."})

@app.route("/api/download/xlsx", methods=["GET"])
def download_xlsx():
    storage_mgr.ensure_files()
    if os.path.exists(storage_mgr.xlsx_path):
        return send_file(storage_mgr.xlsx_path, as_attachment=True, download_name="TS_Hunter_Extracted_Leads.xlsx")
    return jsonify({"success": False, "message": "File not found"}), 404

@app.route("/api/download/csv", methods=["GET"])
def download_csv():
    storage_mgr.ensure_files()
    if os.path.exists(storage_mgr.csv_path):
        return send_file(storage_mgr.csv_path, as_attachment=True, download_name="TS_Hunter_Extracted_Leads.csv", mimetype="text/csv")
    return jsonify({"success": False, "message": "File not found"}), 404

# ── Google Maps & Local B2B Scraper (with Credit Protection) ──
@app.route("/api/gmaps/search", methods=["POST"])
def gmaps_search():
    data = request.json or {}
    query = data.get("query", "").strip()
    location = data.get("location", "").strip()
    limit = int(data.get("limit", 15))

    if not query:
        return jsonify({"success": False, "message": "Search query/category is required."}), 400

    # Preliminary Credit & Plan Check
    cid = get_request_client_id()
    if not cid:
        return jsonify({
            "success": False,
            "message": "Login required! Please sign in with Google to extract leads.",
            "login_required": True
        }), 401

    is_paid = client_manager.is_client_paid(cid)
    
    # FREE PLAN LIMIT: Driven live by Super Admin settings (default 25)
    free_batch_limit = int(payment_manager._load_site_settings().get("free_batch_limit", 25))
    if not is_paid and limit > free_batch_limit:
        limit = free_batch_limit

    if cid not in ("admin", "superadmin"):
        cl = client_manager.get_client(cid)
        avail = int(cl.get("credits", 0)) if cl else 0
        if not cl or avail < 1:
            return jsonify({
                "success": False,
                "message": f"Insufficient credits! Required: at least 1 credit. Available: {avail}. Please recharge.",
                "credits_error": True,
                "balance": avail
            }), 402
        if limit > avail:
            limit = avail

    leads = local_scraper.search_local_businesses(query, location=location, limit=limit)

    # Deduct credits for the actual number of leads extracted (1 credit per lead)
    actual_count = len(leads)
    if actual_count > 0:
        ok, bal, msg = check_and_deduct_credits(actual_count, f"G-Maps Leads Extracted: {query} in {location} ({actual_count} leads)")
        if not ok:
            return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402
        storage_mgr.save_gmaps_leads(leads, query=query, location=location, client_id=cid)
    else:
        cl = client_manager.get_client(cid) if cid not in ("admin", "superadmin") else None
        bal = cl.get("credits", 0) if cl else 999999

    return jsonify({
        "success": True,
        "query": query,
        "location": location,
        "total": actual_count,
        "data": leads,
        "credits_remaining": bal,
        "message": "No businesses found for this query/location. Try a broader city or category. 0 credits deducted." if actual_count == 0 else f"Extracted {actual_count} verified leads."
    })

# ── LinkedIn Sales Navigator Decision Maker Scraper (with Credit Protection) ──
@app.route("/api/linkedin/sales-navigator/search", methods=["POST"])
def linkedin_sales_nav_search():
    data = request.json or {}
    role = data.get("role", "CEO, Founder").strip()
    industry = data.get("industry", "").strip()
    location = data.get("location", "").strip()
    company = data.get("company", "").strip()
    keywords = data.get("keywords", "").strip()
    limit = int(data.get("limit", 25))

    # Preliminary Credit & Plan Check
    cid = get_request_client_id()
    if not cid:
        return jsonify({
            "success": False,
            "message": "Login required! Please sign in with Google to use LinkedIn Sales Navigator.",
            "login_required": True
        }), 401

    is_paid = client_manager.is_client_paid(cid)
    ok_feat, msg_feat = check_feature_access("sales_navigator")
    if not ok_feat:
        return jsonify({
            "success": False,
            "message": msg_feat,
            "requires_pro": True
        }), 403

    free_batch_limit = int(payment_manager._load_site_settings().get("free_batch_limit", 25))
    if not is_paid and limit > free_batch_limit:
        limit = free_batch_limit

    if cid not in ("admin", "superadmin"):
        cl = client_manager.get_client(cid)
        avail = int(cl.get("credits", 0)) if cl else 0
        if not cl or avail < 1:
            return jsonify({
                "success": False,
                "message": f"Insufficient credits! Required: at least 1 credit. Available: {avail}. Please recharge.",
                "credits_error": True,
                "balance": avail
            }), 402
        if limit > avail:
            limit = avail

    leads = linkedin_navigator.search_decision_makers(
        role=role,
        industry=industry,
        location=location,
        company=company,
        keywords=keywords,
        limit=limit
    )

    actual_count = len(leads)
    if actual_count > 0:
        ok, bal, msg = check_and_deduct_credits(actual_count, f"LinkedIn Sales Nav Leads: {role} in {industry} ({actual_count} leads)")
        if not ok:
            return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402
        storage_mgr.save_linkedin_leads(leads, query=f"{role} {industry} {location}".strip(), client_id=cid)
    else:
        cl_now = client_manager.get_client(cid) if cid not in ("admin", "superadmin") else None
        bal = cl_now.get("credits", 0) if cl_now else 999999

    # Save into SQLite database
    try:
        for l in leads:
            database.save_enriched_lead(
                client_id=cid,
                business_name=l.get("company", ""),
                category=l.get("industry", ""),
                location=l.get("location", ""),
                phone=l.get("phone", ""),
                email=l.get("email", ""),
                website=l.get("website", ""),
                rating=l.get("potential_score", 95),
                reviews=100,
                lead_data=l
            )
    except Exception as e:
        print(f"[DB Save Error] {e}", flush=True)

    return jsonify({
        "success": True,
        "role": role,
        "industry": industry,
        "location": location,
        "total": len(leads),
        "data": leads,
        "credits_remaining": bal
    })

# ── Zero Bounce Real-Time SMTP Email Ping (with Credit Protection) ──
@app.route("/api/verify-email-ping", methods=["POST"])
def verify_email_ping():
    # Feature Gate: Premium Only
    ok_feat, msg_feat = check_feature_access("email_verifier")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403

    data = request.json or {}
    email = data.get("email", "").strip()
    if not email:
        return jsonify({"success": False, "message": "Email is required."}), 400

    ok, bal, msg = check_and_deduct_credits(1, f"Zero-Bounce Email Ping: {email}")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    result = verify_email_smtp_ping(email)
    return jsonify({
        "success": True,
        "data": result,
        "credits_remaining": bal
    })

@app.route("/api/verify-bulk-emails", methods=["POST"])
def verify_bulk_emails_route():
    # Feature Gate: Premium Only
    ok_feat, msg_feat = check_feature_access("email_verifier")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403
    data = request.json or {}
    emails = data.get("emails", [])
    if not emails:
        return jsonify({"success": False, "message": "No emails provided.", "results": []}), 400

    ok, bal, msg = check_and_deduct_credits(len(emails), f"Bulk Email Verification ({len(emails)} emails)")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    results = bulk_verify_emails(emails)
    return jsonify({
        "success": True,
        "total": len(results),
        "results": results,
        "credits_remaining": bal
    })

# ── Outreach Hub: 10 Domain Mailboxes Management ──
@app.route("/api/outreach/accounts", methods=["GET", "POST"])
def outreach_accounts():
    if request.method == "GET":
        accounts = load_accounts()
        safe_accs = []
        for a in accounts:
            cp = dict(a)
            if cp.get("password"):
                cp["password"] = "••••••••"
            safe_accs.append(cp)
        return jsonify({"success": True, "accounts": safe_accs})

    data = request.json or {}
    new_accounts = data.get("accounts", [])
    if len(new_accounts) > 10:
        return jsonify({"success": False, "message": "Maximum 10 domain mail accounts allowed."}), 400

    existing = load_accounts()
    for acc in new_accounts:
        if acc.get("password") == "••••••••":
            for old in existing:
                if old.get("id") == acc.get("id"):
                    acc["password"] = old.get("password", "")
                    break

    save_accounts(new_accounts)
    return jsonify({"success": True, "message": "Domain mail accounts updated successfully."})

@app.route("/api/outreach/test", methods=["POST"])
def outreach_test():
    data = request.json or {}
    acc = data.get("account", {})
    if acc.get("password") == "••••••••":
        for old in load_accounts():
            if old.get("id") == acc.get("id"):
                acc["password"] = old.get("password", "")
                break
    success, msg = test_smtp_account(acc)
    return jsonify({"success": success, "message": msg})

@app.route("/api/outreach/send", methods=["POST"])
def outreach_send():
    # Feature Gate: Premium Only
    ok_feat, msg_feat = check_feature_access("outreach_mailer")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403

    data = request.json or {}
    to_email = data.get("to_email", "").strip()
    subject = data.get("subject", "").strip()
    body = data.get("body", "").strip()
    account_id = data.get("account_id", "auto")
    lead_info = data.get("lead_info", {})

    if not to_email or not subject or not body:
        return jsonify({"success": False, "message": "Recipient, Subject, and Body are required."}), 400

    ok, bal, msg = check_and_deduct_credits(2, f"AI Cold Email Sent to {to_email}")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    track_opens = bool(data.get("track_opens", False))
    track_clicks = bool(data.get("track_clicks", False))
    campaign_id = (data.get("campaign_id") or "").strip() or "single_test"
    campaign_name = (data.get("campaign_name") or "").strip() or "Single / Test Sends"
    host_url = request.host_url.rstrip("/")
    cid = get_request_client_id()

    success, send_msg = send_cold_email(
        to_email, 
        subject, 
        body, 
        account_id=account_id, 
        lead_info=lead_info,
        track_opens=track_opens,
        track_clicks=track_clicks,
        host_url=host_url,
        client_id=cid,
        campaign_id=campaign_id,
        campaign_name=campaign_name
    )
    return jsonify({"success": success, "message": send_msg, "credits_remaining": bal})

@app.route("/api/outreach/templates", methods=["GET"])
def outreach_templates():
    return jsonify({"success": True, "templates": AI_PITCH_TEMPLATES})

@app.route("/api/outreach/spam-check", methods=["POST"])
def outreach_spam_check():
    data = request.json or {}
    subject = data.get("subject", "")
    body = data.get("body", "")
    report = analyze_spam_score(subject, body)
    return jsonify({"success": True, **report})

@app.route("/api/outreach/generate-all", methods=["POST"])
def outreach_generate_all():
    # Feature Gate: Premium Only
    ok_feat, msg_feat = check_feature_access("outreach_mailer")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403

    data = request.json or {}
    leads = data.get("leads", [])
    service_info = data.get("service_info", {})
    goal = data.get("goal", "software_b2b")
    if not leads:
        return jsonify({"success": False, "message": "No leads provided.", "leads": []}), 400

    # Deduct 2 credits per personalized lead email copy (2 Cr per AI Cold Email)
    ok, bal, msg = check_and_deduct_credits(len(leads) * 2, f"AI Cold Outreach Copy Generation ({len(leads)} leads)")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    personalized = generate_all_personalized_emails(leads, service_info=service_info, goal=goal)
    return jsonify({
        "success": True,
        "total": len(personalized),
        "leads": personalized,
        "credits_remaining": bal
    })

@app.route("/api/outreach/generate-single", methods=["POST"])
def outreach_generate_single():
    data = request.json or {}
    lead = data.get("lead", {})
    service_info = data.get("service_info", {})
    goal = data.get("goal", "software_b2b")
    if not lead:
        return jsonify({"success": False, "message": "No lead provided."}), 400

    copy = generate_personalized_copy(lead, service_info=service_info, goal=goal)
    return jsonify({"success": True, "copy": copy})

@app.route("/api/outreach/bulk-send", methods=["POST"])
def outreach_bulk_send():
    # Feature Gate: Premium Only
    ok_feat, msg_feat = check_feature_access("outreach_mailer")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403
    data = request.json or {}
    leads = data.get("leads", [])
    fallback_subject = data.get("subject", "").strip()
    fallback_body = data.get("body", "").strip()
    account_id = data.get("account_id", "auto")
    delay = int(data.get("delay_seconds") or data.get("delay", 2))
    track_opens = bool(data.get("track_opens", False))
    track_clicks = bool(data.get("track_clicks", False))
    campaign_id = (data.get("campaign_id") or "").strip() or f"camp_{int(time.time())}"
    campaign_name = (data.get("campaign_name") or "").strip() or f"Campaign {datetime.now().strftime('%b %d %H:%M')}"
    host_url = request.host_url.rstrip("/")
    cid = get_request_client_id()

    if not leads:
        return jsonify({"success": False, "message": "Leads list is required."}), 400

    # Deduct 2 credits per recipient lead (2 Cr per AI Cold Email)
    ok, bal, msg = check_and_deduct_credits(len(leads) * 2, f"Bulk AI Cold Email Campaign ({len(leads)} leads)")
    if not ok:
        return jsonify({"success": False, "message": msg, "credits_error": True, "balance": bal}), 402

    ok_send, res = send_bulk_cold_emails(
        leads, 
        fallback_subject, 
        fallback_body, 
        account_id=account_id, 
        delay_seconds=delay,
        track_opens=track_opens,
        track_clicks=track_clicks,
        host_url=host_url,
        client_id=cid,
        campaign_id=campaign_id,
        campaign_name=campaign_name
    )
    if not ok_send:
        return jsonify({"success": False, "message": str(res)}), 400
    return jsonify({
        "success": True,
        "total": res.get("total", 0),
        "sent_count": res.get("delivered", 0),
        "failed_count": res.get("failed", 0),
        "details": res.get("details", []),
        "credits_remaining": bal
    })

@app.route("/api/outreach/logs", methods=["GET"])
def outreach_logs():
    cid = get_request_client_id()
    camp_filter = (request.args.get("campaign_id") or "").strip()
    logs = load_logs()
    if cid and cid not in ("admin", "superadmin"):
        logs = [l for l in logs if not l.get("client_id") or l.get("client_id") == cid]
    camp_map = {}
    for l in logs:
        c_id = l.get("campaign_id") or "general"
        c_name = l.get("campaign_name") or "General Outreach"
        if c_id not in camp_map:
            camp_map[c_id] = {"id": c_id, "name": c_name, "count": 0}
        camp_map[c_id]["count"] += 1
    if camp_filter and camp_filter != "all":
        logs = [l for l in logs if (l.get("campaign_id") or "general") == camp_filter]
    return jsonify({"success": True, "logs": logs, "campaigns": list(camp_map.values())})

# ── Tech Stack Detector Route ──
@app.route("/api/detect-tech", methods=["POST"])
def detect_tech_route():
    data = request.json or {}
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"success": False, "message": "URL is required"}), 400
    if not url.startswith("http"):
        url = "https://" + url

    from hunter_engine import fetch_url
    p = fetch_url(url)
    techs = detect_technologies(p.get("html", ""))
    return jsonify({"success": True, "url": url, "tech_stack": techs})

# ── bKash & Nagad Payment Endpoints ──
@app.route("/api/payment/methods", methods=["GET"])
def payment_methods_route():
    return jsonify({
        "success": True,
        "packages": list(payment_manager.get_live_packages().values()),
        "methods": payment_manager.get_live_payment_methods()
    })

@app.route("/api/payment/submit", methods=["POST"])
def payment_submit_route():
    data = request.json or {}
    cid = get_request_client_id()
    if not cid:
        return jsonify({"success": False, "message": "Please sign in before submitting payment verification."}), 401
    
    cl = client_manager.get_client(cid)
    if not cl:
        return jsonify({"success": False, "message": "Client account not found."}), 404
        
    gateway = data.get("gateway", "bkash").strip().lower()
    sender_number = data.get("sender_number", "").strip()
    trx_id = data.get("trx_id", "").strip().upper()
    package_id = data.get("package_id", "starter_500").strip()
    
    if gateway == "binance":
        if not sender_number or len(sender_number) < 4:
            return jsonify({"success": False, "message": "Please enter your Binance Pay ID, UID, or Email."}), 400
    else:
        if not sender_number or len(sender_number) < 11:
            return jsonify({"success": False, "message": "Please enter a valid 11-digit bKash/Nagad sender phone number."}), 400
    if not trx_id or len(trx_id) < 6:
        return jsonify({"success": False, "message": "Please enter a valid Transaction / Order ID."}), 400
        
    live_pkgs = payment_manager.get_live_packages()
    pkg = live_pkgs.get(package_id, live_pkgs["starter_500"])
    
    promo_code = str(data.get("promo_code", "")).strip().upper()
    is_first_time = not client_manager.is_client_paid(cid)

    ok, msg, rec = payment_manager.submit_payment(
        client_id=cid,
        client_name=cl.get("name", "User"),
        client_email=cl.get("email", ""),
        gateway=gateway,
        sender_number=sender_number,
        trx_id=trx_id,
        package_id=package_id,
        is_first_time_buyer=is_first_time,
        promo_code=promo_code
    )
    
    if ok and rec and rec.get("status") == "approved":
        # Upgrade client to PREMIUM and credit balance immediately on live SMS match (idempotent by trx_id)
        client_manager.activate_paid_status(cid, plan="premium", add_credits=pkg["credits"], payment_ref=trx_id)
        try:
            import email_notifier
            email_notifier.send_service_activated_email(
                cl.get("email", ""),
                name=cl.get("name", "Customer"),
                plan_name=pkg.get("name", "Premium Plan"),
                credits=pkg.get("credits", 500),
                amount_bdt=rec.get("amount_bdt", pkg.get("price_bdt", 500)),
                trx_id=trx_id
            )
        except Exception:
            pass
    elif ok and rec and rec.get("status") == "pending":
        try:
            import email_notifier
            email_notifier.send_payment_pending_alert(
                cl.get("name", "Customer"),
                cl.get("email", ""),
                gateway,
                rec.get("amount_bdt", pkg.get("price_bdt", 500)),
                trx_id,
                pkg.get("name", "Premium Plan")
            )
        except Exception:
            pass

    is_approved = bool(ok and rec and rec.get("status") == "approved")
    return jsonify({
        "success": ok,
        "approved": is_approved,
        "status": rec.get("status") if rec else "failed",
        "message": msg,
        "payment": rec,
        "credits_added": pkg["credits"] if is_approved else 0,
        "is_paid": is_approved
    })

@app.route("/api/payment/history", methods=["GET"])
def payment_history_route():
    cid = get_request_client_id()
    payments = payment_manager.load_payments()
    if cid not in ("admin", "superadmin"):
        payments = [p for p in payments if p.get("client_id") == cid]
    return jsonify({"success": True, "payments": payments})

@app.route("/api/admin/payments", methods=["GET"])
def admin_payments_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    payments = payment_manager.load_payments()
    stats = payment_manager.get_payment_stats()
    return jsonify({"success": True, "payments": payments, "stats": stats})

@app.route("/api/admin/revenue-stats", methods=["GET"])
def admin_revenue_stats_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    stats = payment_manager.get_payment_stats()
    return jsonify({"success": True, "stats": stats})

@app.route("/api/admin/payment/approve", methods=["POST"])
def admin_payment_approve_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    pay_id = data.get("payment_id")
    payments = payment_manager.load_payments()
    for p in payments:
        if p.get("id") == pay_id:
            if p.get("status") == "approved":
                return jsonify({"success": True, "message": "This payment was already approved earlier."})
            p["status"] = "approved"
            p["verified_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            p["verification_method"] = "Admin Approved"
            payment_manager.save_payments(payments)
            # Add credits & upgrade
            client_manager.activate_paid_status(p["client_id"], plan="premium", add_credits=p.get("credits", 500))
            try:
                import email_notifier
                email_notifier.send_service_activated_email(
                    p.get("client_email", ""),
                    name=p.get("client_name", "Customer"),
                    plan_name=p.get("package_name", "Premium Plan"),
                    credits=p.get("credits", 500),
                    amount_bdt=p.get("amount_bdt", 500),
                    trx_id=p.get("trx_id", "")
                )
            except Exception:
                pass
            return jsonify({"success": True, "message": "Payment successfully approved and credits added to client account!"})
    return jsonify({"success": False, "message": "Payment not found."}), 404

@app.route("/api/admin/payment/reject", methods=["POST"])
def admin_payment_reject_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    pay_id = data.get("payment_id")
    reason = data.get("reason", "Invalid TrxID or payment not received")
    ok, p = payment_manager.reject_payment(pay_id, reason=reason)
    if ok:
        return jsonify({"success": True, "message": "Payment rejected."})
    return jsonify({"success": False, "message": "Payment not found."}), 404

@app.route("/api/admin/payment/delete", methods=["POST"])
def admin_payment_delete_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    pay_id = data.get("payment_id")
    ok = payment_manager.delete_payment(pay_id)
    if ok:
        return jsonify({"success": True, "message": "Payment record deleted."})
    return jsonify({"success": False, "message": "Payment not found."}), 404

@app.route("/api/admin/client/toggle-paid", methods=["POST"])
def admin_toggle_paid_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    client_id = data.get("client_id")
    ok, is_paid, msg = client_manager.toggle_client_paid_status(client_id)
    return jsonify({"success": ok, "is_paid": is_paid, "message": msg})

@app.route("/api/admin/client/toggle-status", methods=["POST"])
def admin_toggle_status_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    client_id = (data.get("client_id") or "").strip()
    ok, new_status, msg = client_manager.toggle_client_status(client_id)
    return jsonify({"success": ok, "status": new_status, "message": msg})

@app.route("/api/admin/client/update", methods=["POST"])
def admin_update_client_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    client_id = (data.get("client_id") or "").strip()
    ok, cl, msg = client_manager.update_client_profile(
        client_id,
        name=data.get("name"),
        company=data.get("company"),
        email=data.get("email"),
        notes=data.get("notes")
    )
    return jsonify({"success": ok, "client": cl, "message": msg})

@app.route("/api/admin/leads/delete-all", methods=["POST"])
def admin_delete_all_leads_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    try:
        storage_mgr.clear_history()
    except Exception as e:
        print("[!] Storage clear error:", e)
    try:
        conn = database.get_db_connection()
        conn.execute("DELETE FROM enriched_leads")
        conn.commit()
        conn.close()
    except Exception as e:
        print("[!] SQLite enriched_leads clear error:", e)
    return jsonify({"success": True, "message": "All extracted leads & archive records deleted permanently!"})

# ══════════════════════════════════════════════════════════════════
# UDDOKTAPAY AUTOMATED PAYMENT GATEWAY (BKASH, NAGAD, ROCKET)
# ══════════════════════════════════════════════════════════════════
@app.route("/api/payment/uddoktapay/initiate", methods=["POST"])
def payment_uddoktapay_initiate():
    cid = get_request_client_id()
    if not cid:
        return jsonify({"success": False, "message": "Please sign in with Google to initiate payment."}), 401
    cl = client_manager.get_client(cid)
    if not cl:
        return jsonify({"success": False, "message": "Client account not found."}), 404

    data = request.json or {}
    package_id = data.get("package_id", "starter_500")
    live_pkgs = payment_manager.get_live_packages()
    pkg = live_pkgs.get(package_id, live_pkgs["starter_500"])

    host_url = request.host_url.rstrip("/")
    redirect_url = f"{host_url}/?payment=success"
    cancel_url = f"{host_url}/?payment=cancelled"
    webhook_url = f"{host_url}/api/payment/uddoktapay/webhook"

    ok, payment_url = uddoktapay_gateway.create_uddoktapay_charge(
        client=cl,
        package=pkg,
        redirect_url=redirect_url,
        cancel_url=cancel_url,
        webhook_url=webhook_url
    )

    if ok:
        return jsonify({
            "success": True,
            "payment_url": payment_url,
            "amount": pkg["price_bdt"],
            "package_name": pkg["name"]
        })
    return jsonify({"success": False, "message": payment_url}), 400

@app.route("/api/payment/uddoktapay/verify", methods=["POST"])
def payment_uddoktapay_verify():
    """Direct verification of UddoktaPay invoice via v2 API."""
    data = request.json or {}
    invoice_id = data.get("invoice_id", "").strip()
    if not invoice_id:
        return jsonify({"success": False, "message": "invoice_id is required."}), 400

    ok, msg, payload = uddoktapay_gateway.verify_uddoktapay_invoice(invoice_id)
    if ok:
        cid = payload.get("client_id")
        pkg_id = payload.get("package_id") or "starter_500"
        trx_id = (payload.get("trx_id") or invoice_id).strip().upper()
        live_pkgs = payment_manager.get_live_packages()
        pkg = live_pkgs.get(pkg_id, live_pkgs.get("starter_500"))
        credits_to_add = int(pkg.get("credits", 500)) if pkg else 500

        if not cid:
            return jsonify({"success": False, "message": "Client ID missing in payment metadata."}), 400

        cl = client_manager.get_client(cid)
        newly_approved, pay_msg, rec, already_processed = payment_manager.record_and_approve_gateway_payment(
            client_id=cid,
            client_name=cl.get("name", "UddoktaPay Client") if cl else "UddoktaPay Client",
            client_email=cl.get("email", "") if cl else "",
            gateway="uddoktapay",
            sender_number=payload.get("sender_number", "Automated Checkout"),
            trx_id=trx_id,
            invoice_id=invoice_id,
            package_id=pkg_id,
            amount_bdt=payload.get("amount", 0)
        )
        if already_processed or not newly_approved:
            return jsonify({
                "success": True,
                "message": "Payment already verified and credited.",
                "credits_added": 0,
                "already_processed": True
            })

        credited, _ = client_manager.activate_paid_status(
            cid, plan="premium", add_credits=credits_to_add, payment_ref=trx_id or invoice_id
        )
        return jsonify({
            "success": True,
            "message": "Payment verified successfully via UddoktaPay!" if credited else "Payment already verified and credited.",
            "credits_added": credits_to_add if credited else 0
        })
    return jsonify({"success": False, "message": msg}), 400

@app.route("/api/admin/settings/uddoktapay", methods=["GET", "POST"])
def admin_uddoktapay_settings():
    """Admin configuration for UddoktaPay API credentials."""
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403

    if request.method == "POST":
        data = request.json or {}
        api_key = data.get("api_key", "").strip()
        env = data.get("env", "live").strip()
        uddoktapay_gateway.save_uddoktapay_config(api_key=api_key, env=env)
        return jsonify({"success": True, "message": "UddoktaPay settings updated successfully!"})

    cfg = uddoktapay_gateway.get_uddoktapay_config()
    raw_key = cfg["api_key"]
    masked_key = (raw_key[:4] + "..." + raw_key[-4:]) if len(raw_key) > 8 else ("***" if raw_key else "")
    host_url = request.host_url.rstrip("/")
    return jsonify({
        "success": True,
        "env": cfg["env"],
        "is_configured": cfg["is_configured"],
        "has_api_key": bool(raw_key),
        "masked_api_key": masked_key,
        "webhook_url": f"{host_url}/api/payment/uddoktapay/webhook"
    })

@app.route("/api/payment/uddoktapay/webhook", methods=["POST"])
def payment_uddoktapay_webhook():
    data = request.json or {}
    api_key_header = request.headers.get("RT-UDDOKTAPAY-API-KEY", "")
    ok, msg, payload = uddoktapay_gateway.verify_uddoktapay_webhook(data, api_key_header)

    if ok:
        cid = payload.get("client_id")
        pkg_id = payload.get("package_id") or "starter_500"
        trx_id = (payload.get("trx_id") or "").strip().upper()
        invoice_id = (data.get("invoice_id") or "").strip()
        live_pkgs = payment_manager.get_live_packages()
        pkg = live_pkgs.get(pkg_id, live_pkgs.get("starter_500"))
        credits_to_add = int(pkg.get("credits", 500)) if pkg else 500

        if cid:
            cl = client_manager.get_client(cid)
            newly_approved, _, _, already_processed = payment_manager.record_and_approve_gateway_payment(
                client_id=cid,
                client_name=cl.get("name", "UddoktaPay User") if cl else "UddoktaPay User",
                client_email=cl.get("email", "") if cl else "",
                gateway="uddoktapay",
                sender_number=payload.get("sender_number", "Automated"),
                trx_id=trx_id or invoice_id,
                invoice_id=invoice_id,
                package_id=pkg_id,
                amount_bdt=payload.get("amount", 0)
            )
            if newly_approved and not already_processed:
                client_manager.activate_paid_status(
                    cid, plan="premium", add_credits=credits_to_add, payment_ref=trx_id or invoice_id
                )
        return jsonify({"status": True, "message": "Processed successfully"}), 200

    return jsonify({"status": False, "message": msg}), 400

# ══════════════════════════════════════════════════════════════════
# EMAIL OPEN & CLICK TRACKING PIXEL (ZERO-SPAM ARCHITECTURE)
# ══════════════════════════════════════════════════════════════════
@app.route("/api/track/open/<tracking_id>.png", methods=["GET"])
def track_email_open(tracking_id):
    """Returns 1x1 transparent GIF and records email read event."""
    ip = request.remote_addr or ""
    ua = request.user_agent.string if request.user_agent else ""
    record_email_open(tracking_id, ip=ip, user_agent=ua)
    
    resp = Response(PIXEL_GIF, mimetype="image/gif")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp

@app.route("/api/track/click/<tracking_id>", methods=["GET"])
def track_email_click(tracking_id):
    """Records click event and redirects cleanly to target destination."""
    url = request.args.get("url") or "https://google.com"
    target = record_email_click(tracking_id, url)
    return redirect(target)

# ══════════════════════════════════════════════════════════════════
# INTEGRATIONS & WEBHOOK EXPORT (GOOGLE SHEETS / ZAPIER / MAKE)
# ══════════════════════════════════════════════════════════════════
@app.route("/api/leads/export/webhook", methods=["POST"])
def export_leads_webhook():
    cid = get_request_client_id()
    data = request.json or {}
    webhook_url = data.get("webhook_url", "").strip()
    leads = data.get("leads", [])

    if not webhook_url or not webhook_url.startswith("http"):
        return jsonify({"success": False, "message": "Please provide a valid Webhook URL (e.g. Zapier or Make)."}), 400
    if not leads:
        return jsonify({"success": False, "message": "No leads found to export."}), 400

    try:
        payload = json.dumps({
            "source": "Leadzio AI",
            "timestamp": datetime.now().isoformat(),
            "client_id": cid,
            "total_leads": len(leads),
            "leads": leads
        }).encode("utf-8")

        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "LeadPulse-AI/1.0"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            return jsonify({
                "success": True,
                "message": f"Successfully dispatched {len(leads)} leads to your Webhook / Google Sheets!"
            })
    except Exception as e:
        return jsonify({"success": False, "message": f"Webhook dispatch error: {str(e)}"}), 500



# ══════════════════════════════════════════════════════════════════
# ADVANCED SAAS EXTENSIONS: REFERRALS, WHITE-LABEL, HEALTH & DRIP
# ══════════════════════════════════════════════════════════════════

_BUNDLED_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
CONFIG_PATH = "/tmp/config.json" if os.environ.get("VERCEL") else _BUNDLED_CONFIG_PATH
if os.environ.get("VERCEL") and not os.path.exists(CONFIG_PATH) and os.path.exists(_BUNDLED_CONFIG_PATH):
    try:
        import shutil as _shutil
        _shutil.copyfile(_BUNDLED_CONFIG_PATH, CONFIG_PATH)
    except Exception:
        pass

def load_branding_config():
    if not os.path.exists(CONFIG_PATH):
        return {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            return cfg.get("branding", {})
    except Exception:
        return {}

def save_branding_config(branding_dict):
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
    cfg["branding"] = branding_dict
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)

@app.route("/api/branding", methods=["GET"])
def get_branding():
    b = load_branding_config()
    static_img = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img")
    bkash_qr = b.get("bkash_qr") or ("/static/img/bkash_qr.png" if os.path.exists(os.path.join(static_img, "bkash_qr.png")) else "")
    nagad_qr = b.get("nagad_qr") or ("/static/img/nagad_qr.png" if os.path.exists(os.path.join(static_img, "nagad_qr.png")) else "")
    binance_qr = b.get("binance_qr") or ("/static/img/binance_qr.png" if os.path.exists(os.path.join(static_img, "binance_qr.png")) else "")
    return jsonify({
        "success": True,
        "brand_name": b.get("brand_name", "Leadzio AI"),
        "logo_url": b.get("logo_url", ""),
        "support_contact": b.get("support_contact", "01820575753"),
        "custom_footer": b.get("custom_footer", "Leadzio AI Intelligence Pro &bull; Agency Operating System"),
        "bkash_qr": bkash_qr,
        "nagad_qr": nagad_qr,
        "binance_qr": binance_qr
    })

@app.route("/api/admin/paysync/upload-qr", methods=["POST"])
def admin_upload_payment_qr():
    """Saves uploaded bKash, Nagad, or Binance QR Code image cleanly."""
    import base64 as _b64
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    gw = (data.get("gateway") or "bkash").strip().lower()
    if gw not in ("bkash", "nagad", "binance"):
        return jsonify({"success": False, "message": "Invalid gateway."}), 400
    img_data = (data.get("image_data") or "").strip()
    if not img_data:
        return jsonify({"success": False, "message": "QR image data is required."}), 400

    # Save into static/img/{gw}_qr.png (or store data URL in config on Vercel)
    b = load_branding_config()
    if img_data.startswith("data:image") and "," in img_data:
        if not os.environ.get("VERCEL"):
            try:
                raw_bytes = _b64.b64decode(img_data.split(",", 1)[1])
                img_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img")
                os.makedirs(img_dir, exist_ok=True)
                out_file = os.path.join(img_dir, f"{gw}_qr.png")
                with open(out_file, "wb") as f:
                    f.write(raw_bytes)
                b[f"{gw}_qr"] = f"/static/img/{gw}_qr.png?v={int(datetime.now().timestamp())}"
            except Exception as e:
                return jsonify({"success": False, "message": f"Failed to save QR: {e}"}), 500
        else:
            b[f"{gw}_qr"] = img_data
    else:
        b[f"{gw}_qr"] = img_data

    save_branding_config(b)
    return jsonify({"success": True, "message": f"{gw.upper()} Personal QR Code saved!", "qr_url": b[f"{gw}_qr"]})

@app.route("/api/admin/settings/branding", methods=["GET", "POST"])
def admin_branding_settings():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403

    if request.method == "POST":
        data = request.json or {}
        branding = {
            "brand_name": data.get("brand_name", "Leadzio AI").strip(),
            "logo_url": data.get("logo_url", "").strip(),
            "support_contact": data.get("support_contact", "").strip(),
            "custom_footer": data.get("custom_footer", "").strip()
        }
        save_branding_config(branding)
        return jsonify({"success": True, "message": "Agency White-Label branding updated successfully!"})

    b = load_branding_config()
    return jsonify({
        "success": True,
        "brand_name": b.get("brand_name", "Leadzio AI"),
        "logo_url": b.get("logo_url", ""),
        "support_contact": b.get("support_contact", "01820575753"),
        "custom_footer": b.get("custom_footer", "Leadzio AI Intelligence Pro &bull; Agency Operating System")
    })

@app.route("/api/client/referral-stats", methods=["GET"])
def client_referral_stats():
    cid = get_request_client_id()
    if not cid:
        return jsonify({"success": False, "message": "Login required."}), 401
    stats = client_manager.get_referral_stats(cid)
    host_url = request.host_url.rstrip("/")
    stats["referral_link"] = f"{host_url}/?ref={stats.get('referral_code', '')}"
    return jsonify({"success": True, "stats": stats})

@app.route("/api/tools/check-domain-health", methods=["POST"])
def tools_check_domain_health():
    # Feature Gate: Premium Only
    ok_feat, msg_feat = check_feature_access("email_verifier")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403
    data = request.json or {}
    domain = data.get("domain", "").strip()
    if not domain:
        return jsonify({"success": False, "message": "Domain is required."}), 400
    res = check_domain_deliverability(domain)
    return jsonify({"success": True, "result": res})

@app.route("/api/outreach/sequence", methods=["POST"])
def outreach_sequence():
    ok_feat, msg_feat = check_feature_access("outreach_mailer")
    if not ok_feat:
        return jsonify({"success": False, "feature_locked": True, "message": msg_feat}), 403
    data = request.json or {}
    lead = data.get("lead", {})
    service_info = data.get("service_info", {})
    goal = data.get("goal", "meta_ads")
    if not lead:
        return jsonify({"success": False, "message": "Lead details are required."}), 400
    seq = generate_multi_step_sequence(lead, service_info=service_info, goal=goal)
    return jsonify({"success": True, "sequence": seq})


# ══════════════════════════════════════════════════════════════════
# CLIENTHUNT PAYSYNC — SELF-HOSTED MOBILE SMS PAYMENT AUTOMATION
# ══════════════════════════════════════════════════════════════════
import sms_payment_sync

@app.route("/api/sms-sync/receive", methods=["POST"])
def sms_sync_receive():
    """Receives live incoming bKash/Nagad SMS from the owner's Android companion app."""
    data = request.json or request.form or {}
    api_key = request.headers.get("X-PaySync-Key") or data.get("api_key") or data.get("sync_key") or ""
    if not sms_payment_sync.verify_sync_key(api_key):
        return jsonify({"success": False, "message": "Invalid PaySync API Key."}), 401

    sender = str(data.get("sender") or data.get("from") or "")
    message = str(data.get("message") or data.get("body") or data.get("text") or "")
    device = str(data.get("device") or data.get("device_name") or "Android Phone")

    if data.get("ping") or "connection ping test" in message.lower():
        cfg = sms_payment_sync._load_config()
        ps = cfg.get("paysync") or sms_payment_sync.get_paysync_config()
        ps["last_sync_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ps["device_name"] = device
        cfg["paysync"] = ps
        sms_payment_sync._save_config(cfg)
        return jsonify({"success": True, "message": "Ping OK! Phone connected to Leadzio PaySync."}), 200

    ok, msg, rec, auto_approved = sms_payment_sync.record_incoming_sms(
        sender_title=sender,
        message_text=message,
        device_name=device
    )
    return jsonify({
        "success": ok,
        "message": msg,
        "sms": rec,
        "auto_approved_order": auto_approved
    }), 200

@app.route("/api/admin/paysync/status", methods=["GET"])
def admin_paysync_status():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    cfg = sms_payment_sync.get_paysync_config()
    inbox = sms_payment_sync.load_sms_inbox()[:30]
    host_url = request.host_url.rstrip("/")
    return jsonify({
        "success": True,
        "sync_key": cfg.get("sync_key"),
        "enabled": cfg.get("enabled", True),
        "last_sync_at": cfg.get("last_sync_at"),
        "device_name": cfg.get("device_name", "Not Connected Yet"),
        "webhook_url": f"{host_url}/api/sms-sync/receive",
        "sms_inbox": inbox
    })

@app.route("/api/admin/paysync/config", methods=["POST"])
def admin_paysync_config():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    cfg = sms_payment_sync.save_paysync_config(
        sync_key=data.get("sync_key"),
        enabled=data.get("enabled", True),
        regenerate=bool(data.get("regenerate", False))
    )
    return jsonify({"success": True, "message": "PaySync Mobile Key updated!", "config": cfg})

@app.route("/api/admin/paysync/simulate", methods=["POST"])
def admin_paysync_simulate():
    """Admin-only test simulator to verify live bKash/Nagad SMS parsing & auto-matching."""
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    gateway = (data.get("gateway") or "bkash").lower()
    amount = data.get("amount", 500)
    sender = (data.get("sender_number") or "01711223344").strip()
    trx_id = (data.get("trx_id") or f"TST{uuid.uuid4().hex[:7].upper()}").strip().upper()
    if gateway == "nagad":
        raw = f"Money Received. Amount: Tk {amount}.00 Sender: {sender} Ref: Leadzio TxnID: {trx_id} Balance: Tk 9500.00"
        title = "NAGAD"
    else:
        raw = f"You have received Tk {amount}.00 from {sender}. Fee Tk 0.00. Balance Tk 9500.00. TrxID {trx_id}"
        title = "bKash"
    ok, msg, rec, auto_app = sms_payment_sync.record_incoming_sms(title, raw, device_name="Admin Test Simulator")
    return jsonify({"success": ok, "message": msg, "sms": rec, "auto_approved_order": auto_app})

@app.route("/api/site-config", methods=["GET"])
def get_public_site_config():
    """Public live configuration driven 100% by Super Admin Panel."""
    st = payment_manager._load_site_settings(force_refresh=True)
    cid = get_request_client_id()
    is_first_time_buyer = True
    if cid and cid not in ("admin", "superadmin"):
        is_first_time_buyer = not client_manager.is_client_paid(cid)
    resp = jsonify({
        "success": True,
        "packages": payment_manager.get_live_packages(),
        "methods": payment_manager.get_live_payment_methods(),
        "promo_offer": payment_manager.get_live_offer(),
        "is_first_time_buyer": is_first_time_buyer,
        "bkash_number": st.get("bkash_number", "01820575753"),
        "nagad_number": st.get("nagad_number", "01820575753"),
        "binance_pay_id": st.get("binance_pay_id", ""),
        "support_whatsapp": st.get("support_whatsapp", "01820575753"),
        "free_trial_credits": int(st.get("free_trial_credits", 50)),
        "free_batch_limit": int(st.get("free_batch_limit", 25)),
        "referral_inviter_bonus": int(st.get("referral_inviter_bonus", 100)),
        "referral_friend_bonus": int(st.get("referral_friend_bonus", 50)),
        "referral_commission_pct": int(st.get("referral_commission_pct", 20)),
        "lock_sales_nav": bool(st.get("lock_sales_nav", False)),
        "lock_verifier": bool(st.get("lock_verifier", False)),
        "lock_outreach": bool(st.get("lock_outreach", False)),
        "announcement_text": st.get("announcement_text", "")
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp

@app.route("/api/admin/settings/all", methods=["GET", "POST"])
def admin_all_settings():
    """Super Admin master settings controller: Pricing, Numbers, Limits, Feature Gates, Passcode."""
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403

    st = payment_manager._load_site_settings(force_refresh=True)

    if request.method == "POST":
        data = request.json or {}

        # 1. Dynamic Pricing Packages
        if isinstance(data.get("packages"), dict):
            st["packages"] = data["packages"]

        # 2. Payment Numbers & Support
        for k in ["bkash_number", "nagad_number", "binance_pay_id", "support_whatsapp", "announcement_text", "smtp_email", "smtp_app_password"]:
            if k in data:
                st[k] = str(data[k]).strip()

        # 3. Numeric Limits & Referral Bonuses
        for k in ["free_trial_credits", "free_batch_limit", "referral_inviter_bonus", "referral_friend_bonus", "referral_commission_pct"]:
            if k in data and str(data[k]).strip() != "":
                try:
                    st[k] = max(0, int(data[k]))
                except Exception:
                    pass

        # 4. Feature Lock Toggles
        for k in ["lock_sales_nav", "lock_verifier", "lock_outreach", "bkash_enabled", "nagad_enabled"]:
            if k in data:
                st[k] = bool(data[k])

        # 4b. Promotional Offer / First-Time Deal Campaign
        if isinstance(data.get("promo_offer"), dict):
            po = data["promo_offer"]
            try:
                dval = max(0, int(po.get("discount_value", 0) or 0))
            except Exception:
                dval = 0
            st["promo_offer"] = {
                "enabled": bool(po.get("enabled", False)),
                "title": str(po.get("title", "First-Time Launch Offer")).strip() or "Special Offer",
                "target_pkg": str(po.get("target_pkg", "starter_500")).strip() or "starter_500",
                "discount_type": str(po.get("discount_type", "custom_price")).strip() or "custom_price",
                "discount_value": dval,
                "first_time_only": bool(po.get("first_time_only", True)),
                "promo_code": str(po.get("promo_code", "")).strip().upper(),
                "expires_at": str(po.get("expires_at", "")).strip()
            }

        saved_ok = payment_manager._save_site_settings(st)
        if not saved_ok:
            return jsonify({"success": False, "message": "Failed to sync settings to Cloud Database (check FIREBASE_DB_URL)."}), 500

        # 5. Optional Master Admin Passcode Change
        new_pass = (data.get("new_admin_passcode") or "").strip()
        pass_msg = ""
        if new_pass and len(new_pass) >= 4:
            cdata = client_manager.load_clients_data()
            cdata.setdefault("admin", {})["passcode"] = new_pass
            client_manager.save_clients_data(cdata)
            pass_msg = " Admin passcode also updated!"

        cloud_ok = payment_manager.has_cloud_db()
        if os.environ.get("VERCEL") and not cloud_ok:
            return jsonify({
                "success": True,
                "cloud_synced": False,
                "message": f"Saved temporarily, but FIREBASE_DB_URL is not set on Vercel so changes won't persist across reloads!{pass_msg}"
            })

        return jsonify({
            "success": True,
            "cloud_synced": cloud_ok,
            "message": f"All Super Admin settings saved successfully!{pass_msg}"
        })

    # GET current full settings
    resp = jsonify({
        "success": True,
        "cloud_synced": payment_manager.has_cloud_db(),
        "is_vercel": bool(os.environ.get("VERCEL")),
        "packages": payment_manager.get_live_packages(),
        "promo_offer": payment_manager.get_live_offer(),
        "bkash_number": st.get("bkash_number", "01820575753"),
        "nagad_number": st.get("nagad_number", "01820575753"),
        "binance_pay_id": st.get("binance_pay_id", ""),
        "support_whatsapp": st.get("support_whatsapp", "01820575753"),
        "bkash_enabled": bool(st.get("bkash_enabled", True)),
        "nagad_enabled": bool(st.get("nagad_enabled", True)),
        "free_trial_credits": int(st.get("free_trial_credits", 50)),
        "free_batch_limit": int(st.get("free_batch_limit", 25)),
        "referral_inviter_bonus": int(st.get("referral_inviter_bonus", 100)),
        "referral_friend_bonus": int(st.get("referral_friend_bonus", 50)),
        "referral_commission_pct": int(st.get("referral_commission_pct", 20)),
        "lock_sales_nav": bool(st.get("lock_sales_nav", False)),
        "lock_verifier": bool(st.get("lock_verifier", False)),
        "lock_outreach": bool(st.get("lock_outreach", False)),
        "announcement_text": st.get("announcement_text", ""),
        "smtp_email": st.get("smtp_email", "support.leadzio@gmail.com"),
        "smtp_app_password_set": bool(st.get("smtp_app_password") or os.environ.get("SMTP_APP_PASSWORD"))
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


# ── Enterprise Admin Panel APIs (Phase 1, 2 & 3) ──
@app.route("/api/track/visit", methods=["POST"])
def track_site_visit():
    import admin_enterprise
    data = request.json or {}
    event = (data.get("event") or "visit").strip()
    utm_campaign = (data.get("utm_campaign") or "").strip()
    ent = admin_enterprise.load_enterprise_data()
    ev = ent.setdefault("site_events", {"visitors": 0, "landing_views": 0, "pricing_views": 0, "checkout_views": 0})
    if event == "visit":
        ev["visitors"] = int(ev.get("visitors", 0)) + 1
        ev["landing_views"] = int(ev.get("landing_views", 0)) + 1
    elif event == "pricing":
        ev["pricing_views"] = int(ev.get("pricing_views", 0)) + 1
    elif event == "checkout":
        ev["checkout_views"] = int(ev.get("checkout_views", 0)) + 1
    if utm_campaign:
        for c in ent.get("campaigns", []):
            if c.get("utm_campaign") == utm_campaign or c.get("name") == utm_campaign:
                c["clicks"] = int(c.get("clicks", 0)) + 1
    admin_enterprise.save_enterprise_data(ent)
    return jsonify({"success": True})


@app.route("/api/admin/enterprise/overview", methods=["GET"])
def admin_enterprise_overview():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    import admin_enterprise
    clients_data = client_manager.load_clients_data(force_refresh=True)
    payments = payment_manager.load_payments()
    outreach_logs = load_logs()
    saved_cnt = len(storage_mgr.load_history() or []) if hasattr(storage_mgr, "load_history") else 0
    audits = cloud_store.read_json("leadzio_audits", AUDIT_FILE, default={}, force_refresh=True) or {}
    overview = admin_enterprise.compute_business_overview(
        clients_data, payments, outreach_logs,
        saved_leads_count=saved_cnt,
        audit_reports_count=len(audits)
    )
    ent = admin_enterprise.load_enterprise_data()
    recs = admin_enterprise.get_growth_recommendations(overview)
    return jsonify({
        "success": True,
        "overview": overview,
        "recommendations": recs,
        "enterprise": ent
    })


@app.route("/api/admin/enterprise/customer/<target_cid>/timeline", methods=["GET"])
def admin_customer_timeline(target_cid):
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    import admin_enterprise
    clients_data = client_manager.load_clients_data(force_refresh=True)
    payments = payment_manager.load_payments()
    cl = next((c for c in clients_data.get("clients", []) if c.get("id") == target_cid), None)
    if not cl:
        return jsonify({"success": False, "message": "Customer not found"}), 404
    timeline = admin_enterprise.build_customer_timeline(cl, clients_data, payments)
    cust_orders = [p for p in payments if p.get("client_id") == target_cid and p.get("status") == "approved"]
    return jsonify({
        "success": True,
        "customer": cl,
        "timeline": timeline,
        "orders": cust_orders,
        "total_spent": sum(float(o.get("amount_bdt", 0) or 0) for o in cust_orders)
    })


@app.route("/api/admin/enterprise/customer/<target_cid>/action", methods=["POST"])
def admin_customer_action(target_cid):
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    import admin_enterprise
    data = request.json or {}
    action = (data.get("action") or "").strip()
    note = (data.get("note") or "").strip()
    clients_data = client_manager.load_clients_data(force_refresh=True)
    cl = next((c for c in clients_data.get("clients", []) if c.get("id") == target_cid), None)
    if not cl:
        return jsonify({"success": False, "message": "Customer not found"}), 404

    if action == "suspend":
        cl["status"] = "suspended"
        client_manager.save_clients_data(clients_data)
        admin_enterprise.record_admin_audit("Super Admin", "Suspend Account", target_cid, note or cl.get("email", ""))
        return jsonify({"success": True, "message": "Account suspended."})
    elif action == "restore":
        cl["status"] = "active"
        client_manager.save_clients_data(clients_data)
        admin_enterprise.record_admin_audit("Super Admin", "Restore Account", target_cid, note or cl.get("email", ""))
        return jsonify({"success": True, "message": "Account restored."})
    elif action == "edit":
        if data.get("name"): cl["name"] = data["name"].strip()
        if data.get("company"): cl["company"] = data["company"].strip()
        if data.get("country"): cl["country"] = data["country"].strip()
        client_manager.save_clients_data(clients_data)
        admin_enterprise.record_admin_audit("Super Admin", "Edit Profile", target_cid, cl.get("email", ""))
        return jsonify({"success": True, "message": "Customer profile updated."})
    elif action == "delete":
        clients_data["clients"] = [c for c in clients_data.get("clients", []) if c.get("id") != target_cid]
        client_manager.save_clients_data(clients_data)
        admin_enterprise.record_admin_audit("Super Admin", "Delete Account", target_cid, cl.get("email", ""))
        return jsonify({"success": True, "message": "Customer deleted."})
    elif action == "notify":
        try:
            import email_notifier
            subj = data.get("subject") or "Important Update from Leadzio AI"
            body = data.get("message") or "We added a quick update to your Leadzio AI account."
            html = email_notifier._render_html_shell("ACCOUNT NOTICE", subj, f"<p>{body}</p>", "Open Leadzio", "https://leadzio.vercel.app", cl.get("email", ""))
            email_notifier._send_email(cl.get("email", ""), subj, html)
            admin_enterprise.record_admin_audit("Super Admin", "Send Notification", target_cid, subj)
            return jsonify({"success": True, "message": f"Notification sent to {cl.get('email')}"})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500
    return jsonify({"success": False, "message": "Unsupported action"}), 400


@app.route("/api/admin/enterprise/store", methods=["GET", "POST"])
def admin_enterprise_store_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    import admin_enterprise
    ent = admin_enterprise.load_enterprise_data()
    if request.method == "GET":
        return jsonify({"success": True, "enterprise": ent})
    data = request.json or {}
    bucket = (data.get("bucket") or "").strip()
    item = data.get("item")
    op = (data.get("op") or "add").strip()
    if bucket not in ("campaigns", "ads", "sales_team", "expenses", "tickets", "email_campaigns", "ab_tests", "admin_roles"):
        return jsonify({"success": False, "message": "Invalid bucket"}), 400
    if op == "add" and isinstance(item, dict):
        item.setdefault("id", str(uuid.uuid4())[:8])
        item.setdefault("created_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        ent.setdefault(bucket, []).insert(0, item)
        admin_enterprise.save_enterprise_data(ent)
        admin_enterprise.record_admin_audit("Super Admin", f"Add {bucket}", item["id"], item.get("name") or item.get("title") or "")
    elif op == "delete" and data.get("id"):
        ent[bucket] = [x for x in ent.get(bucket, []) if x.get("id") != data.get("id")]
        admin_enterprise.save_enterprise_data(ent)
        admin_enterprise.record_admin_audit("Super Admin", f"Delete {bucket}", data.get("id"), "")
    return jsonify({"success": True, "enterprise": ent})

@app.route("/api/admin/settings/test-email", methods=["POST"])
def admin_test_email_route():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    data = request.json or {}
    to_email = (data.get("to_email") or "support.leadzio@gmail.com").strip()
    import email_notifier
    html = email_notifier._render_html_shell(
        badge_text="SMTP VERIFIED",
        headline="Leadzio Email System Is Working!",
        body_html="<p>Your Gmail SMTP notification system is connected. New signups and plan activations will automatically receive branded HTML emails.</p>",
        cta_text="Open Leadzio"
    )
    ok, msg = email_notifier.send_html_email(to_email, "Leadzio AI — Test Email Successful!", html, async_send=False)
    return jsonify({"success": ok, "message": msg})

@app.route("/unsubscribe", methods=["GET", "POST"])
def unsubscribe_page():
    import email_notifier
    email = (request.args.get("email") or request.form.get("email") or "").strip().lower()
    token = (request.args.get("token") or request.form.get("token") or "").strip()
    action = (request.args.get("action") or request.form.get("action") or "unsubscribe").strip()

    # Support RFC 8058 One-Click POST as well as GET link clicks
    if request.method == "POST" and email:
        if token and not email_notifier.verify_unsub_token(email, token):
            return "Invalid unsubscribe token.", 403
        if action == "resubscribe":
            email_notifier.resubscribe_email(email)
        else:
            email_notifier.unsubscribe_email(email)
        return "Unsubscribed successfully.", 200

    status_msg = "Enter your email below to unsubscribe from Leadzio AI notifications."
    done = False
    if email and token and email_notifier.verify_unsub_token(email, token):
        if action == "resubscribe":
            email_notifier.resubscribe_email(email)
            status_msg = f"<strong>{email}</strong> has been re-subscribed to Leadzio AI emails."
        else:
            email_notifier.unsubscribe_email(email)
            status_msg = f"<strong>{email}</strong> has been unsubscribed from Leadzio AI email notifications."
            done = True

    resub_link = f"/unsubscribe?email={email}&token={token}&action=resubscribe" if (email and token and done) else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"><title>Email Preferences — Leadzio AI</title></head>
<body style="margin:0;min-height:100vh;background:#050810;color:#E2E8F0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;display:flex;align-items:center;justify-content:center;padding:24px;">
  <div style="max-width:460px;width:100%;background:#0B111E;border:1px solid #1E293B;border-radius:20px;padding:32px;text-align:center;">
    <div style="font-size:20px;font-weight:900;color:#fff;margin-bottom:12px;">LEAD<span style="color:#10B981;">ZIO</span></div>
    <h1 style="font-size:20px;margin:0 0 12px 0;color:#fff;">Email Notification Preferences</h1>
    <p style="font-size:14px;color:#94A3B8;line-height:1.6;margin:0 0 24px 0;">{status_msg}</p>
    {f'<a href="{resub_link}" style="display:inline-block;padding:10px 20px;border-radius:10px;background:#1E293B;color:#E2E8F0;text-decoration:none;font-size:13px;font-weight:700;margin-right:8px;">Resubscribe</a>' if resub_link else ''}
    <a href="/" style="display:inline-block;padding:10px 22px;border-radius:10px;background:linear-gradient(90deg,#10B981,#06B6D4);color:#04080F;text-decoration:none;font-size:13px;font-weight:900;">Back to Leadzio</a>
  </div>
</body></html>""", 200

@app.route("/api/audit/create", methods=["POST"])
def create_shareable_audit():
    import uuid as _uuid
    import cloud_store
    data = request.json or {}
    biz_name = (data.get("name") or data.get("company") or "Business").strip()
    domain = (data.get("domain") or "").strip()
    location = (data.get("location") or "").strip()
    techs = data.get("technologies") or []
    tech_names = [t.get("name", str(t)) if isinstance(t, dict) else str(t) for t in techs]
    has_pixel = any("pixel" in t.lower() or "meta" in t.lower() or "facebook" in t.lower() for t in tech_names)
    has_ga = any("analytics" in t.lower() or "tag manager" in t.lower() for t in tech_names)
    has_ssl = str(data.get("website") or "").startswith("https://") or bool(domain)
    has_wa = bool(data.get("whatsapp_url") or data.get("verified_whatsapp"))

    score = 45
    if has_ssl: score += 20
    if has_pixel: score += 15
    if has_ga: score += 12
    if has_wa: score += 8
    score = min(98, score)

    audit_id = _uuid.uuid4().hex[:10]
    audits_path = cloud_store.resolve_local_path(os.path.join("data", "audits.json"))
    audits = cloud_store.read_json("leadzio_audits", audits_path, default={}, force_refresh=True)
    if not isinstance(audits, dict):
        audits = {}

    audit_rec = {
        "id": audit_id,
        "name": biz_name,
        "domain": domain,
        "location": location,
        "score": score,
        "has_ssl": has_ssl,
        "has_pixel": has_pixel,
        "has_ga": has_ga,
        "has_wa": has_wa,
        "tech_names": tech_names[:6],
        "buying_reason": data.get("buying_reason") or "",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M")
    }
    audits[audit_id] = audit_rec
    cloud_store.write_json("leadzio_audits", audits_path, audits)
    import urllib.parse as _up
    encoded_d = base64.urlsafe_b64encode(json.dumps(audit_rec).encode("utf-8")).decode("ascii")
    return jsonify({
        "success": True,
        "audit_id": audit_id,
        "share_url": f"{request.host_url.rstrip('/')}/audit/{audit_id}?d={_up.quote(encoded_d)}",
        "score": score
    })


@app.route("/audit/<audit_id>", methods=["GET"])
def view_shareable_audit(audit_id):
    import cloud_store
    audits_path = cloud_store.resolve_local_path(os.path.join("data", "audits.json"))
    audits = cloud_store.read_json("leadzio_audits", audits_path, default={}, force_refresh=True)
    rec = audits.get(audit_id) if isinstance(audits, dict) else None
    if not rec:
        d_param = (request.args.get("d") or "").strip()
        if d_param:
            try:
                pad = "=" * ((4 - len(d_param) % 4) % 4)
                rec = json.loads(base64.urlsafe_b64decode(d_param + pad).decode("utf-8"))
            except Exception:
                rec = None
    if not rec:
        return "<h2 style='font-family:sans-serif;text-align:center;margin-top:60px;'>Audit Report Not Found</h2>", 404

    import html as _html
    biz_name = _html.escape(str(rec.get("name") or "Business"))
    domain = _html.escape(str(rec.get("domain") or ""))
    location = _html.escape(str(rec.get("location") or "Local Business"))
    created_at = _html.escape(str(rec.get("created_at") or ""))
    buying_reason = _html.escape(str(rec.get("buying_reason") or "Installing conversion tracking pixels and instant WhatsApp lead capture can recover high-intent visitors who leave without booking."))
    techs = rec.get("tech_names") or []

    has_ssl = bool(rec.get("has_ssl"))
    has_pixel = bool(rec.get("has_pixel"))
    has_ga = bool(rec.get("has_ga"))
    has_wa = bool(rec.get("has_wa"))
    gaps_count = sum(1 for x in (has_ssl, has_pixel, has_ga, has_wa) if not x)
    est_uplift = "+35%–45%" if gaps_count >= 3 else ("+20%–30%" if gaps_count >= 1 else "+10%–15%")

    score = int(rec.get("score", 60) or 60)
    score_col = "#34D399" if score >= 80 else ("#FBBF24" if score >= 60 else "#FB7185")
    grade_lbl = "Strong Foundation" if score >= 80 else ("Needs Optimization" if score >= 60 else "High Revenue Leak")
    dash_offset = round(339.29 * (1.0 - max(0, min(100, score)) / 100.0), 1)

    def diag_card(title, ok, ok_lbl, bad_lbl, impact_ok, impact_bad, priority):
        if ok:
            pill = f"<span style='background:rgba(16,185,129,0.16);color:#34D399;border:1px solid rgba(16,185,129,0.4);padding:4px 10px;border-radius:999px;font-size:11px;font-weight:800;'>&#10003; {ok_lbl}</span>"
            desc = impact_ok
            pri = "<span style='color:#34D399;font-size:11px;font-weight:700;'>Passed</span>"
        else:
            pill = f"<span style='background:rgba(251,113,133,0.15);color:#FB7185;border:1px solid rgba(251,113,133,0.4);padding:4px 10px;border-radius:999px;font-size:11px;font-weight:800;'>&#10005; {bad_lbl}</span>"
            desc = impact_bad
            pri = f"<span style='color:#FBBF24;font-size:11px;font-weight:700;'>Priority: {priority}</span>"
        return f"""
        <div style="background:#0F172A;border:1px solid #1E293B;border-radius:16px;padding:18px;display:flex;flex-direction:column;justify-content:space-between;gap:10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <span style="font-size:14px;font-weight:800;color:#F8FAFC;">{title}</span>
            {pill}
          </div>
          <div style="font-size:12.5px;line-height:1.55;color:#94A3B8;">{desc}</div>
          <div style="border-top:1px solid #1E293B;padding-top:8px;display:flex;justify-content:space-between;align-items:center;">
            {pri}
            <span style="font-size:11px;color:#64748B;">Conversion Impact</span>
          </div>
        </div>"""

    tech_pills_html = "".join(
        f"<span style='background:#1E293B;color:#CBD5E1;padding:4px 10px;border-radius:8px;font-size:11px;font-weight:700;'>{_html.escape(str(t))}</span>"
        for t in techs
    ) or "<span style='color:#64748B;font-size:12px;'>No major marketing tags detected</span>"

    domain_link = f"<a href='https://{domain}' target='_blank' style='color:#38BDF8;text-decoration:none;'>{domain}</a>" if domain else "Website"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1.0">
  <title>Growth &amp; Conversion Audit — {biz_name}</title>
  <style>
    @media print {{
      body {{ background:#ffffff !important; color:#0f172a !important; padding:0 !important; }}
      .no-print {{ display:none !important; }}
      .report-shell {{ box-shadow:none !important; border:1px solid #cbd5e1 !important; }}
    }}
  </style>
</head>
<body style="margin:0;background:radial-gradient(circle at top right,rgba(16,185,129,0.12),transparent 40%),#04080F;color:#E2E8F0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;padding:36px 16px;">
  <div class="report-shell" style="max-width:860px;margin:0 auto;background:#0B111E;border:1px solid #1E293B;border-radius:24px;padding:36px;box-shadow:0 30px 70px rgba(0,0,0,0.6);">

    <!-- Header -->
    <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #1E293B;padding-bottom:24px;margin-bottom:24px;flex-wrap:wrap;gap:18px;">
      <div>
        <div style="display:inline-flex;align-items:center;gap:8px;background:rgba(16,185,129,0.12);border:1px solid rgba(16,185,129,0.35);padding:5px 12px;border-radius:999px;font-size:11px;font-family:monospace;color:#34D399;font-weight:800;letter-spacing:0.8px;">
          DIGITAL GROWTH &amp; CONVERSION AUDIT
        </div>
        <h1 style="margin:10px 0 4px 0;font-size:28px;font-weight:900;color:#FFFFFF;letter-spacing:-0.5px;">{biz_name}</h1>
        <div style="font-size:13px;color:#94A3B8;">{domain_link} &bull; {location} &bull; Audited {created_at}</div>
      </div>

      <!-- Circular SVG Gauge -->
      <div style="display:flex;align-items:center;gap:14px;background:#0F172A;border:1px solid #1E293B;border-radius:18px;padding:12px 18px;">
        <div style="position:relative;width:88px;height:88px;display:flex;align-items:center;justify-content:center;">
          <svg width="88" height="88" viewBox="0 0 120 120" style="transform:rotate(-90deg);">
            <circle cx="60" cy="60" r="54" stroke="#1E293B" stroke-width="10" fill="none"/>
            <circle cx="60" cy="60" r="54" stroke="{score_col}" stroke-width="10" fill="none" stroke-linecap="round" stroke-dasharray="339.29" stroke-dashoffset="{dash_offset}"/>
          </svg>
          <div style="position:absolute;text-align:center;">
            <div style="font-size:22px;font-weight:900;color:{score_col};font-family:monospace;line-height:1;">{score}</div>
            <div style="font-size:9px;color:#94A3B8;font-weight:700;">/ 100</div>
          </div>
        </div>
        <div>
          <div style="font-size:11px;text-transform:uppercase;color:#64748B;font-weight:800;letter-spacing:0.6px;">Overall Health</div>
          <div style="font-size:15px;font-weight:800;color:{score_col};margin-top:2px;">{grade_lbl}</div>
        </div>
      </div>
    </div>

    <!-- 3-KPI Summary Strip -->
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:24px;">
      <div style="background:#0F172A;border:1px solid #1E293B;border-radius:14px;padding:16px;">
        <div style="font-size:11px;color:#94A3B8;text-transform:uppercase;font-weight:700;">Conversion Readiness</div>
        <div style="font-size:24px;font-weight:900;color:#FFFFFF;margin-top:4px;font-family:monospace;">{score}%</div>
      </div>
      <div style="background:#0F172A;border:1px solid #1E293B;border-radius:14px;padding:16px;">
        <div style="font-size:11px;color:#94A3B8;text-transform:uppercase;font-weight:700;">Critical Gaps Found</div>
        <div style="font-size:24px;font-weight:900;color:#FB7185;margin-top:4px;font-family:monospace;">{gaps_count} Issues</div>
      </div>
      <div style="background:#0F172A;border:1px solid #1E293B;border-radius:14px;padding:16px;">
        <div style="font-size:11px;color:#94A3B8;text-transform:uppercase;font-weight:700;">Est. Lead Uplift</div>
        <div style="font-size:24px;font-weight:900;color:#34D399;margin-top:4px;font-family:monospace;">{est_uplift}</div>
      </div>
    </div>

    <!-- 4-Point Technical & Marketing Diagnostics -->
    <div style="font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:1px;color:#94A3B8;margin-bottom:12px;">Technical &amp; Funnel Diagnostics</div>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;margin-bottom:24px;">
      {diag_card("SSL &amp; Browser Trust", has_ssl, "HTTPS Active", "No SSL", "Your site loads securely and avoids Chrome 'Not Secure' warnings.", "Visitors see security warnings, hurting trust and Google rankings.", "High")}
      {diag_card("Meta Retargeting Pixel", has_pixel, "Pixel Installed", "Pixel Missing", "You can retarget website visitors on Facebook &amp; Instagram ads.", "You are losing 95%+ of visitors with no way to retarget them on Meta.", "Critical")}
      {diag_card("Google Analytics / GA4", has_ga, "Tracking Active", "Not Found", "Traffic sources and conversion events are measurable.", "You cannot measure which channels or keywords actually bring bookings.", "High")}
      {diag_card("Instant WhatsApp Capture", has_wa, "Direct Chat Linked", "Not Linked", "Mobile visitors can message your team in 1 tap.", "High-intent mobile leads bounce when forced to fill out slow forms.", "Medium")}
    </div>

    <!-- Executive Opportunity + Action Plan -->
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;margin-bottom:24px;">
      <div style="background:rgba(245,158,11,0.08);border:1px solid rgba(245,158,11,0.3);border-radius:16px;padding:20px;">
        <div style="font-size:12px;font-weight:800;color:#FBBF24;margin-bottom:8px;text-transform:uppercase;">Key Revenue Opportunity</div>
        <p style="margin:0;font-size:13.5px;line-height:1.65;color:#E2E8F0;">{buying_reason}</p>
        <div style="margin-top:14px;font-size:11px;font-weight:700;color:#94A3B8;margin-bottom:6px;">DETECTED STACK:</div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;">{tech_pills_html}</div>
      </div>

      <div style="background:#0F172A;border:1px solid #1E293B;border-radius:16px;padding:20px;">
        <div style="font-size:12px;font-weight:800;color:#38BDF8;margin-bottom:10px;text-transform:uppercase;">Recommended 7-Day Fix Plan</div>
        <div style="font-size:13px;line-height:1.7;color:#CBD5E1;">
          <div><strong style="color:#34D399;">Step 1:</strong> Install Meta Pixel + GA4 conversion tracking tags.</div>
          <div><strong style="color:#34D399;">Step 2:</strong> Add a 1-tap WhatsApp / instant booking widget.</div>
          <div><strong style="color:#34D399;">Step 3:</strong> Launch a warm retargeting ad to recover lost visitors.</div>
        </div>
      </div>
    </div>

    <!-- Footer & Viral Leadzio Watermark -->
    <div class="no-print" style="display:flex;justify-content:space-between;align-items:center;border-top:1px solid #1E293B;padding-top:18px;flex-wrap:wrap;gap:12px;">
      <div style="font-size:12px;color:#94A3B8;">
        Generated free with <a href="https://leadzio.vercel.app" target="_blank" style="color:#34D399;font-weight:800;text-decoration:none;">Leadzio AI</a> &bull; Want to run audits like this?
      </div>
      <div style="display:flex;gap:10px;">
        <a href="https://leadzio.vercel.app" target="_blank" style="background:#1E293B;color:#E2E8F0;border:1px solid #334155;padding:9px 16px;border-radius:10px;font-size:12px;font-weight:700;text-decoration:none;">Run Free Audit</a>
        <button onclick="window.print()" style="background:linear-gradient(90deg,#10B981,#06B6D4);color:#04080F;border:none;padding:9px 18px;border-radius:10px;font-size:12px;font-weight:900;cursor:pointer;">Save / Print PDF</button>
      </div>
    </div>
  </div>
</body>
</html>""", 200


@app.route("/api/extension/save-lead", methods=["POST"])
def extension_save_lead():
    data = request.json or {}
    cid = get_request_client_id()
    if not cid:
        # Fallback: rehydrate by email if provided by extension on cold Vercel container
        ext_email = (request.headers.get("X-Client-Email") or data.get("client_email") or "").strip().lower()
        if ext_email and "@" in ext_email:
            cl, _, _, _ = client_manager.get_or_create_google_client(email=ext_email, name=ext_email.split("@")[0])
            cid = cl.get("id", "") if cl else ""
    if not cid:
        return jsonify({"success": False, "message": "Please paste your Leadzio API Key AND Account Email."}), 401
    lead_item = {
        "name": (data.get("name") or "Captured Business").strip(),
        "domain": (data.get("domain") or "").strip(),
        "email": (data.get("email") or "").strip(),
        "phone": (data.get("phone") or "").strip(),
        "address": (data.get("address") or data.get("location") or "").strip(),
        "location": (data.get("location") or "").strip(),
    }
    storage_mgr.save_gmaps_leads([lead_item], query="Chrome Extension", location=lead_item["location"], client_id=cid)
    return jsonify({"success": True, "message": f"Saved '{lead_item['name']}' to your Leadzio account!"})


@app.route("/api/admin/send-weekly-digest", methods=["POST"])
def admin_send_weekly_digest():
    cid = get_request_client_id()
    if cid not in ("admin", "superadmin", ""):
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    import email_notifier
    clients = client_manager.get_all_clients()
    sent_count = 0
    for c in clients:
        em = c.get("email")
        if em and c.get("status", "active") == "active" and not email_notifier.is_unsubscribed(em):
            leads_cnt = len(storage_mgr.get_history(client_id=c.get("id")))
            email_notifier.send_weekly_digest_email(em, name=c.get("name", "there"), total_leads=leads_cnt, credits_left=c.get("credits", 0))
            sent_count += 1
    return jsonify({"success": True, "message": f"Queued weekly digest emails for {sent_count} active users."})


@app.route("/api/extension/download", methods=["GET"])
def download_chrome_extension():
    import zipfile, io
    ext_dir = os.path.join(BASE_DIR, "Leadzio_Chrome_Extension")
    if not os.path.exists(ext_dir):
        return jsonify({"success": False, "message": "Extension folder not found."}), 404
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fname in os.listdir(ext_dir):
            fpath = os.path.join(ext_dir, fname)
            if os.path.isfile(fpath):
                zf.write(fpath, arcname=os.path.join("Leadzio_Chrome_Extension", fname))
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name="Leadzio_Chrome_Extension.zip", mimetype="application/zip")


@app.route("/health", methods=["GET"])
def health_check():
    return jsonify({"status": "ok", "service": "Leadzio AI", "timestamp": datetime.now().isoformat()}), 200

@app.route("/favicon.ico")
def favicon():
    return Response(b"", mimetype="image/x-icon", status=204)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5055))
    print(f"[+] Leadzio AI running at http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
