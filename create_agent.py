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
FIRST_MESSAGE = "Hi, this is Saga at Polar Ridge Adventures. How can I help you?"
LANGUAGES = {
    "sv": "Hej, det här är Saga på Polar Ridge Adventures. Hur kan jag hjälpa dig?",
    "de": "Hallo, hier ist Saga von Polar Ridge Adventures. Wie kann ich Ihnen helfen?",
}
SECRET_NAME = "calcom_authorization"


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
            "language_presets": {
                code: {"overrides": {"agent": {"language": code, "first_message": text}}}
                for code, text in LANGUAGES.items()
            },
        },
        "platform_settings": {
            "auth": {"enable_auth": False},
            "widget": {"text_input_enabled": True, "supports_text_only": True, "language_selector": True},
        },
    }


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
