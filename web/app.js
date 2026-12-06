const ui = {
  connection: document.querySelector("#connection-label"), voiceButton: document.querySelector("#voice-button"),
  voiceLabel: document.querySelector("#voice-label"), voiceHint: document.querySelector("#voice-hint"),
  mode: document.querySelector("#mode-label"), latency: document.querySelector("#latency-label"),
  state: document.querySelector("#state-pill"), selected: document.querySelector("#selected-ticket"),
  candidates: document.querySelector("#candidates"), draft: document.querySelector("#draft-grid"),
  missing: document.querySelector("#missing-fields"), approval: document.querySelector("#approval-panel"),
  transcript: document.querySelector("#transcript"), message: document.querySelector("#message"),
  turns: document.querySelector("#turn-count"), tools: document.querySelector("#tool-count"),
  tokens: document.querySelector("#token-count"), activity: document.querySelector("#activity-log"),
};

let sessionId, liveSocket, captureContext, captureProcessor, captureSource, microphoneStream, playbackContext;
let sampleTickets = false;
let nextPlaybackTime = 0, voiceStarted = false, lastSpeechEndedAt = 0;
let turnCount = 0, toolCount = 0;
let waitingForReply = false;
let replyComplete = false;
let leaving = false;
let needsReload = false;
const scheduledSources = new Set();
const wave = createVoiceWave(document.querySelector("#voice-wave"));
const titleLead = document.querySelector("#title-lead");
const titleFocus = document.querySelector("#title-focus");
const diagnostics = document.querySelector("#diagnostics");
const titles = {
  ready: ["readyLead", "readyFocus"], listening: ["listenLead", "listenFocus"],
  speaking: ["speakLead", "speakFocus"], reconnecting: ["reconnectLead", "reconnectFocus"],
  processing: ["processLead", "processFocus"],
};
const turn = new SpeechTurn({
  start: () => liveSocket.send(JSON.stringify({type: "activity_start"})),
  send: pcm => liveSocket.send(pcm),
  end: submitTurn,
});
let responseMs = null;
const costLabel = document.querySelector("#visit-cost");
let estimatedCost = null;
localizeScreen();

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function setMode(mode, hint) {
  const key = mode.toLowerCase();
  if (key !== document.body.dataset.mode) {
    document.body.dataset.mode = key;
    const [lead, focus] = titles[key];
    label(titleLead, lead);
    label(titleFocus, focus);
    label(ui.mode, key);
    wave.setMode(key);
  }
  if (hint) label(ui.voiceHint, hint);
}

function showMessage(key, ticket) {
  if (ticket) {
    delete ui.message.dataset.i18n;
    ui.message.textContent = translate(key, { ticket });
  } else {
    label(ui.message, key);
  }
  ui.message.classList.toggle("success", Boolean(ticket));
  ui.message.classList.remove("hidden");
}

function offerReload(message) {
  needsReload = true;
  label(ui.connection, "disconnected");
  label(ui.voiceLabel, "reloadVisit");
  ui.voiceButton.disabled = false;
  showMessage(message);
}

function renderMetrics() {
  costLabel.textContent = estimatedCost == null ? "—" : new Intl.NumberFormat(language, {
    style: "currency", currency: "USD", maximumFractionDigits: 5,
  }).format(estimatedCost);
  ui.turns.textContent = quantity(turnCount);
  ui.tools.textContent = quantity(toolCount);
  if (ui.tokens.dataset.count) ui.tokens.textContent = quantity(Number(ui.tokens.dataset.count));
  if (responseMs !== null) ui.latency.textContent = translate("latency", {time: quantity(responseMs, "millisecond")});
}

function fieldsFromComment(comment) {
  return ["work_done", "parts_used", "hours", "outcome", "followup"]
    .filter(key => comment[key] != null)
    .map(key => translate(key) + " · " + (key === "outcome" ? translate(comment[key]) : comment[key]))
    .join("\n");
}

