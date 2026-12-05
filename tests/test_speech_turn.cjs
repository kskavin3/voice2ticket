const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../web/speech-turn.js"), "utf8");
const SpeechTurn = vm.runInNewContext(source + "\nSpeechTurn");

test("initial quiet and an isolated click do not submit any audio", () => {
  const unexpected = () => assert.fail("empty turn");
  const turn = new SpeechTurn({start: unexpected, send: unexpected, end: unexpected});
  const chunk = new ArrayBuffer(640); // 20 ms
  turn.feed(chunk, 0.2);
  for (let i = 0; i < 200; i++) turn.feed(chunk, 0.001);
  assert.equal(turn.state, "armed");
});

test("a resumed phrase resets the 3-second deadline and submits only once", () => {
  const events = [];
  const turn = new SpeechTurn({
    start: () => events.push("start"),
    send: pcm => events.push(pcm),
    end: () => events.push("end"),
  });
  const voice = new ArrayBuffer(640);
  const quiet = new ArrayBuffer(640);
  function feed(chunk, rms, count) {
    for (let i = 0; i < count; i++) turn.feed(chunk, rms);
  }
  feed(quiet, 0, 20);
  feed(voice, 0.08, 2);
  assert.equal(events[0], "start");
  assert.ok(events.indexOf(quiet) < events.indexOf(voice)); // leading syllable buffer
  feed(quiet, 0, 149);
  feed(voice, 0.04, 1);
  feed(quiet, 0, 149);
  assert.equal(turn.state, "recording"); // 2980 ms
  feed(quiet, 0, 1);
  assert.equal(events.at(-1), "end");
  const finalSize = events.length;
  feed(voice, 0.1, 200);
  assert.equal(events.length, finalSize);
  turn.reset();
  feed(voice, 0.06, 5);
  feed(quiet, 0, 150);
  assert.deepEqual(events.filter(value => typeof value === "string"), ["start", "end", "start", "end"]);
});

test("one Talk press captures one turn and another press is required after playback", async () => {
  const track = {enabled: true, stop() { this.enabled = false; }};
  const stream = {getAudioTracks: () => [track], getTracks: () => [track]};
  let requests = 0, pressTalk;
  const socket = {sent: [], send(raw) { this.sent.push(JSON.parse(raw)); }};
  const document = {
    body: {dataset: {connected: "true"}},
    querySelector: () => ({classList: {toggle() {}, add() {}}, addEventListener(name, fn) { if (name === "click") pressTalk = fn; }}),
  };
  const context = vm.createContext({
    document, track, socket, performance, clearTimeout,
    navigator: {mediaDevices: {getUserMedia: async () => { requests++; return stream; }}},
    AudioContext: class {
      async resume() {} async close() {}
      createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
      createScriptProcessor() { return {connect() {}, disconnect() {}}; }
    },
    window: {addEventListener() {}},
    createVoiceWave: () => ({setMode() {}, setLevel() {}}),
    label() {}, localizeScreen() {}, language: "en", fetch: () => new Promise(() => {}),
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  run(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"));
  run("liveSocket = socket");
  await pressTalk();
  assert.equal(track.enabled, true);
  run("submitTurn()");
  assert.equal(track.enabled, false);
  assert.deepEqual(socket.sent, [{type: "activity_end"}]);
  run("resumeAfterReply()");
  assert.equal(track.enabled, false);
  run('scheduledSources.add("reply"); replyComplete = true; resumeAfterReply()');
  assert.equal(track.enabled, false);
  run("scheduledSources.clear(); resumeAfterReply()");
  assert.equal(track.enabled, false);
  assert.equal(run("microphoneStream"), null);
  assert.equal(run("voiceStarted"), false);
  assert.equal(run("ui.voiceButton.disabled"), false);
  assert.equal(document.body.dataset.mode, "ready");
  assert.equal(requests, 1);
  await pressTalk();
  assert.equal(requests, 2);
  assert.equal(track.enabled, true);
});

test("an outdated voice server or a lost visit releases the mic and offers a working reload", async () => {
  for (const [code, expected] of [[1000, "incompatibleServer"], [4404, "expiredVisit"]]) {
    const nodes = new Map();
    const handlers = {};
    let click, reloads = 0;
    const document = {
      body: {dataset: {connected: "false"}},
      querySelector(selector) {
        if (!nodes.has(selector)) nodes.set(selector, {
          classList: {add() {}, remove() {}, toggle() {}},
          addEventListener(name, callback) { if (name === "click") click = callback; },
        });
        return nodes.get(selector);
      },
    };
    const track = {enabled: true, stop() { this.stopped = true; }};
    const context = vm.createContext({
      document, track, clearTimeout, language: "en", localizeScreen() {},
      label(node, key) { node.label = key; },
      location: {protocol: "http:", host: "localhost", reload() { reloads++; }},
      WebSocket: class {
        addEventListener(name, callback) { handlers[name] = callback; }
        close() { this.closed = true; }
      },
      window: {addEventListener() {}, setTimeout() { assert.fail("unexpected reconnect"); }},
      createVoiceWave: () => ({setMode() {}, setLevel() {}}),
      fetch: () => new Promise(() => {}),
    });
    const run = code => vm.runInContext(code, context);
    run(source);
    run(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"));
    run(`voiceStarted = true;
         microphoneStream = {getAudioTracks: () => [track], getTracks: () => [track]};
         connectLiveSocket();`);
    if (code === 1000) {
      handlers.message({data: JSON.stringify({type: "ready", model: "local-mock-live"})});
      assert.equal(run("liveSocket.closed"), true);
    }
    handlers.close({code});
    assert.equal(track.stopped, true);
    assert.equal(nodes.get("#message").label, expected);
    assert.equal(nodes.get("#voice-label").label, "reloadVisit");
    assert.equal(nodes.get("#voice-button").disabled, false);
    await click();
    assert.equal(reloads, 1);
  }
});
