# Voice2Ticket

Voice2Ticket turns a spoken field-service report into a ticket update. It is
designed for technicians speaking English, Hindi, Kannada, Tamil, Telugu or
Malayalam, including conversations mixed with English. The screen starts in a
supported browser language and falls back to English. A technician can say
“Speak Malayalam” during a live visit to switch the screen and spoken replies.
The selected ticket and draft carry over. A language change during read-back
requires a new read-back before approval.

For a localized preview, open the workspace with `?lang=en`, `?lang=hi`,
`?lang=kn`, `?lang=ta`, `?lang=te` or `?lang=ml`. Local mock mode can preview
each interface. Use Gemini 3.8 Live for a spoken visit across all six languages.

The safety rule is enforced in application code: no connector may write to a
ticket until the staged update has been read back and the technician's very
next utterance is an unambiguous approval.

## Create a work order by voice

To open a work order, press **Talk** and say “Create a work order for a leaking pump at the Indiranagar site.” The assistant collects the title and site, reads them back, and asks whether to create the order. Press **Talk** again and answer in your own words. For example, “That covers it, let’s get it logged” approves the draft. “Hang on, that’s the Whitefield site” corrects it. After approval, Jira assigns the issue key and the app selects the new order for the visit. The configured project must support the Task issue type and the Jira identity must have Create Issues permission.

The same conversation works for saving visit reports. For replies the app cannot recognize locally, it sends the completed reply and the proposed action to Gemini for interpretation. In Google Cloud mode this uses `APPROVAL_MODEL` (default `gemini-3.5-flash-lite`) at `APPROVAL_LOCATION` (default `global`). Live audio continues to use `GOOGLE_CLOUD_LOCATION`. The session usage panel measures Live audio model usage only.

## Deploy on Vercel

Jira and sample tickets are the defaults. To connect ServiceNow FSM, Salesforce Field Service, ServiceTitan, Jobber, Simpro or Zoho FSM, see the [connector setup and sandbox checks](docs/fsm-connectors.md).

The frontend, FastAPI endpoints and live voice WebSocket run together in one Vercel project. Hosted visits use PostgreSQL so a new function instance can resume the same draft. Local development uses memory unless a database URL is configured.