function renderVisit(visit = {}) {
  if (visit.language && Object.hasOwn(visitMessages, visit.language) && language !== visit.language) {
    language = visit.language;
    localizeScreen();
    renderMetrics();
  }
  const state = visit.state || "IDLE";
  document.body.dataset.visit = state.toLowerCase();
  label(ui.state, state);
  delete ui.selected.dataset.i18n;
  ui.selected.textContent = visit.ticket_key || translate(visit.creating_order ? "draft_work_order" : "awaitMatch");
  const details = document.querySelector("#ticket-details");
  const order = visit.selected_order;
  details.textContent = order ? [order.summary, order.description,
    [order.status, order.priority, order.assignee].filter(Boolean).join(" · "),
    [order.site, order.asset].filter(Boolean).join(" · ")].filter(Boolean).join("\n") : "";
  details.hidden = !details.textContent;
  const activity = order?.activity;
  const history = document.querySelector("#ticket-history");
  history.hidden = !activity?.comments?.length && !activity?.error;
  const comments = document.querySelector("#ticket-comments");
  comments.replaceChildren();
  if (activity?.error) comments.textContent = translate("historyUnavailable");
  for (const comment of activity?.comments || []) {
    const item = document.createElement("p");
    item.textContent = comment.body ?? fieldsFromComment(comment);
    if (comment.truncated) item.append("…");
    comments.append(item);
  }
  if (visit.ticket_key) ui.candidates.replaceChildren();
  label(document.querySelector("#draft-heading"), visit.creating_order ? "draft_work_order" : "report");
  const fields = visit.creating_order ? ["summary", "site", "description"] : ["work_done", "parts_used", "hours", "outcome", "followup"];
  ui.draft.replaceChildren(...fields.map(field => {
    const value = visit.draft?.[field];
    const card = document.createElement("div");
    const name = document.createElement("dt"); name.textContent = translate(field);
    const content = document.createElement("dd");
    if (value == null || value === "") {
      content.textContent = "—";
      content.className = "pending";
      content.setAttribute("aria-label", translate("notCaptured"));
    } else if (field === "hours") {
      content.textContent = quantity(value, "hour");
    } else if (field === "outcome" && ["resolved", "needs_followup"].includes(value)) {
      content.textContent = translate(value);
    } else {
      content.textContent = value;
    }
    card.append(name, content); return card;
  }));
  const missing = visit.missing_fields || [];
  ui.missing.textContent = missing.length ? translate("missing", { fields: new Intl.ListFormat(language).format(missing.map(key => translate(key))) }) : "";
  ui.approval.classList.toggle("hidden", visit.state !== "READBACK");
  if (visit.state === "COMMITTED") showMessage("saved", visit.ticket_key);
}

function renderCandidates(orders) {
  ui.candidates.replaceChildren();
  if (!orders.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    label(empty, "noMatch");
    ui.candidates.append(empty);
    return;
  }
  orders.forEach((order, index) => {
    const card = document.createElement("article"); card.className = "candidate";
    const details = document.createElement("div"), key = document.createElement("strong"), summary = document.createElement("p");
    key.textContent = `${index + 1}. ${order.key}`; summary.textContent = order.summary;
    details.append(key, summary); card.append(details); ui.candidates.append(card);
  });
}

function appendTranscript(role, text, final = true) {
  if (!text) return; ui.transcript.querySelector(".empty")?.remove();
  let line = ui.transcript.querySelector(`.${role}.streaming`);
  if (!line) { line = document.createElement("article"); line.className = `${role} streaming`;
    const tag = document.createElement("span"), copy = document.createElement("p"); label(tag, role);
    copy.lang = language;
    line.append(tag, copy); ui.transcript.append(line); }
  line.querySelector("p").textContent = text;
  if (final) { line.classList.remove("streaming"); if (role === "agent") { turnCount += 1; ui.turns.textContent = quantity(turnCount); } }
  ui.transcript.scrollTop = ui.transcript.scrollHeight;
}

function addActivity(name, response) {
  ui.activity.querySelector(".empty")?.remove(); const row = document.createElement("div"); row.className = "activity-row";
  const title = document.createElement("strong"), status = document.createElement("span"); label(title, Object.hasOwn(visitMessages.en, name) ? name : "actions"); label(status, response.ok ? "done" : "blocked");
  row.append(title, status); ui.activity.prepend(row);
}

async function startSession() {
  const data = await api(`/api/sessions?language=${encodeURIComponent(language)}`, { method: "POST" });
  sessionId = data.session_id;
  sampleTickets = data.sample_tickets;
  ui.connection.dataset.provider = data.ticket_system || "Jira";
  renderVisit({ state: data.state });
  ui.voiceButton.disabled = false;
  label(ui.voiceLabel, "start");
  label(ui.connection, data.model === "local-mock-live" ? "localDemo" : sampleTickets ? "liveSample" : "liveSession");
  setMode("ready", "talkHint");
}

