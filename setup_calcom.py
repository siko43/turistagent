"""Create (or find) one Cal.com event type per tour and save their ids to ids.json.

Safe to run again: existing event types are matched by slug.
"""
from common import CAL_VERSION_EVENT_TYPES, cal, load_ids, save_ids

TOURS = [
    {"key": "northern_lights", "title": "Northern Lights Hunt", "slug": "polar-ridge-northern-lights", "lengthInMinutes": 240,
     "description": "4-hour aurora hunt from Kiruna. 1,450 SEK adults, 725 SEK children (6-15)."},
    {"key": "husky", "title": "Husky Sledding Half-Day", "slug": "polar-ridge-husky-sledding", "lengthInMinutes": 180,
     "description": "3-hour husky sledding with lunch in a lavvu. 1,950 SEK adults, 975 SEK children (4-15)."},
    {"key": "snowmobile", "title": "Snowmobile Safari", "slug": "polar-ridge-snowmobile-safari", "lengthInMinutes": 120,
     "description": "2-hour snowmobile safari. 1,650 SEK per driver (18+, car licence), 900 SEK per passenger."},
    {"key": "icehotel", "title": "Ice Hotel Day Visit", "slug": "polar-ridge-icehotel-visit", "lengthInMinutes": 150,
     "description": "2.5-hour guided visit to the Icehotel in Jukkasjarvi. 990 SEK adults, 495 SEK children."},
]


def main():
    existing = cal("GET", "/event-types", CAL_VERSION_EVENT_TYPES)["data"]
    by_slug = {e["slug"]: e for e in existing}

    ids = load_ids()
    ids["event_types"] = {}
    for tour in TOURS:
        body = {k: v for k, v in tour.items() if k != "key"}
        if tour["slug"] in by_slug:
            event = by_slug[tour["slug"]]
            print(f"found   {tour['title']}: {event['id']}")
        else:
            event = cal("POST", "/event-types", CAL_VERSION_EVENT_TYPES, json=body)["data"]
            print(f"created {tour['title']}: {event['id']}")
        ids["event_types"][tour["key"]] = {"id": event["id"], "title": tour["title"], "slug": tour["slug"]}

    save_ids(ids)
    print("Saved event type ids to ids.json")


if __name__ == "__main__":
    main()
