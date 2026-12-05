// Draw the same contour at different phases to form a folded ribbon of sound.
function createVoiceWave(canvas) {
  const context = canvas.getContext("2d");
  if (!context) return { setMode() {}, setLevel() {} };

  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  let width = 0;
  let height = 0;
  let mode = "ready";
  let level = 0;
  let phase = 0;
  let frame = 0;
  let previousTime = 0;
  let gradient;

  function draw(time) {
    frame = 0;
    if (!width || !height || document.hidden) return;
    const active = mode === "listening" || mode === "speaking";
    const moving = active && !reducedMotion.matches;
    if (moving && time - previousTime < 32) {
      frame = requestAnimationFrame(draw);
      return;
    }
    if (moving) phase += Math.min(time - previousTime, 50) * (mode === "speaking" ? .0015 : .00085);
    previousTime = time;

    context.clearRect(0, 0, width, height);
    context.strokeStyle = gradient;
    context.lineWidth = Math.max(.65, width / 1150);
    const amplitude = moving && mode === "listening" ? 1 + .2 * level : 1;
    const segments = Math.ceil(width / 5);
    for (let strand = 0; strand < 58; strand++) {
      const t = strand / 57;
      context.beginPath();
      for (let i = 0; i <= segments; i++) {
        const x = i / segments;
        const theta = x * 9.8 + phase;
        const carrier = .19 * Math.sin(theta - .7 + t * 1.35);
        const fold = .185 * Math.sin(theta * 1.54 + t * 3.1 - 1.3);
        const spread = (t - .5) * .15 * Math.cos(theta * .58);
        const envelope = .58 + .42 * Math.sin(Math.PI * x);
        const y = height * (.52 + amplitude * envelope * (carrier + fold + spread));
        if (i === 0) context.moveTo(0, y);
        else context.lineTo(x * width, y);
      }
      context.stroke();
    }
    if (moving) frame = requestAnimationFrame(draw);
  }

  function redraw() {
    cancelAnimationFrame(frame);
    previousTime = 0;
    frame = requestAnimationFrame(draw);
  }

  function resize() {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    const scale = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    context.setTransform(scale, 0, 0, scale, 0, 0);
    gradient = context.createLinearGradient(0, 0, width, 0);
    gradient.addColorStop(0, "rgba(184, 235, 255, .12)");
    gradient.addColorStop(.18, "rgba(196, 235, 255, .37)");
    gradient.addColorStop(.45, "rgba(220, 229, 255, .52)");
    gradient.addColorStop(.72, "rgba(247, 226, 255, .38)");
    gradient.addColorStop(1, "rgba(224, 194, 255, .16)");
    redraw();
  }

  new ResizeObserver(resize).observe(canvas);
  reducedMotion.addEventListener("change", redraw);
  document.addEventListener("visibilitychange", redraw);
  return {
    setLevel(value) { level = value; },
    setMode(value) {
      if (mode === value) return;
      mode = value;
      redraw();
    },
  };
}
