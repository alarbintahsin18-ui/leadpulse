import os
import csv
import json
import openpyxl
from datetime import datetime
import cloud_store

COLUMNS = [
    "search_query",
    "search_type",
    "company_name",
    "domain",
    "first_name",
    "last_name",
    "contact_name",
    "contact_title",
    "email",
    "all_emails",
    "phone",
    "all_phones",
    "linkedin_url",
    "facebook_url",
    "twitter_url",
    "instagram_url",
    "date_extracted"
]

class HunterStorageManager:
    def __init__(self, data_dir=None):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.data_dir = "/tmp/leadzio_exports" if os.environ.get("VERCEL") else (data_dir or base_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.xlsx_path = os.path.join(self.data_dir, "TS_Hunter_Extracted_Leads.xlsx")
        self.backup_xlsx_path = os.path.join(self.data_dir, "TS_Hunter_Extracted_Leads_backup.xlsx")
        self.csv_path = os.path.join(self.data_dir, "TS_Hunter_Extracted_Leads.csv")
        self.json_path = cloud_store.resolve_local_path(os.path.join("data", "leads_history.json"))
        self.ensure_files()

    def _load_json_records(self):
        data = cloud_store.read_json("leadzio_leads_history", self.json_path, default=[], force_refresh=True)
        return data if isinstance(data, list) else []

    def _save_json_records(self, records):
        clean = (records if isinstance(records, list) else [])[:1000]
        cloud_store.write_json("leadzio_leads_history", self.json_path, clean)

    def _append_json_records(self, new_records):
        if not new_records:
            return
        existing = self._load_json_records()
        combined = new_records + existing
        self._save_json_records(combined)

    def safe_save(self, wb):
        try:
            wb.save(self.xlsx_path)
            self._sync_csv(wb)
            return True
        except PermissionError:
            print(f"[!] Warning: {self.xlsx_path} is open in Excel. Saving to backup.")
            try:
                wb.save(self.backup_xlsx_path)
                return True
            except Exception as e:
                print(f"[!] Backup save failed: {e}")
                return False
        except Exception as e:
            print(f"[!] Save failed: {e}")
            return False

    def ensure_files(self):
        if not os.path.exists(self.xlsx_path):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Hunter_Leads"
            ws.append(COLUMNS)
            self.safe_save(wb)

    def save_lead(self, lead_data, query="", query_type="", client_id=""):
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        all_em_str = ", ".join(lead_data.get("all_emails", []))
        all_ph_str = ", ".join(lead_data.get("all_phones", []))
        primary_phone = lead_data.get("phone") or (lead_data.get("all_phones", [""])[0] if lead_data.get("all_phones") else "")

        rec = {
            "client_id": client_id or "",
            "search_query": query,
            "search_type": query_type,
            "company_name": lead_data.get("company_name") or lead_data.get("name", ""),
            "domain": lead_data.get("domain", ""),
            "first_name": lead_data.get("first_name", ""),
            "last_name": lead_data.get("last_name", ""),
            "contact_name": lead_data.get("contact_name", ""),
            "contact_title": lead_data.get("contact_title", ""),
            "email": lead_data.get("email", ""),
            "all_emails": all_em_str,
            "phone": primary_phone,
            "all_phones": all_ph_str,
            "location": lead_data.get("location") or lead_data.get("address", ""),
            "linkedin_url": lead_data.get("linkedin_url") or lead_data.get("linkedin_search_url", ""),
            "facebook_url": lead_data.get("facebook_url", ""),
            "twitter_url": lead_data.get("twitter_url", ""),
            "instagram_url": lead_data.get("instagram_url", ""),
            "date_extracted": now_str
        }
        self._append_json_records([rec])

        self.ensure_files()
        try:
            wb = openpyxl.load_workbook(self.xlsx_path)
        except Exception:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Hunter_Leads"
            ws.append(COLUMNS)

        ws = wb.active
        ws.append([rec.get(c, "") for c in COLUMNS])
        self.safe_save(wb)

    def save_gmaps_leads(self, leads, query="", location="", client_id=""):
        if not leads:
            return
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        q_label = f"{query} ({location})".strip(" ()")
        json_batch = []
        for b in leads:
            all_em = b.get("all_emails") or ([b.get("email")] if b.get("email") else [])
            ph = b.get("phone", "")
            socials = b.get("social_links") or {}
            json_batch.append({
                "client_id": client_id or "",
                "search_query": q_label,
                "search_type": "gmaps",
                "company_name": b.get("name", ""),
                "domain": b.get("domain", ""),
                "first_name": "",
                "last_name": "",
                "contact_name": b.get("contact_name", ""),
                "contact_title": b.get("contact_title", ""),
                "email": b.get("email", ""),
                "all_emails": ", ".join([e for e in all_em if e]),
                "phone": ph,
                "all_phones": ph,
                "location": b.get("address") or b.get("location") or location,
                "linkedin_url": socials.get("linkedin") or b.get("linkedin_search_url", ""),
                "facebook_url": socials.get("facebook", ""),
                "twitter_url": socials.get("twitter", ""),
                "instagram_url": socials.get("instagram", ""),
                "date_extracted": now_str
            })
        self._append_json_records(json_batch)
        self._append_rows_to_excel(json_batch)

    def save_linkedin_leads(self, leads, query="", client_id=""):
        if not leads:
            return
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        json_batch = []
        for p in leads:
            em = p.get("guessed_email") or p.get("email", "")
            json_batch.append({
                "client_id": client_id or "",
                "search_query": query,
                "search_type": "sales_nav",
                "company_name": p.get("company", ""),
                "domain": p.get("domain", ""),
                "first_name": "",
                "last_name": "",
                "contact_name": p.get("name", ""),
                "contact_title": p.get("title", ""),
                "email": em,
                "all_emails": em,
                "phone": p.get("phone", ""),
                "all_phones": p.get("phone", ""),
                "location": p.get("location", ""),
                "linkedin_url": p.get("linkedin_url", ""),
                "facebook_url": "",
                "twitter_url": "",
                "instagram_url": "",
                "date_extracted": now_str
            })
        self._append_json_records(json_batch)
        self._append_rows_to_excel(json_batch)

    def _append_rows_to_excel(self, records):
        self.ensure_files()
        try:
            wb = openpyxl.load_workbook(self.xlsx_path)
        except Exception:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Hunter_Leads"
            ws.append(COLUMNS)
        ws = wb.active
        for rec in records:
            ws.append([rec.get(c, "") for c in COLUMNS])
        self.safe_save(wb)

    def save_bulk_leads(self, results, client_id=""):
        """
        Saves a batch of results in a single open/save operation for performance.
        """
        if not results:
            return
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        json_batch = []
        for item in results:
            query = item.get("query", "")
            q_type = item.get("type", "")
            data = item.get("data", {})
            all_em_str = ", ".join(data.get("all_emails", []))
            all_ph_str = ", ".join(data.get("all_phones", []))
            json_batch.append({
                "client_id": client_id or "",
                "search_query": query,
                "search_type": q_type,
                "company_name": data.get("company_name", ""),
                "domain": data.get("domain", ""),
                "first_name": data.get("first_name", ""),
                "last_name": data.get("last_name", ""),
                "contact_name": data.get("contact_name", ""),
                "contact_title": data.get("contact_title", ""),
                "email": data.get("email", ""),
                "all_emails": all_em_str,
                "phone": data.get("all_phones", [""])[0] if data.get("all_phones") else "",
                "all_phones": all_ph_str,
                "location": data.get("address", ""),
                "linkedin_url": data.get("linkedin_url", ""),
                "facebook_url": data.get("facebook_url", ""),
                "twitter_url": data.get("twitter_url", ""),
                "instagram_url": data.get("instagram_url", ""),
                "date_extracted": now_str
            })
        self._append_json_records(json_batch)
        self._append_rows_to_excel(json_batch)

    def clear_history(self):
        """
        Resets cloud JSON history, Excel, and CSV history files.
        """
        self._save_json_records([])
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Hunter_Leads"
        ws.append(COLUMNS)
        self.safe_save(wb)
        return True

    def get_history(self, client_id=None):
        records = self._load_json_records()
        if records:
            if client_id and client_id not in ("admin", "superadmin"):
                filtered = [r for r in records if r.get("client_id") == client_id]
                return filtered
            return records

        self.ensure_files()
        target = self.xlsx_path if os.path.exists(self.xlsx_path) else self.backup_xlsx_path
        if not os.path.exists(target):
            return []
        try:
            wb = openpyxl.load_workbook(target, data_only=True)
            ws = wb.active
            headers = [c.value for c in ws[1]]
            excel_recs = []
            for r in range(2, ws.max_row + 1):
                row_dict = {}
                for idx, h in enumerate(headers, start=1):
                    row_dict[h] = ws.cell(row=r, column=idx).value or ""
                if any(row_dict.values()):
                    excel_recs.append(row_dict)
            return list(reversed(excel_recs))
        except Exception as e:
            print(f"[!] History read warning: {e}")
            return []

    def _sync_csv(self, wb):
        try:
            ws = wb.active
            with open(self.csv_path, mode="w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                for r in ws.iter_rows(values_only=True):
                    writer.writerow([cell if cell is not None else "" for cell in r])
        except Exception:
            pass

