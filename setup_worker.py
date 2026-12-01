"""Deploy the Cloudflare Worker in worker/ (call limits + booking SMS).

    npx wrangler login           # once (run from worker/)
    python setup_worker.py       # tests, KV namespace, deploy, secrets, SMS length check
    python create_agent.py       # points create_booking and request_callback at the Worker
    python setup_phone.py        # points 46elks voice_start at the Worker

Safe to run again. Tokens and the hash salt are generated once and kept in .env (WORKER_VOICE_TOKEN,
WORKER_SMS_TOKEN, WORKER_HASH_SALT). The 46elks and Cal.com keys, tokens, salt and SIP address go to the Worker as secrets
through stdin and are never printed.
"""
import hashlib
import json
import re
import secrets
import subprocess
import sys

from common import ROOT, env
from setup_phone import SIP_URI
from create_agent import save_env

WORKER = ROOT / "worker"
CONFIG = WORKER / "wrangler.jsonc"
KV_BINDING = "COUNTERS"
NPX = "npx.cmd" if sys.platform == "win32" else "npx"
NPM = "npm.cmd" if sys.platform == "win32" else "npm"


def wrangler(*args, stdin=None):
    r = subprocess.run([NPX, "wrangler", *args], cwd=WORKER, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit(f"wrangler {args[0]} failed:\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
    return r.stdout


def run(cmd):
    r = subprocess.run(cmd, cwd=WORKER, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit(f"{' '.join(cmd)} failed:\n{r.stdout[-3000:]}\n{r.stderr[-1500:]}")
    return r.stdout


def run_tests():
    run([NPM, "test"])
    print("tests        npm test passed")


def check_sms_length(url):
    """The SMS must fit in one part (160 GSM-7 chars) with the real workers.dev URL and the longest tour name."""
    script = ("import('./src/index.js').then(m => { for (const language of ['en','sv','de']) "
              "console.log(m.smsText({tour: 'Husky Sledding Half-Day', start: '2026-12-30T08:00:00Z', language}, "
              f"'{url}/cal/' + 'x'.repeat(22)).length) " + "})")
    longest = max(int(n) for n in run(["node", "-e", script]).split())
    if longest > 160:
        sys.exit(f"SMS would be {longest} chars with {url}: shorten the Worker name or the text")
    print(f"sms length   longest text {longest}/160 chars")


def ensure_kv():
    title_ends = f"{KV_BINDING}"
    found = [n for n in json.loads(wrangler("kv", "namespace", "list")) if n["title"].endswith(title_ends)]
    if not found:
        wrangler("kv", "namespace", "create", KV_BINDING)
        found = [n for n in json.loads(wrangler("kv", "namespace", "list")) if n["title"].endswith(title_ends)]
    kv_id = found[0]["id"]
    text = CONFIG.read_text(encoding="utf-8")
    CONFIG.write_text(re.sub(r'("binding": "COUNTERS", "id": ")[^"]*(")', rf"\g<1>{kv_id}\2", text), encoding="utf-8")
    print(f"kv           {found[0]['title']} ({kv_id})")


def ensure_tokens():
    for name in ("WORKER_VOICE_TOKEN", "WORKER_SMS_TOKEN", "WORKER_HASH_SALT"):
        try:
            env(name)
        except SystemExit:
            save_env(name, secrets.token_urlsafe(32))
            print(f"token        generated {name} (saved in .env)")


def deploy():
    out = wrangler("deploy")
    url = re.search(r"https://[\w.-]+\.workers\.dev", out)
    if not url:
        sys.exit("Deployed, but no workers.dev URL in the output. Check the workers.dev subdomain in the dashboard.")
    save_env("WORKER_URL", url.group(0))
    print(f"deployed     {url.group(0)}")
    return url.group(0)


def put_secrets():
    # Re-read .env so freshly generated tokens are picked up.
    from dotenv import dotenv_values
    values = dotenv_values(ROOT / ".env")
    mapping = {"ELKS_API_USERNAME": "ELKS_API_USERNAME", "ELKS_API_PASSWORD": "ELKS_API_PASSWORD",
               "CALCOM_API_KEY": "CALCOM_API_KEY", "VOICE_TOKEN": "WORKER_VOICE_TOKEN",
               "SMS_TOKEN": "WORKER_SMS_TOKEN", "HASH_SALT": "WORKER_HASH_SALT"}
    for secret, key in mapping.items():
        if not values.get(key):
            sys.exit(f"Missing {key} in .env")
        wrangler("secret", "put", secret, stdin=values[key])
        print(f"secret       {secret} set")
    # Allowlist: numbers in WORKER_ALLOWLIST (.env, comma-separated E.164) skip the per-number limits. Only their
    # salted hashes reach the Worker, so the numbers are in neither the code, the repo nor Cloudflare.
    numbers = [n.strip() for n in (values.get("WORKER_ALLOWLIST") or "").split(",") if n.strip()]
    if any(not re.fullmatch(r"\+[1-9]\d{6,14}", n) for n in numbers):
        sys.exit("WORKER_ALLOWLIST must be E.164 numbers, e.g. +46700000000")
    hashes = [hashlib.sha256(f"{values['WORKER_HASH_SALT']}:{n}".encode()).hexdigest() for n in numbers]
    wrangler("secret", "put", "ALLOWLIST_HASHES", stdin=",".join(hashes))
    print(f"secret       ALLOWLIST_HASHES set ({len(hashes)} number(s))")
    # Phone bookings use PHONE_BOOKING_EMAIL (+hash) as attendee email; callbacks are texted to OWNER_NUMBER.
    # Both are personal, so they live in .env and as secrets, not in the repo.
    for secret, key in (("PHONE_BOOKING_EMAIL", "WORKER_PHONE_BOOKING_EMAIL"), ("OWNER_NUMBER", "WORKER_OWNER_NUMBER")):
        if not values.get(key):
            sys.exit(f"Missing {key} in .env")
        wrangler("secret", "put", secret, stdin=values[key])
        print(f"secret       {secret} set")
    # The phone number stays out of the repo, so the SIP address is a secret too.
    wrangler("secret", "put", "SIP_URI", stdin=SIP_URI)
    print("secret       SIP_URI set")


def main():
    run_tests()
    ensure_kv()
    ensure_tokens()
    url = deploy()
    put_secrets()
    check_sms_length(url)


if __name__ == "__main__":
    main()
