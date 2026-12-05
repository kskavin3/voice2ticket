// Measure silence in captured audio time so main-thread scheduling delays don't
// split a phrase. Keep a short local lead-in for quiet initial consonants.
class SpeechTurn {
  constructor({ start, send, end }) {
    this.start = start;
    this.send = send;
    this.end = end;
    this.reset();
  }

  reset() {
    this.state = "armed";
    this.quietMs = 0;
    this.onsetMs = 0;
    this.noiseFloor = 0.002;
    this.leadIn = [];
  }

  feed(pcm, rms) {
    if (this.state === "submitted") return;
    const durationMs = pcm.byteLength / 32; // mono PCM16 at 16 kHz
    const threshold = Math.max(0.008, this.noiseFloor * 3);
    if (this.state === "armed") {
      this.leadIn.push(pcm);
      if (this.leadIn.length > Math.ceil(240 / durationMs)) this.leadIn.shift();
      if (rms < threshold) this.noiseFloor += 0.04 * (rms - this.noiseFloor);
      this.onsetMs = rms >= threshold ? this.onsetMs + durationMs : 0;
      if (this.onsetMs < 32) return;
      this.state = "recording";
      this.start();
      this.leadIn.forEach(chunk => this.send(chunk));
      this.leadIn = [];
      return;
    }

    this.send(pcm);
    this.quietMs = rms >= threshold * 0.7 ? 0 : this.quietMs + durationMs;
    if (this.quietMs >= 3000) {
      this.state = "submitted";
      this.end();
    }
  }
}
