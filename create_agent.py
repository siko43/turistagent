"""Create or update the Saga agent in ElevenLabs.

Run setup_calcom.py first. Safe to run again: the agent, tools, knowledge base
document and secret are updated in place using the ids stored in ids.json.
"""
import hashlib
import os
import re
import sys

from common import (CAL_VERSION_BOOKINGS, CAL_VERSION_SLOTS, ROOT, el, env,
                    load_ids, save_ids)

AGENT_NAME = "Saga - Polar Ridge Adventures"
TIMEZONE = "Europe/Stockholm"
# The greeting says Saga is an AI (transparency duty in the EU AI Act, article 50).
# Swedish is the main language; English and German are presets that language_detection switches to.
MAIN_LANGUAGE = "sv"
FIRST_MESSAGE = "Hej, det här är Saga, AI-assistent på Polar Ridge Adventures. Hur kan jag hjälpa dig?"
LANGUAGES = {
    "en": "Hi, this is Saga, the AI assistant at Polar Ridge Adventures. How can I help you?",
    "de": "Hallo, hier ist Saga, die KI-Assistentin von Polar Ridge Adventures. Wie kann ich Ihnen helfen?",
}
# Native Swedish female voice from the ElevenLabs voice library (standard accent, verified sv-SE).
# Picked on 2026-11-30 from GET /v1/shared-voices?language=sv&gender=female. It is added to the workspace once.
VOICE = {"name": "Elin - Neutral and Clear", "voice_id": "4Ct5uMEndw4cJ7q0Jx0l"}
# Supports Swedish (docs.elevenlabs.io/models: "All eleven_multilingual_v2 languages plus hu, no, vi"), ~100 ms,
# and is one of the models the docs list for agents. eleven_flash_v2 is English-only.
TTS_MODEL = "eleven_flash_v2_5"
SECRET_NAME = "calcom_authorization"
SMS_SECRET_NAME = "worker_sms_authorization"

# Swedish texts for the ElevenLabs widget (platform_settings.widget.text_contents). Unset keys keep ElevenLabs' default.
WIDGET_TEXTS = {
    "main_label": "Behöver du hjälp?",
    "start_call": "Starta samtal",
    "start_chat": "Starta chatt",
    "new_call": "Nytt samtal",
    "resume_call": "Fortsätt samtalet",
    "end_call": "Avsluta",
    "end_chat": "Avsluta chatten",
    "mute_microphone": "Stäng av mikrofonen",
    "change_language": "Byt språk",
    "collapse": "Fäll ihop",
    "expand": "Fäll ut",
    "expand_widget": "Öppna",
    "collapse_widget": "Stäng",
    "dismiss": "Stäng",
    "open_chat": "Öppna chatten",
    "copied": "Kopierat",
    "accept_terms": "Godkänn",
    "dismiss_terms": "Avbryt",
    "end_call_confirmation_title": "Avsluta samtalet?",
    "end_chat_confirmation_title": "Avsluta chatten?",
    "end_call_confirm": "Avsluta",
    "cancel_end_confirmation": "Avbryt",
    "listening_status": "Lyssnar",
    "speaking_status": "Pratar",
    "connecting_status": "Ansluter",
    "reconnecting_status": "Återansluter",
    "chatting_status": "Chattar",
    "input_label": "Meddelande",
    "input_placeholder": "Skriv ett meddelande",
    "input_placeholder_text_only": "Skriv ett meddelande",
    "input_placeholder_new_conversation": "Skriv för att börja",
    "user_ended_conversation": "Du avslutade samtalet",
    "agent_ended_conversation": "Saga avslutade samtalet",
    "conversation_id": "Samtals-ID",
    "error_occurred": "Något gick fel",
    "copy_id": "Kopiera ID",
    "send_message": "Skicka",
    "text_mode": "Text",
    "voice_mode": "Röst",
    "voice_mode_label": "Röstläge",
    "text_mode_label": "Textläge",
    "switched_to_text_mode": "Bytte till text",
    "switched_to_voice_mode": "Bytte till röst",
    "copy": "Kopiera",
    "typing_indicator": "Saga skriver",
    "thinking_status": "Tänker",
}

# Cost guard. LLM picked from ElevenLabs' own price list (POST /v1/convai/llm-usage/calculate, 2026-11-30):
# fast, good at tool calls, and close to the cheapest non-reasoning models.
LLM = "claude-haiku-5-5"
MAX_DURATION_SECONDS = 180
SILENCE_END_CALL_SECONDS = 10
# Spoken when MAX_DURATION_SECONDS is reached (agent.max_conversation_duration_message).
MAX_DURATION_MESSAGE = "Tiden för samtalet är slut. Du kan boka i chatten på vår webbplats. Tack och hej då!"

