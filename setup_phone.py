"""Connect a 46elks phone number to Saga through ElevenLabs SIP trunking.

    python setup_phone.py --dry-run   # show what would change, change nothing
    python setup_phone.py             # backup, import number in ElevenLabs, point 46elks voice_start at it
    python setup_phone.py --restore   # put the number's original voice_start back
    python setup_phone.py --direct    # skip the Worker and connect straight to Saga (no call limits)

With WORKER_URL in .env (setup_worker.py), voice_start points at the Worker, which applies the call limits and
then answers with the same SIP connect action. Without it, voice_start is the SIP connect action itself.

Safe to run again. The 46elks number's original settings are saved to phone_backup.json the first time only
(that file is git-ignored), so a later run never overwrites the backup with Saga's settings.

Docs used (read 2026-11-30):
- ElevenLabs SIP trunking + SIP reference: inbound INVITE to sip:<number>@sip.rtc.elevenlabs.io, user part must match
  the imported number exactly including "+"; allowed_addresses only works over TCP/TLS.
- 46elks voice-connect-sip: voice_start may be a JSON call action {"connect": "sip:..."}; default transport is UDP,
  so ;transport=tcp is set explicitly. elevenlabs.io is an allowed SIP trunk by default.
- 46elks ip-addresses: the IPs 46elks uses. ElevenLabs only accepts calls from these.
"""
import json
import os
import sys

from common import ROOT, el, elks, env, load_ids, save_ids

PHONE_NUMBER = env("ELKS_PHONE_NUMBER")  # kept in .env, not in the repo
LABEL = "Saga - 46elks"
ELEVENLABS_SIP_HOST = "sip.rtc.elevenlabs.io"  # global region; TCP 5060
SIP_URI = f"sip:{PHONE_NUMBER}@{ELEVENLABS_SIP_HOST}:5060;transport=tcp"
# All addresses on https://46elks.com/docs/ip-addresses (SIP servers and API/webhook servers).
ELKS_IPS = ["176.10.154.205/32", "85.24.146.136/32",
            "176.10.154.199/32", "85.24.146.132/32", "185.39.146.243/32", "2001:9b0:2:902::199/128"]
BACKUP = ROOT / "phone_backup.json"


def find_elks_number():
    numbers = elks("GET", "/numbers")["data"]
    matches = [n for n in numbers if n.get("number") == PHONE_NUMBER]
    if not matches:
        sys.exit(f"{PHONE_NUMBER} not found among the account's 46elks numbers")
    return elks("GET", f"/numbers/{matches[0]['id']}")


def backup(number):
    if BACKUP.exists():
        print(f"backup       {BACKUP.name} already exists, not overwritten")
        return json.loads(BACKUP.read_text(encoding="utf-8"))
    saved = dict(number)  # everything 46elks returns for the number
    BACKUP.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"backup       saved original settings to {BACKUP.name}")
    return saved


def trunk_body(agent_id):
    return {
        "label": LABEL,
        "agent_id": agent_id,
        "inbound_trunk_config": {"allowed_addresses": ELKS_IPS, "media_encryption": "allowed"},
    }


def ensure_elevenlabs_number(ids, dry_run):
    """Import the number as a SIP trunk number assigned to Saga, or update it if it is already imported."""
    existing = [p for p in el("GET", "/convai/phone-numbers") if p.get("phone_number") == PHONE_NUMBER]
    body = trunk_body(ids["agent_id"])
    if dry_run:
        state = f"update {existing[0]['phone_number_id']}" if existing else "import as new SIP trunk number"
        print(f"elevenlabs   would {state}: {json.dumps(body)}")
        return
    if existing:
        pid = existing[0]["phone_number_id"]
        el("PATCH", f"/convai/phone-numbers/{pid}", json=body)
        print(f"elevenlabs   updated {pid}")
    else:
        pid = el("POST", "/convai/phone-numbers",
                 json={"provider": "sip_trunk", "phone_number": PHONE_NUMBER, **body})["phone_number_id"]
        print(f"elevenlabs   imported {pid}")
    ids["phone_number_id"] = pid
    save_ids(ids)
    got = el("GET", f"/convai/phone-numbers/{pid}")
    print(f"             assigned agent: {(got.get('assigned_agent') or {}).get('agent_id')}, "
          f"allowed addresses: {len((got.get('inbound_trunk') or {}).get('allowed_addresses') or [])}")


def set_voice_start(number_id, value, dry_run, shown=None):
    if dry_run:
        print(f"46elks       would set voice_start = {shown or value}")
        return
    elks("POST", f"/numbers/{number_id}", data={"voice_start": value})
    got = elks("GET", f"/numbers/{number_id}").get("voice_start")
    print(f"46elks       voice_start is now {shown if got == value and shown else got}")


def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    number = find_elks_number()
    print(f"46elks       {number['number']} ({number['id']}), voice_start now: {number.get('voice_start')}")

    if "--restore" in args:
        if not BACKUP.exists():
            sys.exit("No phone_backup.json, nothing to restore")
        original = json.loads(BACKUP.read_text(encoding="utf-8"))
        # " " clears the field on 46elks, in case the number had no voice_start before.
        set_voice_start(number["id"], original.get("voice_start") or " ", dry_run)
        return

    ids = load_ids()
    if not ids.get("agent_id"):
        sys.exit("Run create_agent.py first")
    if dry_run:
        print(f"backup       would save to {BACKUP.name}" + (" (exists, kept)" if BACKUP.exists() else ""))
    else:
        backup(number)
    ensure_elevenlabs_number(ids, dry_run)
    if os.getenv("WORKER_URL") and "--direct" not in args:
        # The token in the path is a secret: never print the full URL.
        target = f"{os.getenv('WORKER_URL')}/voice/{env('WORKER_VOICE_TOKEN')}"
        set_voice_start(number["id"], target, dry_run, shown=f"{os.getenv('WORKER_URL')}/voice/<token>")
    else:
        set_voice_start(number["id"], json.dumps({"connect": SIP_URI}), dry_run)


if __name__ == "__main__":
    main()
