"""Create (or find) one Cal.com event type per tour, give each its own availability schedule, save ids to ids.json.

Each tour can only start at its start times from 2_kunskapsbas.md (every day), and only within the season.
Safe to run again: event types are matched by slug and schedules by name, and both are updated in place.
"""
from datetime import datetime, timedelta

from common import CAL_VERSION_EVENT_TYPES, cal, load_ids, save_ids

CAL_VERSION_SCHEDULES = "2024-06-11"
TIMEZONE = "Europe/Stockholm"
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# Season from 2_kunskapsbas.md: 1 September - 15 April. Update once a year.
SEASON = ["2026-09-01", "2027-04-15"]

TOURS = [
    {"key": "northern_lights", "startTimes": ["20:00"], "title": "Northern Lights Hunt", "slug": "polar-ridge-northern-lights", "lengthInMinutes": 240,
     "description": "4-hour aurora hunt from Kiruna. 1,450 SEK adults, 725 SEK children (6-15)."},
    {"key": "husky", "startTimes": ["10:00"], "title": "Husky Sledding Half-Day", "slug": "polar-ridge-husky-sledding", "lengthInMinutes": 180,
     "description": "3-hour husky sledding with lunch in a lavvu. 1,950 SEK adults, 975 SEK children (4-15)."},
    {"key": "snowmobile", "startTimes": ["10:00", "13:00"], "title": "Snowmobile Safari", "slug": "polar-ridge-snowmobile-safari", "lengthInMinutes": 120,
     "description": "2-hour snowmobile safari. 1,650 SEK per driver (18+, car licence), 900 SEK per passenger."},
    {"key": "icehotel", "startTimes": ["10:00", "14:00"], "title": "Ice Hotel Day Visit", "slug": "polar-ridge-icehotel-visit", "lengthInMinutes": 150,
     "description": "2.5-hour guided visit to the Icehotel in Jukkasjarvi. 990 SEK adults, 495 SEK children."},
]


def windows(tour):
    """One availability window per start time, exactly as long as the tour. With the default slot interval (= tour
    length) each window holds one slot.
    Windows can't cross midnight: Cal.com rejects endTime 24:00, and 00:00 gave no slots at all (tested 2026-11-30).
    A window that would reach midnight ends at 23:59 instead; /v2/slots then still offers the start time."""
    out = []
    for start in tour["startTimes"]:
        begin = datetime.strptime(start, "%H:%M")
        end = begin + timedelta(minutes=tour["lengthInMinutes"])
        out.append({"days": DAYS, "startTime": start,
                    "endTime": "23:59" if end.date() != begin.date() else end.strftime("%H:%M")})
    return out


def ensure_schedule(tour, existing):
    name = f"Polar Ridge - {tour['title']}"
    body = {"name": name, "timeZone": TIMEZONE, "isDefault": False, "availability": windows(tour), "overrides": []}
    if name in existing:
        sid = existing[name]
        cal("PATCH", f"/schedules/{sid}", CAL_VERSION_SCHEDULES, json=body)
    else:
        sid = cal("POST", "/schedules", CAL_VERSION_SCHEDULES, json=body)["data"]["id"]
    return sid


def main():
    existing = cal("GET", "/event-types", CAL_VERSION_EVENT_TYPES)["data"]
    by_slug = {e["slug"]: e for e in existing}

    schedules = {x["name"]: x["id"] for x in cal("GET", "/schedules", CAL_VERSION_SCHEDULES)["data"]}

    ids = load_ids()
    ids["event_types"] = {}
    for tour in TOURS:
        body = {k: v for k, v in tour.items() if k not in ("key", "startTimes")}
        if tour["slug"] in by_slug:
            event = by_slug[tour["slug"]]
            print(f"found   {tour['title']}: {event['id']}")
        else:
            event = cal("POST", "/event-types", CAL_VERSION_EVENT_TYPES, json=body)["data"]
            print(f"created {tour['title']}: {event['id']}")
        sid = ensure_schedule(tour, schedules)
        cal("PATCH", f"/event-types/{event['id']}", CAL_VERSION_EVENT_TYPES,
            json={"scheduleId": sid, "bookingWindow": {"type": "range", "value": SEASON}})
        print(f"        schedule {sid}: starts {', '.join(tour['startTimes'])}, season {SEASON[0]} - {SEASON[1]}")
        ids["event_types"][tour["key"]] = {"id": event["id"], "title": tour["title"], "slug": tour["slug"]}

    save_ids(ids)
    print("Saved event type ids to ids.json")


if __name__ == "__main__":
    main()
