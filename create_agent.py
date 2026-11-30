"""Create or update the Saga agent in ElevenLabs.

Run setup_calcom.py first. Safe to run again: the agent, tools, knowledge base
document and secret are updated in place using the ids stored in ids.json.
"""
import hashlib
import re

from common import (CAL_VERSION_BOOKINGS, CAL_VERSION_SLOTS, ROOT, el, env,
                    load_ids, save_ids)

AGENT_NAME = "Saga - Polar Ridge Adventures"
TIMEZONE = "Europe/Stockholm"
# The greeting says Saga is an AI (transparency duty in the EU AI Act, article 50).
FIRST_MESSAGE = "Hi, this is Saga, the AI assistant at Polar Ridge Adventures. How can I help you?"
LANGUAGES = {
    "sv": "Hej, det här är Saga, AI-assistenten på Polar Ridge Adventures. Hur kan jag hjälpa dig?",
    "de": "Hallo, hier ist Saga, die KI-Assistentin von Polar Ridge Adventures. Wie kann ich Ihnen helfen?",
}
SECRET_NAME = "calcom_authorization"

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
MAX_DURATION_SECONDS = 90
SILENCE_END_CALL_SECONDS = 10


def ensure_secret(ids):
    """Store 'Bearer <Cal.com key>' as an ElevenLabs workspace secret so it never appears in tool configs."""
    body = {"name": SECRET_NAME, "value": f"Bearer {env('CALCOM_API_KEY')}"}
    if ids.get("secret_id"):
        el("PATCH", f"/convai/secrets/{ids['secret_id']}", json={"type": "update", **body})
    else:
        existing = [s for s in el("GET", "/convai/secrets")["secrets"] if s["name"] == SECRET_NAME]
        if existing:
            ids["secret_id"] = existing[0]["secret_id"]
            el("PATCH", f"/convai/secrets/{ids['secret_id']}", json={"type": "update", **body})
        else:
            ids["secret_id"] = el("POST", "/convai/secrets", json={"type": "new", **body})["secret_id"]
    print(f"secret       {ids['secret_id']}")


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

    create_booking = {
        "type": "webhook",
        "name": "create_booking",
        "description": "Book a tour. Only call after the customer has confirmed tour, time, number of guests, name and email.",
        "api_schema": {
            "url": "https://api.cal.com/v2/bookings",
            "method": "POST",
            "request_headers": {"cal-api-version": CAL_VERSION_BOOKINGS, "Authorization": auth},
            "request_body_schema": {
                "type": "object",
                "description": "Booking request",
                "required": ["eventTypeId", "start", "attendee", "metadata"],
                "properties": {
                    "eventTypeId": literal("integer", event_type_desc),
                    "start": literal("string", "Exact start time as returned by check_availability"),
                    "attendee": {
                        "type": "object",
                        "description": "The person who books",
                        "required": ["name", "email", "timeZone"],
                        "properties": {
                            "name": literal("string", "Full name of the customer"),
                            "email": literal("string", "Email address of the customer"),
                            "timeZone": literal("string", constant_value=TIMEZONE),
                        },
                    },
                    "metadata": {
                        "type": "object",
                        "description": "Extra booking details",
                        "required": ["guests"],
                        "properties": {
                            "guests": literal("string", "Number of guests, e.g. '2 adults, 1 child'"),
                        },
                    },
                },
            },
        },
    }
    assert len(event_type_ids) == 4, "Run setup_calcom.py first"
    return {"check_availability": check_availability, "create_booking": create_booking}


def ensure_tools(ids):
    tool_ids = ids.setdefault("tools", {})
    for name, config in tool_configs(ids).items():
        if tool_ids.get(name):
            el("PATCH", f"/convai/tools/{tool_ids[name]}", json={"tool_config": config})
        else:
            tool_ids[name] = el("POST", "/convai/tools", json={"tool_config": config})["id"]
        print(f"tool         {name}: {tool_ids[name]}")
    return list(tool_ids.values())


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
                "language": "en",
                "prompt": {
                    "prompt": system_prompt(ids),
                    "llm": LLM,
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
            # Flash v2: fastest TTS model (ElevenLabs requires turbo or flash v2 for English agents; the sv/de presets
            # switch to the multilingual v2.5 model automatically). It does not use audio tags like [warm]
            # (with the default eleven_v4_turbo the LLM wrote tags like [warm] into the reply text).
            "tts": {"model_id": "eleven_flash_v2"},
            "conversation": {"max_duration_seconds": MAX_DURATION_SECONDS},
            "turn": {"silence_end_call_timeout": SILENCE_END_CALL_SECONDS},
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
