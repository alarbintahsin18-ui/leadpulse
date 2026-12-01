# -*- coding: utf-8 -*-
"""
Shared Cloud + Local JSON Persistence Helper for Leadzio AI.
Uses Firebase Realtime Database REST API when FIREBASE_DB_URL is set
(required for permanent persistence on Vercel serverless), with fast
in-memory caching and automatic local/tmp JSON fallback.
"""

import os
import json
import time
import shutil
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IS_VERCEL = bool(os.environ.get("VERCEL"))

_CACHE = {}
_CACHE_TTL = 4.0


def get_firebase_db_url():
    return (os.environ.get("FIREBASE_DB_URL") or "").strip().rstrip("/")


def has_cloud_db():
    return bool(get_firebase_db_url())


def resolve_local_path(rel_path):
    """Returns /tmp/... on Vercel (with seed copy from repo) or local path."""
    repo_path = os.path.join(BASE_DIR, rel_path)
    if not IS_VERCEL:
        return repo_path
    tmp_path = os.path.join("/tmp", "leadzio_data", rel_path)
    if not os.path.exists(tmp_path) and os.path.exists(repo_path):
        try:
            os.makedirs(os.path.dirname(tmp_path), exist_ok=True)
            shutil.copy2(repo_path, tmp_path)
        except Exception:
            pass
    return tmp_path


def read_json(node_key, local_path, default=None, force_refresh=False):
    """Reads JSON from Firebase RTDB (if configured) or local_path."""
    db_url = get_firebase_db_url()
    if db_url:
        now = time.time()
        cached = _CACHE.get(node_key)
        if not force_refresh and cached and (now - cached["ts"] < _CACHE_TTL):
            return json.loads(json.dumps(cached["data"]))
        try:
            req = urllib.request.Request(f"{db_url}/{node_key}.json", method="GET")
            with urllib.request.urlopen(req, timeout=4) as resp:
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw) if raw else None
                if parsed is not None:
                    _CACHE[node_key] = {"data": parsed, "ts": now}
                    return json.loads(json.dumps(parsed))
        except Exception:
            pass

    if os.path.exists(local_path):
        try:
            with open(local_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return json.loads(json.dumps(default)) if default is not None else {}


def write_json(node_key, local_path, data):
    """Writes JSON atomically to local_path and syncs to Firebase RTDB if configured."""
    os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
    tmp_file = local_path + ".tmp"
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        if os.path.exists(local_path):
            try:
                os.remove(local_path)
            except Exception:
                pass
        os.rename(tmp_file, local_path)
    except Exception as e:
        print(f"[!] Local write error ({local_path}): {e}")

    db_url = get_firebase_db_url()
    if db_url:
        try:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                f"{db_url}/{node_key}.json",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="PUT"
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    _CACHE[node_key] = {"data": json.loads(json.dumps(data)), "ts": time.time()}
                    return True
        except Exception as e:
            print(f"[!] Firebase RTDB write error ({node_key}): {e}")
            return False
    return True