# Turn-taking and interruptions (docs: eleven-agents/customization/conversation-flow, checked 2026-12-01).
# - interruption: the client event that lets the caller cut Saga off. It must stay in client_events.
# - turn_eagerness "eager": answer as soon as the caller has stopped (default "normal"). The turn model (turn_v3)
#   still decides when a sentence is finished, so "eager" shortens the wait after a finished sentence but does not
#   turn a pause mid-sentence into the end of a turn by itself.
# - spelling_patience "auto": more patience while the caller spells a name or an email, so "eager" does not cut in.
# - speculative_turn: the LLM starts during the silence before the turn is certain (lower latency, a bit more LLM
#   cost).
TURN = {
    "turn_eagerness": "eager",
    "spelling_patience": "auto",
    "speculative_turn": True,
    "turn_model": "turn_v3",
    "turn_timeout": 7,
    "silence_end_call_timeout": SILENCE_END_CALL_SECONDS,
}
CLIENT_EVENTS = ["audio", "interruption", "agent_response", "user_transcript", "agent_response_correction",
                 "agent_tool_response"]
# Speech recognition heard "rungspann" for "hundspann" on 2026-12-01. Keywords boost these words.
ASR_KEYWORDS = ["hundspann", "hundspannstur", "norrsken", "norrskensjakt", "snöskoter", "snöskotersafari",
                "Icehotel", "ishotellet", "Polar Ridge", "Kiruna", "Jukkasjärvi", "Saga"]
# The LLM used about 600 reasoning tokens in a 74 s call (2026-12-01); thinking adds time before every answer.
# ElevenLabs: "Start with a lower budget or effort for live voice agents because extra thinking can delay turn-taking."
REASONING_EFFORT = "none"


def ensure_secret(ids, key="secret_id", name=SECRET_NAME, value=None):
    """Store an Authorization header value as an ElevenLabs workspace secret so it never appears in tool configs.
    Default: 'Bearer <Cal.com key>'."""
    body = {"name": name, "value": value or f"Bearer {env('CALCOM_API_KEY')}"}
    if ids.get(key):
        el("PATCH", f"/convai/secrets/{ids[key]}", json={"type": "update", **body})
    else:
        existing = [s for s in el("GET", "/convai/secrets")["secrets"] if s["name"] == name]
        if existing:
            ids[key] = existing[0]["secret_id"]
            el("PATCH", f"/convai/secrets/{ids[key]}", json={"type": "update", **body})
        else:
            ids[key] = el("POST", "/convai/secrets", json={"type": "new", **body})["secret_id"]
    print(f"secret       {name}: {ids[key]}")


def ensure_voice(ids):
    """Add the library voice to the workspace (needed before an agent can use it), once."""
    if ids.get("voice_id"):
        return ids["voice_id"]
    mine = el("GET", "/voices", params={"show_legacy": "false"}).get("voices", [])
    found = [v for v in mine if v.get("sharing", {}) and v["sharing"].get("original_voice_id") == VOICE["voice_id"]
             or v["voice_id"] == VOICE["voice_id"]]
    if found:
        ids["voice_id"] = found[0]["voice_id"]
    else:
        shared = el("GET", "/shared-voices", params={"search": VOICE["name"].split(" - ")[0], "language": "sv",
                                                     "gender": "female", "page_size": 100})["voices"]
        owner = next(v["public_owner_id"] for v in shared if v["voice_id"] == VOICE["voice_id"])
        ids["voice_id"] = el("POST", f"/voices/add/{owner}/{VOICE['voice_id']}",
                             json={"new_name": f"Saga - {VOICE['name']}"})["voice_id"]
    print(f"voice        {VOICE['name']}: {ids['voice_id']}")
    return ids["voice_id"]


def ensure_knowledge_base(ids):
    """Upload the knowledge base as a text document. Re-upload only if the file changed."""
    text = (ROOT / "2_kunskapsbas.md").read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode()).hexdigest()
    kb = ids.get("knowledge_base", {})
    if kb.get("sha256") != digest:
        doc = el("POST", "/convai/knowledge-base/text", json={"text": text, "name": "Polar Ridge Adventures knowledge base"})
        kb = {"id": doc["id"], "name": doc["name"], "sha256": digest, "previous_id": kb.get("id")}
        ids["knowledge_base"] = kb
    print(f"knowledge    {kb['id']}")
    return kb


def literal(type_, description="", **extra):
    return {"type": type_, "description": description, **extra}


