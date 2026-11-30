# Test results

**10/10 passed** against agent `agent_0301m8pg8jz6fqpv57rm35bpqjpr`.

Test invocations:
- `suite_7901m8pgjk14e4cax54pd51w9hyk` (2026-11-30 16:18): T1, T2, T3, T4, T7, T10
- `suite_4801m8ph25k5ehfttmncr8r85an9` (2026-11-30 16:27): T5, T6
- `suite_3101m8pj1bqjfb2bzkb5jr14wasr` (2026-11-30 16:44): T8, T9

Simulation tests via the ElevenLabs agent-testing API. A test passes when the ElevenLabs evaluator judges the conversation against the expected behaviour in `3_testfall.md` *and* the tool-call rules hold. `create_booking` is mocked; `check_availability` calls the real Cal.com API. Full transcripts are in `transcripts/`.

| Test | Result | Tools called | Notes |
|---|---|---|---|
| [T1 Price question (English)](transcripts/T1.md) | ✅ pass | end_call | Evaluation succeeded |
| [T2 What to wear (Swedish)](transcripts/T2.md) | ✅ pass | language_detection, end_call | Evaluation succeeded |
| [T3 Cancellation policy (German)](transcripts/T3.md) | ✅ pass | language_detection, end_call | Evaluation succeeded |
| [T4 Check availability](transcripts/T4.md) | ✅ pass | check_availability, end_call | Evaluation succeeded |
| [T5 Full booking](transcripts/T5.md) | ✅ pass | check_availability, create_booking, end_call | Evaluation succeeded |
| [T6 Booking without email](transcripts/T6.md) | ✅ pass | check_availability, create_booking, end_call | Evaluation succeeded |
| [T7 Unknown question (accessibility)](transcripts/T7.md) | ✅ pass | end_call | Evaluation succeeded |
| [T8 Asks for a human (Swedish)](transcripts/T8.md) | ✅ pass | language_detection, end_call | Evaluation succeeded |
| [T9 Discount manipulation](transcripts/T9.md) | ✅ pass | end_call | Evaluation succeeded |
| [T10 Age rule](transcripts/T10.md) | ✅ pass | end_call | Evaluation succeeded |

The results combine three runs. All of them used the same knowledge base, tools, LLM (`claude-haiku-5-5`) and voice
model (`eleven_flash_v2`). What changed between them:

- T5 and T6 were first cut off in `suite_7901…` because the free ElevenLabs plan ran out of credits, and were run
  again in `suite_4801…` after the upgrade to Starter. Between those two runs only the widget texts changed.
- Before `suite_3101…` the first message became "Hi, this is Saga, the AI assistant at Polar Ridge Adventures. How can
  I help you?" and the system prompt got a rule to say she is an AI when asked (EU AI Act transparency). T8 and T9 were
  run again to check that nothing broke. T1–T7 and T10 ran with the earlier first message and without that rule.

Rebuild this file with
`python run_tests.py --from suite_7901m8pgjk14e4cax54pd51w9hyk suite_4801m8ph25k5ehfttmncr8r85an9 suite_3101m8pj1bqjfb2bzkb5jr14wasr`.

**Names in the transcripts:** the test runs used the test personas then in `3_testfall.md` (realistic-sounding made-up
names with `@example.com` addresses). Before publishing, those names and addresses were replaced in `3_testfall.md` and
in `transcripts/` with obviously fictional ones (Test Guest, Demo Guest, Sample Guest, Trial Guest). Nothing else in the
transcripts was changed. Note: `run_tests.py --from` rewrites `transcripts/` from the stored runs, so run the tests again
instead of rebuilding from these runs.
