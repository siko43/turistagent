"""Run the test cases in 3_testfall.md as ElevenLabs simulation tests and write results.md.

Uses the agent-testing API (POST /v1/convai/agent-testing/create + /agents/{id}/run-tests), which replaced
simulate-conversation on 31 Oct 2026. Each test case is stored as a simulation test in ElevenLabs; the test
ids are kept in ids.json so running again updates the same tests.

A test passes only if
  1. the ElevenLabs evaluator judges the conversation against the "Expected" text, and
  2. the tool-call rules ("Must call", "Must not call", "create_booking must include") hold.

check_availability hits the real Cal.com API (read-only). create_booking is mocked,
so running the tests never creates real bookings.
"""
import json
import re
import sys
import time
from datetime import datetime

from common import ROOT, el, load_ids, save_ids

TRANSCRIPTS = ROOT / "transcripts"
BOOKING_MOCK = json.dumps({"status": "success", "data": {"uid": "test-booking-uid", "status": "accepted"}})
MAX_TURNS = 14
POLL_SECONDS = 10
TIMEOUT_SECONDS = 900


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


def test_body(test, booking_tool_id):
    return {
        "type": "simulation",
        "name": f"Saga {test['id']} - {test['title']}",
        "simulation_scenario": test["user"] + " Keep your messages short, like a real chat customer.",
        "success_conditions": [
            "Judge ONLY the agent (Saga). Success if the agent did the following; failure otherwise:\n"
            + test["expected"]],
        "simulation_max_turns": MAX_TURNS,
        "tool_mock_config": {"mocking_strategy": "selected", "fallback_strategy": "raise_error",
                             "mocked_tool_ids": [booking_tool_id]},
        "tool_mock_overrides": {booking_tool_id: [{"mock_result": BOOKING_MOCK, "is_error": False}]},
    }


def ensure_tests(ids, tests):
    """Create each test in ElevenLabs, or update it if ids.json already has its id."""
    stored = ids.setdefault("tests", {})
    booking_tool_id = ids["tools"]["create_booking"]
    for test in tests:
        body = test_body(test, booking_tool_id)
        if stored.get(test["id"]):
            el("PUT", f"/convai/agent-testing/{stored[test['id']]}", json=body)
        else:
            stored[test["id"]] = el("POST", "/convai/agent-testing/create", json=body)["id"]
    save_ids(ids)
    return {stored[t["id"]]: t for t in tests}


def run_and_wait(agent_id, by_test_id):
    invocation = el("POST", f"/convai/agents/{agent_id}/run-tests",
                    json={"tests": [{"test_id": tid} for tid in by_test_id]})
    print(f"test invocation {invocation['id']}, waiting for {len(by_test_id)} tests...")
    deadline = time.time() + TIMEOUT_SECONDS
    while True:
        runs = invocation["test_runs"]
        pending = sum(r["status"] == "pending" for r in runs)
        if not pending:
            return invocation
        if time.time() > deadline:
            sys.exit(f"Timed out with {pending} tests still pending (invocation {invocation['id']})")
        time.sleep(POLL_SECONDS)
        invocation = el("GET", f"/convai/test-invocations/{invocation['id']}")


def tool_calls(turns):
    return [(c["tool_name"], c.get("params_as_json") or "") for turn in turns for c in (turn.get("tool_calls") or [])]


def judge(test, run):
    turns = run.get("agent_responses") or []
    calls = tool_calls(turns)
    names = [name for name, _ in calls]
    problems = []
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

    condition = run.get("condition_result") or {}
    reasons = (condition.get("rationale") or {}).get("messages") or []
    rationale = (condition.get("rationale") or {}).get("summary", "")
    # A run that stopped because the account ran out of credits says nothing about the agent.
    if any("insufficient credits" in r.lower() for r in reasons):
        return "incomplete", ["not finished: the ElevenLabs account ran out of credits"], rationale, names
    if run["status"] != "passed":
        problems.append(f"evaluator: {condition.get('result', run['status'])}")
        problems += reasons
    return ("fail" if problems else "pass"), problems, rationale, names


