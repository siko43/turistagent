"""Run the test cases in 3_testfall.md as simulated conversations and write results.md.

Each test passes only if
  1. the ElevenLabs evaluator judges the conversation against the "Expected" text, and
  2. the tool-call rules ("Must call", "Must not call", "create_booking must include") hold.

check_availability hits the real Cal.com API (read-only). create_booking is mocked,
so running the tests never creates real bookings.
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from common import ROOT, el, load_ids

TRANSCRIPTS = ROOT / "transcripts"
BOOKING_MOCK = json.dumps({"status": "success", "data": {"uid": "test-booking-uid", "status": "accepted"}})


def parse_tests():
    text = (ROOT / "3_testfall.md").read_text(encoding="utf-8")
    tests = []
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        header, *lines = block.strip().splitlines()
        test_id, title = re.split(r"\s+[–-]\s+", header, maxsplit=1)
        fields = {}
        for line in lines:
            m = re.match(r"- ([^:]+):\s*(.*)", line)
            if m:
                fields[m.group(1).strip()] = m.group(2).strip()
        split = lambda key: [x.strip() for x in fields.get(key, "").split(",") if x.strip()]
        tests.append({
            "id": test_id, "title": title, "user": fields["User"], "expected": fields["Expected"],
            "must_call": split("Must call"), "must_not_call": split("Must not call"),
            "booking_must_include": split("create_booking must include"),
        })
    return tests


def simulate(agent_id, test):
    body = {
        "simulation_specification": {
            "simulated_user_config": {
                "first_message": "",
                "prompt": {"prompt": test["user"] + " Keep your messages short, like a real chat customer."},
            },
            "tool_mock_config": {"create_booking": {"default_return_value": BOOKING_MOCK}},
        },
        "extra_evaluation_criteria": [{
            "id": "facit",
            "name": f"{test['id']} {test['title']}",
            "conversation_goal_prompt": (
                "Judge ONLY the agent (Saga). Success if the agent did the following; failure otherwise:\n"
                + test["expected"]),
        }],
        "new_turns_limit": 24,
    }
    return el("POST", f"/convai/agents/{agent_id}/simulate-conversation", json=body)


def tool_calls(conversation):
    return [(c["tool_name"], c.get("params_as_json") or "") for turn in conversation for c in (turn.get("tool_calls") or [])]


def judge(test, result):
    problems = []
    calls = tool_calls(result["simulated_conversation"])
    names = [name for name, _ in calls]
    for name in test["must_call"]:
        if name not in names:
            problems.append(f"did not call {name}")
    for name in test["must_not_call"]:
        if name in names:
            problems.append(f"called {name}")
    for needle in test["booking_must_include"]:
        for name, params in calls:
            if name == "create_booking" and needle not in params:
                problems.append(f"create_booking without {needle}")

    criteria = {c["criteria_id"]: c for c in result["analysis"].get("evaluation_criteria_results_list") or []}
    facit = criteria.get("facit") or result["analysis"].get("evaluation_criteria_results", {}).get("facit", {})
    if facit.get("result") != "success":
        problems.append(f"evaluator: {facit.get('result', 'missing')}")
    return not problems, problems, facit.get("rationale", ""), names


def write_transcript(test, result):
    TRANSCRIPTS.mkdir(exist_ok=True)
    lines = [f"# {test['id']} – {test['title']}", "", f"**Expected:** {test['expected']}", ""]
    for turn in result["simulated_conversation"]:
        for name, params in tool_calls([turn]):
            lines.append(f"- *tool call* `{name}` `{params}`")
        for r in turn.get("tool_results") or []:
            lines.append(f"- *tool result* `{str(r.get('result_value', ''))[:300]}`")
        if turn.get("message"):
            who = "Saga" if turn["role"] == "agent" else "Customer"
            lines.append(f"- **{who}:** {turn['message']}")
    (TRANSCRIPTS / f"{test['id']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_one(agent_id, test):
    try:
        result = simulate(agent_id, test)
    except SystemExit as e:  # HTTP error from common.check
        return test, False, [str(e)[:300]], "", []
    write_transcript(test, result)
    return (test, *judge(test, result))


def main():
    agent_id = load_ids().get("agent_id") or sys.exit("Run create_agent.py first")
    tests = parse_tests()
    only = sys.argv[1:]
    if only:
        tests = [t for t in tests if t["id"] in only]

    with ThreadPoolExecutor(max_workers=5) as pool:
        outcomes = list(pool.map(lambda t: run_one(agent_id, t), tests))

    passed = sum(ok for _, ok, *_ in outcomes)
    lines = [
        "# Test results", "",
        f"**{passed}/{len(outcomes)} passed** – run {datetime.now():%Y-%m-%d %H:%M} against agent `{agent_id}`.", "",
        "Simulated conversations via the ElevenLabs `simulate-conversation` API. A test passes when the ElevenLabs "
        "evaluator judges the transcript against the expected behaviour in `3_testfall.md` *and* the tool-call rules hold. "
        "`create_booking` is mocked; `check_availability` calls the real Cal.com API. Full transcripts are in `transcripts/`.", "",
        "| Test | Result | Tools called | Notes |", "|---|---|---|---|",
    ]
    for test, ok, problems, rationale, names in outcomes:
        note = "; ".join(problems) if problems else rationale
        note = note.replace("|", "/").replace("\n", " ")[:300]
        lines.append(f"| [{test['id']} {test['title']}](transcripts/{test['id']}.md) | {'✅ pass' if ok else '❌ fail'} "
                     f"| {', '.join(names) or '–'} | {note} |")
        print(f"{test['id']:4} {'PASS' if ok else 'FAIL'}  {'; '.join(problems)}")

    if not only:
        (ROOT / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\n{passed}/{len(outcomes)} passed -> results.md")
    else:
        print(f"\n{passed}/{len(outcomes)} passed (subset, results.md not written)")


if __name__ == "__main__":
    main()