function connectLiveSocket() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${protocol}://${location.host}/ws/live/${sessionId}`);
  liveSocket = socket;
  socket.binaryType = "arraybuffer";
  socket.addEventListener("open", () => { if (liveSocket === socket) label(ui.connection, "connecting"); });
  socket.addEventListener("message", (event) => {
    if (liveSocket !== socket) return;
    if (event.data instanceof ArrayBuffer) {
      if (lastSpeechEndedAt) { responseMs = Math.round(performance.now() - lastSpeechEndedAt); renderMetrics(); lastSpeechEndedAt = 0; }
      waitingForReply = true;
      if (voiceStarted) stopMicrophone();
      setCaptureEnabled(false);
      setMode("speaking", "micOff");
      playPcm(event.data, 24000);
      return;
    }
    const message = JSON.parse(event.data);
    if (message.type === "ready") {
      if (message.audio_protocol !== "explicit-turns") {
        stopMicrophone();
        offerReload("incompatibleServer");
        socket.close();
        return;
      }
      if (message.usage) {
        estimatedCost = message.usage.estimated_usd;
        ui.tokens.dataset.count = message.usage.total_token_count;
        renderMetrics();
      }
      document.body.dataset.connected = "true";
      renderVisit(message.visit);
      label(ui.connection, message.model === "local-mock-live" ? "localDemo" : sampleTickets ? "liveSample" : "liveSession");
      armMicrophone();
    } else if (message.type === "input_transcript") appendTranscript("user", message.data.text, message.data.final);
    else if (message.type === "output_transcript" || message.type === "text") appendTranscript("agent", message.data.text, message.data.final !== false);
    else if (message.type === "workflow_state") renderVisit(message.data);
    else if (message.type === "tool_result") {
      toolCount += 1; ui.tools.textContent = quantity(toolCount); addActivity(message.data.name, message.data.response);
      if (message.data.name === "search_work_orders" && message.data.response.ok) renderCandidates(message.data.response.result);
      if (message.data.name === "commit_update" && message.data.response.ok && message.data.response.visit.state === "MATCHED") {
        showMessage("orderCreated", message.data.response.visit.ticket_key);
      }
      if (message.data.name === "restart_visit" && message.data.response.ok) {
        ui.candidates.replaceChildren();
        ui.message.classList.add("hidden");
      }
      if (!message.data.response.ok) {
        if (message.data.name === "search_work_orders") ui.candidates.replaceChildren();
        const code = message.data.response.code;
        showMessage(["jiraProjectAccess", "approvalRequired"].includes(code) ? code : "toolError");
      }
    } else if (message.type === "usage") {
      estimatedCost = message.data?.estimated_usd;
      const count = message.data?.total_token_count ?? message.data?.total_tokens;
      if (count != null) { ui.tokens.dataset.count = count; renderMetrics(); }
    }
    else if (message.type === "input_audio") showMessage("demoCaptured");
    else if (message.type === "interrupted") stopScheduledAudio();
    else if (message.type === "turn_complete") {
      replyComplete = true;
      resumeAfterReply();
    } else if (message.type === "error") {
      stopMicrophone();
      showMessage("serviceError");
      socket.close();
    }
  });
  socket.addEventListener("close", (event) => {
    if (liveSocket !== socket) return;
    liveSocket = null;
    document.body.dataset.connected = "false";
    setCaptureEnabled(false);
    turn.reset();
    waitingForReply = false;
    replyComplete = false;
    lastSpeechEndedAt = 0;
    stopScheduledAudio();
    label(ui.connection, "disconnected");
    if (event.code === 4404) {
      stopMicrophone();
      offerReload("expiredVisit");
    } else if (!needsReload) {
      stopMicrophone();
      setMode("ready", "talkHint");
    } else {
      label(ui.voiceLabel, "reloadVisit");
    }
  });
}

function downsampleToPcm16(input, inputRate, outputRate = 16000) {
  const ratio = inputRate / outputRate, pcm = new Int16Array(Math.round(input.length / ratio));
  for (let out = 0; out < pcm.length; out += 1) { const start = Math.round(out * ratio), end = Math.min(Math.round((out + 1) * ratio), input.length);
    let sum = 0; for (let i = start; i < end; i += 1) sum += input[i]; const sample = Math.max(-1, Math.min(1, sum / Math.max(1, end - start)));
    pcm[out] = sample < 0 ? sample * 0x8000 : sample * 0x7fff; }
  return pcm.buffer;
}

function setCaptureEnabled(enabled) {
  microphoneStream?.getAudioTracks().forEach(track => { track.enabled = enabled; });
  ui.voiceButton.classList.toggle("active", enabled);
  label(ui.voiceLabel, enabled ? "muteMic" : voiceStarted ? "stopListening" : "start");
  ui.voiceButton.disabled = !voiceStarted && waitingForReply;
  if (!enabled) wave.setLevel(0);
}

