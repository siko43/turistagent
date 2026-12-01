"""Shared helpers: env loading, ids.json storage and small HTTP wrappers."""
import json
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).parent
IDS_FILE = ROOT / "ids.json"

load_dotenv(ROOT / ".env")

CAL_BASE = "https://api.cal.com/v2"
EL_BASE = "https://api.elevenlabs.io/v1"

# Cal.com v2 requires a version header per endpoint group (see API docs).
CAL_VERSION_EVENT_TYPES = "2026-06-12"
CAL_VERSION_SLOTS = "2024-09-04"
CAL_VERSION_BOOKINGS = "2026-02-25"


def env(name):
    value = os.getenv(name, "").strip()
    if not value:
        sys.exit(f"Missing {name} in .env (see .env.example)")
    return value


def load_ids():
    return json.loads(IDS_FILE.read_text(encoding="utf-8")) if IDS_FILE.exists() else {}


def save_ids(ids):
    IDS_FILE.write_text(json.dumps(ids, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def check(resp):
    if not resp.ok:
        sys.exit(f"{resp.request.method} {resp.url} -> {resp.status_code}\n{resp.text[:2000]}")
    return resp.json() if resp.content else {}


def cal(method, path, version, **kwargs):
    headers = {"Authorization": f"Bearer {env('CALCOM_API_KEY')}", "cal-api-version": version}
    return check(requests.request(method, CAL_BASE + path, headers=headers, timeout=30, **kwargs))


ELKS_BASE = "https://api.46elks.com/a1"


def elks(method, path, **kwargs):
    """46elks API: HTTP basic auth, form-encoded bodies."""
    auth = (env("ELKS_API_USERNAME"), env("ELKS_API_PASSWORD"))
    return check(requests.request(method, ELKS_BASE + path, auth=auth, timeout=30, **kwargs))


def el(method, path, **kwargs):
    headers = {"xi-api-key": env("ELEVENLABS_API_KEY")}
    return check(requests.request(method, EL_BASE + path, headers=headers, timeout=300, **kwargs))
