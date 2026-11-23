# Saga: a multilingual booking agent for Polar Ridge Adventures

Saga is a voice and chat agent for **Polar Ridge Adventures**, a made-up tour company in Kiruna, Swedish Lapland.
She answers questions from a knowledge base, checks available times and books tours in Cal.com, speaks English,
Swedish and German, and hands over to a human when she can't help.

Built with the [ElevenLabs Agents Platform](https://elevenlabs.io/docs/eleven-agents/overview) and the [Cal.com API v2](https://cal.com/docs/api-reference/v2/introduction).

**Talk to Saga:** TODO (link added after the agent is deployed)
**Demo page:** TODO (GitHub Pages link)

## Test results

TODO: copied from [`results.md`](results.md) after the test run.

## Architecture

```mermaid
flowchart LR
    U[Customer<br/>voice or chat] <--> W[ElevenLabs widget<br/>index.html on GitHub Pages]
    W <--> A[Saga<br/>ElevenLabs agent]
    A --- KB[(Knowledge base<br/>2_kunskapsbas.md)]
    A -->|webhook: check_availability<br/>GET /v2/slots| C[Cal.com API v2]
    A -->|webhook: create_booking<br/>POST /v2/bookings| C
    A -->|no answer / asks for a human| H[Collects name + email<br/>for a human colleague]

    subgraph scripts [Scripts in this repo]
      S1[setup_calcom.py] -->|creates 4 event types| C
      S2[create_agent.py] -->|creates or updates agent, tools,<br/>knowledge base, secret| A
      S3[run_tests.py] -->|simulate-conversation x10| A
    end
```

- **Language:** English is the main language. Swedish and German are added as language presets, and the built-in
  `language_detection` tool switches language when the customer does.
- **Tools:** two webhook tools call Cal.com directly. The Cal.com API key is stored as an ElevenLabs workspace
  secret and referenced from the tool headers, so it never appears in the tool config or in this repo.
- **Handover:** ElevenLabs' built-in transfer tools need a phone line or another agent, so for web chat Saga
  collects the customer's name and email and says a colleague will reply by email.

## Run it yourself

Requirements: Python 3.10+, an ElevenLabs account and a Cal.com account.

```bash
pip install -r requirements.txt
cp .env.example .env          # add ELEVENLABS_API_KEY and CALCOM_API_KEY
python setup_calcom.py        # creates (or finds) the four tour event types
python create_agent.py        # creates the agent, or updates it if ids.json already has one
python run_tests.py           # runs the 10 test cases and writes results.md
python run_tests.py T5 T6     # runs only some tests
```

All scripts can be run again: they update the same agent, tools and knowledge base document instead of creating new
ones. Ids are kept in `ids.json`.

## Files

| File | What it is |
|---|---|
| `1_system-prompt.md` | Saga's instructions |
| `2_kunskapsbas.md` | Knowledge base: tours, prices, rules |
| `3_testfall.md` | 10 test cases with expected behaviour |
| `setup_calcom.py` | Creates the Cal.com event types |
| `create_agent.py` | Creates or updates the ElevenLabs agent |
| `run_tests.py` | Runs the simulated conversations and writes `results.md` |
| `transcripts/` | Full transcript of every test conversation |
| `index.html` | Demo page with the ElevenLabs widget |

## What I would build next

TODO