function submitTurn() {
  waitingForReply = true;
  replyComplete = false;
  lastSpeechEndedAt = performance.now();
  stopMicrophone();
  setMode("processing", "micOff");
  liveSocket.send(JSON.stringify({type: "activity_end"}));
}

function armMicrophone() {
  const enabled = voiceStarted && document.body.dataset.connected === "true";
  turn.reset();
  setCaptureEnabled(enabled);
  setMode(enabled ? "listening" : "ready", enabled ? "pauseHint" : "talkHint");
}

function resumeAfterReply() {
  if (!waitingForReply || !replyComplete || scheduledSources.size) return;
  waitingForReply = false;
  replyComplete = false;
  setCaptureEnabled(false);
  setMode("ready", "talkHint");
}

function stopMicrophone() {
  voiceStarted = false;
  turn.reset();
  if (captureProcessor) captureProcessor.onaudioprocess = null;
  captureProcessor?.disconnect();
  captureSource?.disconnect();
  microphoneStream?.getTracks().forEach(track => track.stop());
  captureContext?.close().catch(() => {});
  microphoneStream = captureContext = captureSource = captureProcessor = null;
  setCaptureEnabled(false);
  ui.voiceButton.disabled = waitingForReply;
  if (!waitingForReply) setMode("ready", "micOff");
}

async function startMicrophone() {
  playbackContext ||= new AudioContext();
  await playbackContext.resume();
  microphoneStream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  if (leaving) { stopMicrophone(); return; }
  microphoneStream.getAudioTracks().forEach(track => { track.enabled = false; });
  captureContext = new AudioContext();
  await captureContext.resume();
  captureSource = captureContext.createMediaStreamSource(microphoneStream);
  captureProcessor = captureContext.createScriptProcessor(1024, 1, 1);
  captureProcessor.onaudioprocess = (event) => {
    if (!voiceStarted || waitingForReply || liveSocket?.readyState !== WebSocket.OPEN ||
        document.body.dataset.connected !== "true") return;
    const samples = event.inputBuffer.getChannelData(0); let energy = 0; for (const sample of samples) energy += sample * sample;
    const rms = Math.sqrt(energy / samples.length);
    wave.setLevel(Math.min(1, rms * 7));
    turn.feed(downsampleToPcm16(samples, captureContext.sampleRate), rms);
  };
  captureSource.connect(captureProcessor); captureProcessor.connect(captureContext.destination); voiceStarted = true;
  diagnostics.hidden = false;
  if (document.body.dataset.connected === "true") armMicrophone();
  else {
    label(ui.voiceHint, "connecting");
    connectLiveSocket();
  }
}

function playPcm(arrayBuffer, sampleRate) {
  const pcm = new Int16Array(arrayBuffer), buffer = playbackContext.createBuffer(1, pcm.length, sampleRate), channel = buffer.getChannelData(0);
  for (let i = 0; i < pcm.length; i += 1) channel[i] = pcm[i] / 32768;
  const source = playbackContext.createBufferSource(); source.buffer = buffer; source.connect(playbackContext.destination); scheduledSources.add(source);
  source.addEventListener("ended", () => {
    scheduledSources.delete(source);
    resumeAfterReply();
  });
  nextPlaybackTime = Math.max(playbackContext.currentTime, nextPlaybackTime);
  source.start(nextPlaybackTime);
  nextPlaybackTime += buffer.duration;
}

function stopScheduledAudio() { scheduledSources.forEach((source) => { try { source.stop(); } catch (_) { /* already ended */ } }); scheduledSources.clear(); nextPlaybackTime = playbackContext?.currentTime || 0; }

ui.voiceButton.addEventListener("click", async () => {
  if (needsReload) {
    location.reload();
    return;
  }
  if (voiceStarted) {
    if (turn.state === "recording" && liveSocket?.readyState === WebSocket.OPEN) submitTurn();
    else stopMicrophone();
    return;
  }
  ui.voiceButton.disabled = true;
  ui.message.classList.add("hidden");
  label(ui.voiceHint, "openingMic");
  try {
    await startMicrophone();
  } catch (error) {
    stopMicrophone();
    showMessage(error.name === "NotAllowedError" ? "micDenied" : "micError");
  }
});
window.addEventListener("pagehide", () => {
  leaving = true;
  stopMicrophone();
  stopScheduledAudio();
  liveSocket?.close();
});
window.addEventListener("pageshow", () => { leaving = false; });
startSession().catch(() => {
  label(ui.mode, "offline");
  offerReload("serviceError");
});