def tool_configs(ids):
    auth = {"secret_id": ids["secret_id"]}
    event_type_ids = [t["id"] for t in ids["event_types"].values()]
    event_type_desc = "Cal.com event type id of the tour. One of: " + ", ".join(
        f"{t['id']} = {t['title']}" for t in ids["event_types"].values())

    check_availability = {
        "type": "webhook",
        "name": "check_availability",
        "description": "Get available start times for one tour between two dates. Use before offering or booking any time.",
        "api_schema": {
            "url": "https://api.cal.com/v2/slots",
            "method": "GET",
            "request_headers": {"cal-api-version": CAL_VERSION_SLOTS, "Authorization": auth},
            "query_params_schema": {
                "properties": {
                    "eventTypeId": literal("integer", event_type_desc),
                    "start": literal("string", "First date to check, format YYYY-MM-DD"),
                    "end": literal("string", "Last date to check, format YYYY-MM-DD"),
                    "timeZone": literal("string", constant_value=TIMEZONE),
                },
                "required": ["eventTypeId", "start", "end", "timeZone"],
            },
        },
    }

    assert len(event_type_ids) == 4, "Run setup_calcom.py first"
    tools = {"check_availability": check_availability}

    # Booking and callbacks go through the Cloudflare Worker (setup_worker.py). The phone number comes from the call
    # itself (system__caller_id), never from the LLM. The Worker decides phone or web from it: on a phone call it books
    # with a generated attendee email and texts the caller; on the web it requires the customer's email.
    worker = os.getenv("WORKER_URL") or sys.exit("Run setup_worker.py first (WORKER_URL missing in .env)")
    worker_auth = {"Authorization": {"secret_id": ids["sms_secret_id"]}}
    caller_id = {"type": "string", "dynamic_variable": "system__caller_id"}
    # Booking and callbacks must not be cut off when the customer talks: on 2026-12-01 a "Ja" during create_booking
    # made ElevenLabs abandon the call although the Worker had already booked. "disable_during_tool" blocks
    # interruptions only while the tool runs; Saga's answer after it can be interrupted as usual
    # ("disable_during_tool_and_turn", which the old disable_interruptions=true meant, also blocked that answer).
    # The Worker answers in about 2 s with SMS (see README); 20 s leaves room for a slow Cal.com.
    sticky = {"interruption_mode": "disable_during_tool", "response_timeout_secs": 20}
    tools["create_booking"] = {
        **sticky,
        "type": "webhook",
        "name": "create_booking",
        "description": "Book a tour. Only call after the customer has confirmed tour, time, number of guests and "
                       "name. Answers with result BOOKED, SLOT_TAKEN, NEED_NAME, NEED_EMAIL, "
                       "UNKNOWN_TOUR or FAILED. Safe to repeat: the same customer, tour and time never books twice.",
        "api_schema": {
            "url": worker + "/book",
            "method": "POST",
            "request_headers": worker_auth,
            "request_body_schema": {
                "type": "object",
                "description": "Booking request",
                "required": ["eventTypeId", "start", "name", "language", "guests", "caller_id"],
                "properties": {
                    "eventTypeId": literal("integer", event_type_desc),
                    "start": literal("string", "Exact start time as returned by check_availability"),
                    "name": literal("string", "Full name of the customer"),
                    "email": literal("string", "Email address of the customer, only if the customer gave one "
                                               "(after a NEED_EMAIL answer). Otherwise empty."),
                    # Cal.com uses it for the confirmation email; the Worker uses it for the SMS text.
                    "language": literal("string", "Language of the conversation: en, sv or de"),
                    "guests": literal("string", "Number of guests, e.g. '2 adults, 1 child (8)'"),
                    "caller_id": caller_id,
                },
            },
        },
    }
    tools["request_callback"] = {
        **sticky,
        "type": "webhook",
        "name": "request_callback",
        "description": "Ask a human colleague to contact the customer. Use when handing over to a human.",
        "api_schema": {
            "url": worker + "/callback",
            "method": "POST",
            "request_headers": worker_auth,
            "request_body_schema": {
                "type": "object",
                "description": "Who to contact and why",
                "required": ["name", "topic", "caller_id"],
                "properties": {
                    "name": literal("string", "The customer's name"),
                    "topic": literal("string", "What it is about, in a few words (max 100 characters)"),
                    "email": literal("string", "Email address of the customer, only if the customer gave one "
                                               "(after a NEED_EMAIL answer). Otherwise empty."),
                    "caller_id": caller_id,
                },
            },
        },
    }
    return tools


def ensure_tools(ids):
    tool_ids = ids.setdefault("tools", {})
    configs = tool_configs(ids)
    for name, config in configs.items():
        if tool_ids.get(name):
            el("PATCH", f"/convai/tools/{tool_ids[name]}", json={"tool_config": config})
        else:
            tool_ids[name] = el("POST", "/convai/tools", json={"tool_config": config})["id"]
        print(f"tool         {name}: {tool_ids[name]}")
    return [tool_ids[name] for name in configs]


