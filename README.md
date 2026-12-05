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

