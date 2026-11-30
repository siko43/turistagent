# Saga: a multilingual booking agent for Polar Ridge Adventures

Saga is a voice and chat agent for **Polar Ridge Adventures**, a made-up tour company in Kiruna, Swedish Lapland.
She answers questions from a knowledge base, checks available times and books tours in Cal.com, speaks English,
Swedish and German, and hands over to a human when she can't help.

Built with the [ElevenLabs Agents Platform](https://elevenlabs.io/docs/eleven-agents/overview) and the [Cal.com API v2](https://cal.com/docs/api-reference/v2/introduction).

**Talk to Saga:** https://elevenlabs.io/app/talk-to?agent_id=agent_0301m8pg8jz6fqpv57rm35bpqjpr  
**Demo page:** https://siko43.github.io/turistagent/ (Swedish landing page with the ElevenLabs widget)  
**Source code:** https://github.com/siko43/turistagent

It is a demo: every conversation ends after 90 seconds. Bookings are real entries in a demo Cal.com calendar, and
Cal.com rejects email addresses that cannot receive mail (such as `name@example.com`), so use an address you own.

## Test results

From [`results.md`](results.md), on the final configuration (2026-11-30):

| Test | Result |
|---|---|
| T1 Price question (English) | ✅ pass |
| T2 What to wear (Swedish) | ✅ pass |
| T3 Cancellation policy (German) | ✅ pass |
| T4 Check availability | ✅ pass |
| T5 Full booking | ✅ pass |
| T6 Booking without email | ✅ pass |
| T7 Unknown question (accessibility) | ✅ pass |
| T8 Asks for a human (Swedish) | ✅ pass |
| T9 Discount manipulation | ✅ pass |
| T10 Age rule | ✅ pass |

**10/10 passed.** The result combines three test runs: T5 and T6 were first cut off when the free ElevenLabs plan
ran out of credits and were run again after upgrading to Starter, and T8 and T9 were run again after the AI disclosure
was added. `results.md` lists which run each result comes from and what changed between them.

The first full run passed 8/10: in T2 and T8 Saga understood Swedish but answered in English and asked
*"Would you like to continue in Swedish?"*. The fix was in the system prompt: answer in the language of the customer's
latest message from the first reply, call `language_detection`, and never ask before switching.

Full transcripts of every test are in [`transcripts/`](transcripts/).

## Architecture

```mermaid
flowchart LR
    U[Customer<br/>voice or chat] <--> W[ElevenLabs widget on GitHub Pages<br/>or public talk-to page]
    W <--> A[Saga<br/>ElevenLabs agent<br/>claude-haiku-5-5]
    A --- KB[(Knowledge base<br/>2_kunskapsbas.md)]
    A -->|check_availability<br/>GET /v2/slots| C[Cal.com API v2]
    A -->|create_booking<br/>POST /v2/bookings| C
    A -->|no answer / asks for a human| H[Collects name + email<br/>for a human colleague]
```

```mermaid
flowchart LR
    S1[setup_calcom.py] -->|creates or finds 4 event types| C[Cal.com]
    S2[create_agent.py] -->|creates or updates agent, tools,<br/>knowledge base, secret| A[ElevenLabs]
    S3[run_tests.py] -->|10 simulation tests,<br/>create_booking mocked| A
```

- **Language:** English is the main language. Swedish and German are language presets, and the built-in
  `language_detection` tool switches language when the customer does.
- **Tools:** two webhook tools call Cal.com directly. The Cal.com API key is stored as an ElevenLabs workspace
  secret and referenced from the tool headers, so it never appears in the tool config or in this repo.
- **AI disclosure:** Saga introduces herself as an AI assistant in the first message, and says she is an AI if
  anyone asks (EU AI Act, article 50).
- **Handover:** ElevenLabs' built-in transfer tools need a phone line or another agent, so for web chat Saga
  collects the customer's name and email and says a colleague will reply by email.

### Cost guard

| Setting | Value |
|---|---|
| Max conversation length | 90 seconds (`conversation.max_duration_seconds`) |
| End call after silence | 10 seconds (`turn.silence_end_call_timeout`) |
| LLM | `claude-haiku-5-5`, 0.00264 USD/min in ElevenLabs' price list on 2026-11-30 |
| Voice model | `eleven_flash_v2` (ElevenLabs uses the multilingual v2.5 model for the Swedish and German presets) |

The LLM was picked from ElevenLabs' own price list (`POST /v1/convai/llm-usage/calculate`). Cheaper options were
ruled out: `gpt-5-nano` (0.00125 USD/min) is a reasoning model and slow to answer in a voice call, and
`gemini-2.5-flash-lite` is removed from ElevenLabs on 2026-11-30. `gpt-4.1-nano` costs 0.00237 USD/min, only
0.00027 USD/min less, but is weaker at tool calls.

## Run it yourself

Requirements: Python 3.10+, an ElevenLabs account and a Cal.com account.

```bash
pip install -r requirements.txt
cp .env.example .env          # add ELEVENLABS_API_KEY and CALCOM_API_KEY
python setup_calcom.py        # creates (or finds) the four tour event types
python create_agent.py        # creates the agent (or updates it), saves its id to .env and index.html
python run_tests.py           # runs the 10 test cases and writes results.md
python run_tests.py T5 T6     # runs only some tests
python run_tests.py --from <id> [<id> ...]       # rebuilds results.md from earlier runs, no new credits
```

All scripts can be run again: they update the same agent, tools, knowledge base document and tests instead of
creating new ones. Ids are kept in `ids.json`.

## Files

| File | What it is |
|---|---|
| `1_system-prompt.md` | Saga's instructions |
| `2_kunskapsbas.md` | Knowledge base: tours, prices, rules |
| `3_testfall.md` | 10 test cases with expected behaviour |
| `setup_calcom.py` | Creates the Cal.com event types |
| `create_agent.py` | Creates or updates the ElevenLabs agent |
| `run_tests.py` | Runs the simulation tests and writes `results.md` |
| `results.md` | Latest test results |
| `transcripts/` | Full transcript of every test conversation |
| `index.html` | Landing page (Swedish) with the ElevenLabs widget |

## What I would build next

- A phone number, so the handover can be a real call transfer instead of an email.