def delete_old_tools(ids):
    """Delete tools that are no longer in tool_configs (only after the agent stopped using them)."""
    names = tool_configs(ids)
    for name in [n for n in ids["tools"] if n not in names]:
        el("DELETE", f"/convai/tools/{ids['tools'].pop(name)}")
        print(f"tool         {name}: deleted")


def system_prompt(ids):
    prompt = (ROOT / "1_system-prompt.md").read_text(encoding="utf-8")
    tours = "\n".join(f"- {t['title']}: event_type_id {t['id']}" for t in ids["event_types"].values())
    return prompt.replace("{{TOUR_IDS}}", tours)


def agent_body(ids, tool_ids, kb):
    return {
        "name": AGENT_NAME,
        "tags": ["portfolio", "polar-ridge"],
        "conversation_config": {
            "agent": {
                "first_message": FIRST_MESSAGE,
                "disable_first_message_interruptions": False,
                "max_conversation_duration_message": MAX_DURATION_MESSAGE,
                "language": MAIN_LANGUAGE,
                "prompt": {
                    "prompt": system_prompt(ids),
                    "llm": LLM,
                    "reasoning_effort": REASONING_EFFORT,
                    "timezone": TIMEZONE,
                    "tool_ids": tool_ids,
                    "knowledge_base": [{"type": "text", "name": kb["name"], "id": kb["id"], "usage_mode": "prompt"}],
                    "built_in_tools": {
                        "language_detection": {"type": "system", "name": "language_detection", "description": "",
                                               "params": {"system_tool_type": "language_detection"}},
                        "end_call": {"type": "system", "name": "end_call", "description": "",
                                     "params": {"system_tool_type": "end_call"}},
                    },
                },
            },
            "tts": {"model_id": TTS_MODEL, "voice_id": ids["voice_id"]},
            "conversation": {"max_duration_seconds": MAX_DURATION_SECONDS, "client_events": CLIENT_EVENTS},
            "turn": TURN,
            "asr": {"keywords": ASR_KEYWORDS},
            "language_presets": {
                code: {"overrides": {"agent": {"language": code, "first_message": text}}}
                for code, text in LANGUAGES.items()
            },
        },
        "platform_settings": {
            "auth": {"enable_auth": False},
            "widget": {"text_input_enabled": True, "supports_text_only": True, "language_selector": True,
                       "text_contents": WIDGET_TEXTS},
        },
    }


def save_env(name, value):
    """Set NAME=value in .env without touching (or printing) the other lines."""
    path = ROOT / ".env"
    lines = path.read_text(encoding="utf-8").splitlines()
    lines = [l for l in lines if not l.startswith(f"{name}=")] if any(l.startswith(f"{name}=") for l in lines) else lines
    path.write_text("\n".join(lines + [f"{name}={value}"]) + "\n", encoding="utf-8")


def main():
    ids = load_ids()
    if "event_types" not in ids:
        raise SystemExit("Run setup_calcom.py first")
    ensure_secret(ids)
    ensure_voice(ids)
    if os.getenv("WORKER_URL"):
        ensure_secret(ids, "sms_secret_id", SMS_SECRET_NAME, f"Bearer {env('WORKER_SMS_TOKEN')}")
    kb = ensure_knowledge_base(ids)
    tool_ids = ensure_tools(ids)
    save_ids(ids)

    body = agent_body(ids, tool_ids, kb)
    if ids.get("agent_id"):
        el("PATCH", f"/convai/agents/{ids['agent_id']}", json=body)
        print(f"updated agent {ids['agent_id']}")
    else:
        ids["agent_id"] = el("POST", "/convai/agents/create", json=body)["agent_id"]
        print(f"created agent {ids['agent_id']}")
    save_env("ELEVENLABS_AGENT_ID", ids["agent_id"])
    delete_old_tools(ids)

    # Remove the old knowledge base document after the agent points to the new one.
    if kb.get("previous_id"):
        el("DELETE", f"/convai/knowledge-base/{kb['previous_id']}")
        kb.pop("previous_id")
    save_ids(ids)

    # Point the widget in index.html at this agent.
    page = ROOT / "index.html"
    page.write_text(re.sub(r'agent-id="[^"]*"', f'agent-id="{ids["agent_id"]}"', page.read_text(encoding="utf-8")),
                    encoding="utf-8")
    print(f"Talk to Saga: https://elevenlabs.io/app/talk-to?agent_id={ids['agent_id']}")


if __name__ == "__main__":
    main()