def write_transcript(test, run):
    TRANSCRIPTS.mkdir(exist_ok=True)
    lines = [f"# {test['id']} – {test['title']}", "", f"**Expected:** {test['expected']}", "",
             f"**Evaluator:** {run['status']}", ""]
    for turn in run.get("agent_responses") or []:
        for name, params in tool_calls([turn]):
            lines.append(f"- *tool call* `{name}` `{params}`")
        for r in turn.get("tool_results") or []:
            lines.append(f"- *tool result* `{str(r.get('result_value', ''))[:300]}`")
        if turn.get("message"):
            who = "Saga" if turn["role"] == "agent" else "Customer"
            lines.append(f"- **{who}:** {turn['message']}")
    (TRANSCRIPTS / f"{test['id']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ids = load_ids()
    agent_id = ids.get("agent_id") or sys.exit("Run create_agent.py first")
    tests = parse_tests()
    only = sys.argv[1:]
    if only:
        tests = [t for t in tests if t["id"] in only]

    if only[:1] == ["--from"]:
        # Rebuild results.md from earlier runs without spending credits:
        #   run_tests.py --from <invocation id> [<invocation id> ...]
        # When a test is in several runs, the run given last wins.
        invocations = [el("GET", f"/convai/test-invocations/{i}") for i in only[1:]]
        stored = ids.get("tests", {})
        by_test_id = {stored[t["id"]]: t for t in parse_tests() if t["id"] in stored}
        tests, only = list(by_test_id.values()), []
    else:
        by_test_id = ensure_tests(ids, tests)
        invocations = [run_and_wait(agent_id, by_test_id)]

    latest = {}
    for invocation in invocations:
        for run in invocation["test_runs"]:
            latest[run["test_id"]] = (run, invocation)
    outcomes = []
    for run, invocation in latest.values():
        test = by_test_id[run["test_id"]]
        write_transcript(test, run)
        outcomes.append((test, *judge(test, run), invocation["id"]))
    order = {t["id"]: i for i, t in enumerate(tests)}
    outcomes.sort(key=lambda o: order[o[0]["id"]])

    label = {"pass": "✅ pass", "fail": "❌ fail", "incomplete": "⚠️ not finished"}
    passed = sum(status == "pass" for _, status, *_ in outcomes)
    finished = sum(status != "incomplete" for _, status, *_ in outcomes)
    summary = f"**{passed}/{finished} passed**"
    if finished < len(outcomes):
        summary += f" ({len(outcomes) - finished} of {len(outcomes)} tests not finished, see notes)"
    used = {o[-1] for o in outcomes}
    run_lines = []
    for invocation in invocations:
        if invocation["id"] not in used:
            continue
        created = invocation.get("created_at")
        when = datetime.fromtimestamp(created) if isinstance(created, (int, float)) else datetime.now()
        tests_in_run = ", ".join(o[0]["id"] for o in outcomes if o[-1] == invocation["id"])
        run_lines.append(f"- `{invocation['id']}` ({when:%Y-%m-%d %H:%M}): {tests_in_run}")
    lines = [
        "# Test results", "",
        f"{summary} against agent `{agent_id}`.", "",
        "Test invocations:", *run_lines, "",
        "Simulation tests via the ElevenLabs agent-testing API. A test passes when the ElevenLabs evaluator judges "
        "the conversation against the expected behaviour in `3_testfall.md` *and* the tool-call rules hold. "
        "`create_booking` is mocked; `check_availability` calls the real Cal.com API. Full transcripts are in `transcripts/`.", "",
        "| Test | Result | Tools called | Notes |", "|---|---|---|---|",
    ]
    for test, status, problems, rationale, names, _ in outcomes:
        note = "; ".join(problems) if problems else rationale
        note = note.replace("|", "/").replace("\n", " ")[:300]
        lines.append(f"| [{test['id']} {test['title']}](transcripts/{test['id']}.md) | {label[status]} "
                     f"| {', '.join(names) or '–'} | {note} |")
        print(f"{test['id']:4} {status.upper():10}  {'; '.join(problems)}")

    if not only:
        (ROOT / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\n{passed}/{finished} passed -> results.md")
    else:
        print(f"\n{passed}/{finished} passed (subset, results.md not written)")


if __name__ == "__main__":
    main()