1. Import [kskavin3/voice2ticket](https://github.com/kskavin3/voice2ticket) in [Vercel New Project](https://vercel.com/new). Select the repository root and the **FastAPI** framework preset. Keep the default build and output settings and enable **Fluid compute** for WebSockets.
2. Provision PostgreSQL, for example Neon from Vercel Marketplace. The first visit initializes the table automatically when the database role has schema creation permission. For a restricted runtime role, provision the table separately with [scripts/vercel-schema.sql](scripts/vercel-schema.sql) and grant the role SELECT, INSERT, and UPDATE on it. Set **VOICE2TICKET_DATABASE_URL** to its **direct, unpooled** connection string with SSL enabled. A connected integration that supplies **DATABASE_URL_UNPOOLED** also works. The app holds a session-level database lock while the voice socket is open. Budget one direct connection per active socket. Use a separate database or branch for previews.
3. Choose a voice backend in **Project Settings → Environment Variables**. For a first smoke test, use `LIVE_BACKEND=mock` and leave the Jira settings empty. For real speech, use one of the configurations below. Enter credentials as sensitive, server-side values.

   | Voice service | Environment variables |
   | --- | --- |
   | Google Cloud Agent Platform (same mode as the local live preview) | `LIVE_BACKEND=agent_platform`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, and `LIVE_MODEL` from your working setup. Configure Google Application Default Credentials through your hosting identity, or supply the authorized service account JSON as the sensitive value of `GOOGLE_SERVICE_ACCOUNT_JSON`. |
   | Gemini Developer API | `LIVE_BACKEND=developer`, `GEMINI_API_KEY`, and `LIVE_MODEL` set to a Live audio model available to that key. |

4. For real tickets, configure deployment protection for the intended audience across both production and previews before adding `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, and `JIRA_PROJECT_KEY`. The app uses one Jira identity for visitors. Use a dedicated test project for previews. Scope variables to the intended Vercel environment, then deploy or redeploy after changing them.
5. Open `/health` and check for `{"status":"ok"}`. Open the homepage, allow microphone access and press **Talk**. Mock mode acknowledges captured audio. In live mode search for a known work order, review a draft, and approve a test report. Verify it in Jira under **Activity → Comments**. If the function duration ends mid-visit, press **Talk** in the same tab to reconnect. Request a fresh read-back before approving. Reloading the page starts a new visit.

The database contains visit details and action history. Restrict database access and set retention for the deployment. [Vercel FastAPI deployment guide](https://vercel.com/docs/frameworks/backend/fastapi) · [Vercel WebSocket lifecycle](https://vercel.com/docs/functions/websockets)

## Development

Requires Python 3.11 or newer.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\python -m unittest discover -s tests -v
```

Copy `.env.example` to `.env` when external services are added. Never commit
the resulting `.env` file.

Run the local API with its credential-free demo connector:

```powershell
.venv\Scripts\voice2ticket
```

Then open `http://127.0.0.1:8000`. Press **Talk** to capture one spoken request. The display
shows ticket matches, captured fields, the approval gate, transcripts, latency,
usage, and tool activity, but contains no data-entry controls.

Once the mic detects speech, three consecutive seconds of quiet submit that
utterance once. Speaking again before the cutoff continues the same request.
The browser releases the microphone at submission and finishes playing the reply.
Press **Talk** again to answer or approve. Turning the mic off while speaking
submits the current utterance immediately. Initial silence submits
nothing. Mock mode acknowledges audio receipt. The configured Gemini Live
backend interprets the request and calls the visit tools.

## Live audio

The default local service uses an in-memory work-order connector and mock Live
backend, so it runs without credentials. The browser already captures mono
audio, downsamples it to raw 16-bit 16 kHz PCM, streams it over the application
WebSocket, and plays 24 kHz PCM responses.

To enable Gemini Enterprise Agent Platform, install the optional SDK and run
with an environment file:

```powershell
.venv\Scripts\python -m pip install -e ".[gemini,dev]"
.venv\Scripts\python -m uvicorn voice2ticket.api:app --env-file .env
```

Set `LIVE_BACKEND=agent_platform`, `GOOGLE_CLOUD_PROJECT`,
`GOOGLE_CLOUD_LOCATION`, and `LIVE_MODEL` in `.env`. Application Default
Credentials must already be configured with `gcloud auth application-default
login`. Jira is selected automatically when all three Jira credentials are
present; otherwise the synthetic in-memory connector is used.

Run `python scripts/smoke_live.py --backend agent_platform` in the project
environment to check for a complete cloud audio reply using a synthetic prompt.
This uses the configured cloud project and incurs Live API usage.

The JSON visit-edit endpoints and WebSocket text input are demo controls, enabled
only with both the mock voice backend and in-memory tickets. Live visits use
the audio WebSocket for ticket actions. An open visit has one writer. Reconnecting
after a pending read-back requires hearing the draft again.

The usage panel reports per-session token totals. The session usage endpoint
(`GET /api/sessions/{id}/usage`) also retains the model's response-level token
breakdowns. For regional Gemini 3.8 Live, the displayed USD estimate uses the
standard published audio and text rates, including text reasoning tokens.
The estimate is unavailable when token details or applicable rates are missing.
[Google Cloud pricing](https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing)

For real writes the Jira account needs project access and permission to edit
issues, add comments, and transition issues. Each approved report and its
retry marker are saved in one issue edit. If the transition fails, retrying
the same draft resumes the transition.

To create the fictional Jira demo work orders once (safe to rerun):

```powershell
.venv\Scripts\python scripts\seed_jira.py
```

