# Voice2Ticket

Voice2Ticket lets a field technician find a work order, describe a site visit, and file the report in Jira by speaking. The assistant reads the draft aloud before saving it. The technician can correct a quantity, change languages, or approve in their own words. **Talk** is the only input control for the visit.

The voice conversation and interface support **English, Hindi, Kannada, Tamil, Telugu, and Malayalam**, including Kannada–English and Tamil–English speech. The browser shows the transcript, ticket history, report fields, and save status as the visit progresses.

[Open the hosted demo](https://voice2ticket-deploy.vercel.app/) · [Run locally](#run-locally) · [Configure live voice and Jira](#configure-live-voice-and-jira) · [Deploy on Vercel](#deploy-on-vercel) · [Additional FSM connectors](#additional-fsm-connectors)

## A field visit, start to finish

| Step | What the technician can say | What the app does |
| --- | --- | --- |
| Find a job | “Find work order one twenty-three” or “Find the water pump at Indiranagar” | Searches open orders in the configured project. A unique match opens with its issue details and recent visible comments. For multiple matches, the assistant asks which one to open. |
| Report the visit | “I replaced two couplings, spent an hour on site, and the pump is running again.” | Stages the work done, parts used, hours, and outcome. If the job needs follow-up, it asks for the next step. Quantities requested on the ticket are kept separate from parts actually used. |
| Correct a detail | “Actually, it was three couplings.” | Revises the draft and reads back the corrected report. |
| Approve | “That’s right, go ahead and save it.” | Checks the next spoken turn against the current draft, files the report, and reports the result. |
| Create a new order | “Create a work order for a leaking pump at Whitefield.” | Collects a title, site, and optional description. After read-back and approval, it creates a Jira Task and selects the returned issue for the visit. |

Press **Talk** once per turn. After speech begins, three continuous seconds of quiet end the turn, submit the audio once, and release the microphone. Speaking before the cutoff extends the turn. Pressing the button again while recording submits it early. Initial silence sends no request. The mic stays off during the reply and opens again on the next **Talk** press.

Say “Speak Kannada” mid-visit to change both the screen and spoken replies while keeping the ticket and draft. The initial language follows the browser preference, with English as the fallback. To preview a language, set the `lang` query parameter to `en`, `hi`, `kn`, `ta`, `te`, or `ml`, for example `/?lang=kn`.

## Run locally

Use Python 3.11 or newer. The repository selects Python 3.12 for deployment. The frontend is plain HTML, CSS, and JavaScript served by FastAPI. Node.js is used only for the JavaScript tests.

Clone the repository and open its directory.

```sh
git clone https://github.com/kskavin3/voice2ticket.git
cd voice2ticket
```

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m uvicorn voice2ticket.api:app --env-file .env
```

**macOS or Linux**

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
test -f .env || cp .env.example .env
python -m uvicorn voice2ticket.api:app --env-file .env
```

Open the [local workspace](http://127.0.0.1:8000), allow microphone access, and press **Talk**. The example configuration starts in **Local demo** with 12 fictional work orders. Mock voice acknowledges audio receipt. For a spoken search and reply, enable either Gemini backend below. Leave the Jira token empty to try live voice against sample tickets. [Environment template](.env.example)

## Configure live voice and Jira

Set these values in the local `.env` file or in the hosting environment. Restart the local server after editing the file. Voice and ticket configuration are independent.

| Setting | Used for |
| --- | --- |
| `LIVE_BACKEND` | `mock` for the local audio check, `agent_platform` for Gemini on Google Cloud, or `developer` for the Gemini Developer API. |
| `LIVE_MODEL` | A Live audio model available to the chosen account and region. This build defaults to `gemini-3.8-live`. |
| `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` | Google Cloud project ID and Live model region for `agent_platform`. The default region is `us-central1`. |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Optional sensitive server-side value containing the service account JSON. Google Cloud mode otherwise uses Application Default Credentials (ADC). For local user ADC, run `gcloud auth application-default login`. |
| `GEMINI_API_KEY` | Server-side API key for `developer` mode. |
| `APPROVAL_MODEL`, `APPROVAL_LOCATION` | The secondary model interprets natural approval replies that local recognition cannot decide. Defaults are `gemini-3.5-flash-lite` and `global`. The location applies to Google Cloud mode. |
| `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | Set all three to select Jira Cloud. The default ticket backend is the in-memory sample connector. Use the email belonging to the token owner. |
| `JIRA_PROJECT_KEY` | Project to search and write to. Defaults to `FIELD`. |
| `VOICE2TICKET_DATABASE_URL` | Direct PostgreSQL connection string. Required on Vercel. `DATABASE_URL_UNPOOLED` is also accepted. Local sessions use memory when neither is set. |

For a personal unscoped Jira token, use `https://YOUR-SITE.atlassian.net`. For a scoped token, use `https://api.atlassian.com/ex/jira/YOUR_CLOUD_ID`. The connector appends the REST paths to this base. Keep credentials in the server environment. [Atlassian token guide](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/) · [Google Cloud local credentials](https://docs.cloud.google.com/docs/authentication/set-up-adc-local-dev-environment)

### What gets stored in Jira

- **Search and history.** The connector uses Jira Cloud REST v3 and JQL to find up to three open matches by title number, site, asset, or symptom. A title such as `Work Order - 123` can belong to any Jira issue key. The first lookup loads up to 20 recent visible comments, limited to 3,000 characters each.
- **Visit reports.** An approved report appears under **Activity → Comments** with work done, parts used, hours, outcome, follow-up when needed, and the spoken approval. Hours and parts are recorded in the report. Jira time tracking and inventory are separate.
- **Status and retries.** The target is `Done` for a resolved visit or `In Progress` for follow-up. The connector stores the comment and an operation marker in the same issue edit. If the transition fails after the edit, a retry of that visit can finish the transition without adding a second report.
- **Project setup.** The Jira identity needs Browse Projects, visibility of the relevant issues and comments, Create Issues, Edit Issues, Add Comments, and Transition Issues for the corresponding actions. Scoped tokens also need access to the REST operations the connector uses, including issue properties. Enable the `Task` issue type for creation and make the target statuses reachable in the project's workflow. [Jira connector source](src/voice2ticket/connectors/jira.py)

## How the build works

```mermaid
flowchart LR
    B["Browser mic, transcript and speaker"] <-->|"Audio and visit events"| A["FastAPI WebSocket"]
    A <-->|"Streaming audio and tool calls"| G["Gemini Live"]
    A --> W["Visit workflow and spoken approval"]
    W -->|"Read orders and write approved changes"| J["Jira Cloud or sample tickets"]
    W --> S["Visit state and action log"]
    S --> P["Memory locally or PostgreSQL"]
```

The browser streams mono 16-bit PCM at 16 kHz and plays the assistant's 24 kHz audio. The server runs the tools for ticket lookup, history, drafting, read-back, and commit. Approval comes from the technician's next captured utterance. A correction, refusal, ambiguous reply, or language change during read-back requires a fresh read-back. The shared Jira identity and Google credentials stay on the server.

| Code | Responsibility |
| --- | --- |
| [web/](web/) | Talk button, silence detection, playback, six language packs, transcript, and visit notes. |
| [api.py](src/voice2ticket/api.py) and [live_websocket.py](src/voice2ticket/live_websocket.py) | Serve the UI, create visits, and bridge the browser WebSocket to a live session. |
| [live.py](src/voice2ticket/live.py) and [voice_tools.py](src/voice2ticket/voice_tools.py) | Gemini clients, tool declarations, spoken turn handling, and approval interpretation. |
| [session.py](src/voice2ticket/session.py) and [workflow.py](src/voice2ticket/workflow.py) | Required fields, revision tracking, read-back, approval, and ticket writes. |
| [connectors/](src/voice2ticket/connectors/) | Shared work-order model, in-memory sample tickets, and Jira REST adapter. |
| [store.py](src/voice2ticket/store.py), [action_log.py](src/voice2ticket/action_log.py), and [usage.py](src/voice2ticket/usage.py) | Session persistence, one writer per visit, tool results and timings, and model usage. |

### Session diagnostics

| Endpoint | What it returns |
| --- | --- |
| `GET /health` | Process health. Use a ticket search to verify Jira access. |
| `POST /api/sessions?language=kn` | A new visit ID, initial state, voice model, and sample-ticket indicator. |
| `WS /ws/live/{id}` | Bidirectional audio, transcripts, tool activity, and visit updates. |
| `GET /api/sessions/{id}` | Selected order, active language, state, and staged draft. |
| `GET /api/sessions/{id}/logs` | Tool arguments, results, errors, and elapsed time for diagnosis. |
| `GET /api/sessions/{id}/usage` | Live token totals and per-response breakdowns. For regional Google Cloud `gemini-3.8-live`, the app estimates USD cost when usage metadata is complete. Approval-model calls and hosting are outside that estimate. |

The activity panel shows which actions succeeded or were blocked. Individual tool durations are in the logs. JSON visit-edit controls and WebSocket text input are enabled only for mock voice with sample tickets. [Local API explorer](http://127.0.0.1:8000/docs) · [Google Cloud model pricing](https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing)

## Deploy on Vercel

1. Import the repository into Vercel, select the repository root and the **FastAPI** preset, and enable **Fluid compute** for WebSockets. The Python entry point is [src/main.py](src/main.py). [Vercel FastAPI guide](https://vercel.com/docs/frameworks/backend/fastapi) · [WebSocket lifecycle](https://vercel.com/docs/functions/websockets)
2. Provision PostgreSQL, for example with Neon. In **Project Settings → Environment Variables**, set `VOICE2TICKET_DATABASE_URL` to the direct, unpooled connection string with SSL enabled. Each active voice socket holds one database connection and an advisory lock. The first visit creates the table if the database role can create it. Alternatively, provision it with the [SQL schema](scripts/vercel-schema.sql) and grant the runtime role `SELECT`, `INSERT`, and `UPDATE`.
3. Add the voice and Jira settings to the intended Vercel environment. Production and previews can use separate databases and Jira projects. All visitors to a deployment use its configured Jira identity, so restrict access to that deployment before connecting real tickets. The database contains visit details and action history.
4. Deploy or redeploy after changing environment variables. Check `/health`, then use **Talk** to find a known open ticket. For an end-to-end write check, approve a report on a test ticket and verify the comment and status in Jira. If the socket expires mid-visit, press **Talk** in the same tab to reconnect. A pending read-back must be heard again. Reloading the page starts a new visit.

## Additional FSM connectors

The `main` branch runs Jira Cloud and the in-memory ticket backend. The published `codex/fsm-connectors` branch adds six opt-in adapters. Each implements work-order search, history, creation using configured site defaults, and approved visit reports. Automated tests use provider-shaped responses. Live acceptance testing is pending for all six vendors.

| Connector | Where the visit report is filed |
| --- | --- |
| ServiceNow FSM | Work notes on the work order |
| Salesforce Field Service | Internal feed post on the WorkOrder |
| ServiceTitan | Job note |
| Jobber | Job note through its versioned GraphQL API |
| Simpro | Company job note |
| Zoho FSM | Note on the Work Order |

On that branch, `VOICE2TICKET_FSM_CONFIG` points to a server-side JSON file. If two systems return the same job number, the technician selects the source by voice. Later reads and writes stay with that source. The adapters record hours, parts, and outcome in the native note. Scheduling, stock movements, invoicing, and native status changes are separate workflows. [Connector branch](https://github.com/kskavin3/voice2ticket/tree/codex/fsm-connectors) · [Provider setup and sandbox checks](https://github.com/kskavin3/voice2ticket/blob/codex/fsm-connectors/docs/fsm-connectors.md)

The prototype roadmap also proposes running speech processing on the technician’s phone with Gemma. That work is planned. Both live voice backends in this repository use cloud inference.

## Tests and troubleshooting

Run the tests from the repository root after installing the `dev` extra. On macOS or Linux, use `python` from the activated environment in place of the Windows executable.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --test tests/test_i18n.cjs tests/test_speech_turn.cjs
```

The suites cover Jira requests and retries, voice approvals, microphone timing, translations, and session persistence. Set `V2T_TEST_DATABASE_URL` to a **disposable PostgreSQL database** to include the cross-instance locking test. Run the optional scripts below with your virtual environment’s Python.

- `python scripts/smoke_live.py --backend agent_platform` checks for a complete audio reply using your configured cloud project. Use `--backend developer` for the API-key path. This consumes Live API usage and accesses no tickets. [Audio smoke test](scripts/smoke_live.py)
- `python scripts/seed_jira.py` creates 12 fictional issues in the configured Jira project and skips matching seeded summaries on reruns. Run it in the project you intend to populate. [Jira demo seed](scripts/seed_jira.py)

| Symptom | What to check |
| --- | --- |
| The UI says **Local demo** or **Live voice · Sample tickets** | Local demo means mock voice is active. The sample-tickets badge means Gemini is active and the app is using in-memory orders. Check all three Jira connection variables in the deployed environment. |
| Jira reports `401` or a scope mismatch | Check the token owner, token type, base URL, scopes, and the environment where the token was set. For a visible project with missing results, check the project key, Browse Projects permission, and whether the issue is still open. |
| The report remains a draft after approval | Let the full read-back finish, press **Talk**, and approve or correct it in a new turn. If saving still fails, inspect the visit logs for the failed tool and Jira response. |
| Voice service unavailable | On Vercel, first check whether a session can be created with the configured direct database URL. If session creation succeeds, check the WebSocket, cloud credentials, Live model access, and microphone permission. |
