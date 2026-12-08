// The home page's sample run, played like a short film.
//
// The page is served with a still frame (it reads fine without JavaScript). While the
// window is on screen, this plays the run from the start: each stage turns active, then
// done; the bar fills; the must-haves come in one by one; the score counts up to 82;
// the run lands on "Ready for your review", rests, and plays again.
//
// Smooth on any device: only opacity and transform move (the Web Animations API and CSS
// transitions, composited by the GPU), plus a 96 px score arc. Nothing plays off screen
// or in a background tab, and under reduced motion the still frame simply stays. Text
// is only ever set with textContent. Inline style attributes would break the CSP; the
// CSSOM (element.style) and element.animate() are allowed.
(() => {
  "use strict";

  const root = document.querySelector("[data-demo]");
  if (!root || !("animate" in root)) return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const steps = [...root.querySelectorAll("[data-demo-step]")];
  const status = root.querySelector("[data-demo-status]");
  const count = root.querySelector("[data-demo-count]");
  const bar = root.querySelector("[data-demo-bar]");
  const arc = root.querySelector("[data-demo-ring] .value");
  const score = root.querySelector("[data-demo-score]");
  const reqs = [...root.querySelectorAll("[data-demo-req]")];
  const bloom = document.querySelector("[data-demo-bloom]");
  if (!steps.length || !status || !count || !bar || !arc || !score) return;

  const EASE = "cubic-bezier(0.16, 1, 0.3, 1)";
  const SCORE = Number(score.dataset.score) || 82;
  const BLANK = " ";
  const TOTAL = steps.length;
  let play = 0; // bumped to stop a running film
  let onScreen = false;

  // A step of the film: waits, unless the film was stopped meanwhile.
  const wait = (ms, id) =>
    new Promise((resolve, reject) => {
      window.setTimeout(() => (id === play ? resolve() : reject(new Error("stopped"))), ms);
    });

  function say(text) {
    if (status.textContent === text) return;
    status.textContent = text;
    status.animate(
      [
        { opacity: 0, transform: "translateY(4px)" },
        { opacity: 1, transform: "none" },
      ],
      { duration: 450, easing: EASE },
    );
  }

  function progress(done, fraction) {
    count.textContent = `${done} of ${TOTAL}`;
    bar.style.transform = `scaleX(${fraction})`;
  }

  // A stage's state and its line under the title. A new line rises in (.step-detail's
  // own animation); every stage keeps a line, so nothing below it moves.
  function stage(i, state, text) {
    const li = steps[i];
    li.dataset.state = state;
    const old = li.querySelector(".step-detail");
    const line = text || BLANK;
    if (!old || old.textContent === line) return;
    const next = document.createElement("p");
    next.className = "step-detail";
    next.textContent = line;
    old.replaceWith(next);
  }

  function ring(value) {
    arc.setAttribute("stroke-dasharray", `${value} 100`);
    arc.style.opacity = value ? "1" : "0";
  }

  // The score counts up while its arc sweeps round, in the same 1.4 s.
  function countUp() {
    const duration = 1400;
    const start = performance.now();
    arc.style.opacity = "1";
    arc.animate([{ strokeDasharray: "0 100" }, { strokeDasharray: `${SCORE} 100` }], {
      duration,
      easing: EASE,
    });
    arc.setAttribute("stroke-dasharray", `${SCORE} 100`);
    const tick = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(2, -10 * t); // the same ease-out-expo
      score.textContent = String(Math.round(SCORE * (t === 1 ? 1 : eased)));
      if (t < 1) window.requestAnimationFrame(tick);
    };
    window.requestAnimationFrame(tick);
    score.animate([{ transform: "scale(0.85)" }, { transform: "scale(1.08)" }, { transform: "none" }], {
      duration: 900,
      easing: EASE,
    });
  }

  function reset() {
    root.dataset.phase = "run";
    steps.forEach((_, i) => stage(i, "pending", ""));
    say("Starting…");
    progress(0, 0.02);
    ring(0);
    score.textContent = "–";
    reqs.forEach((r) => r.setAttribute("data-off", ""));
  }

  // The whole frame fades out and back in between passes. The end value is set on the
  // element too, so nothing flashes when the animation ends.
  async function fadeTo(to, id) {
    const anim = root.animate([{ opacity: to ? 0 : 1 }, { opacity: to }], {
      duration: 400,
      easing: "ease",
    });
    root.style.opacity = String(to);
    await anim.finished;
    if (id !== play) throw new Error("stopped");
  }

  async function film(id) {
    await fadeTo(0, id);
    reset();
    await fadeTo(1, id);
    await wait(600, id);

    // 1. Read the job
    stage(0, "active", steps[0].dataset.active);
    say("Reading the job");
    progress(0, 0.1);
    await wait(1700, id);
    stage(0, "done", steps[0].dataset.done);
    progress(1, 0.2);
    await wait(600, id);

    // 2. Match your evidence: the must-haves come in one by one, then the score.
    stage(1, "active", steps[1].dataset.active);
    say("Matching your evidence");
    progress(1, 0.28);
    for (const req of reqs) {
      await wait(480, id);
      req.removeAttribute("data-off");
    }
    await wait(500, id);
    stage(1, "done", steps[1].dataset.done);
    progress(2, 0.4);
    countUp();
    await wait(1100, id);

    // 3. Check for deal-breakers
    stage(2, "active", steps[2].dataset.active);
    say("Checking for deal-breakers");
    progress(2, 0.48);
    await wait(1400, id);
    stage(2, "done", steps[2].dataset.done);
    progress(3, 0.6);
    await wait(600, id);

    // 4. Tailor your resume
    stage(3, "active", steps[3].dataset.active);
    say("Tailoring your resume");
    progress(3, 0.7);
    await wait(2300, id);
    stage(3, "done", steps[3].dataset.done);
    progress(4, 0.82);
    await wait(600, id);

    // 5. Ready for the user: the run lands, a soft light, then a rest.
    stage(4, "active", steps[4].dataset.active);
    root.dataset.phase = "ready";
    say("Ready for your review");
    progress(TOTAL, 1);
    bloom?.animate([{ opacity: 0 }, { opacity: 1, offset: 0.35 }, { opacity: 0 }], {
      duration: 2600,
      easing: "ease-in-out",
    });
    await wait(4800, id);
  }

  let playing = false;

  async function loop() {
    const id = ++play;
    playing = true;
    try {
      while (id === play) await film(id);
    } catch {
      // Stopped: off screen or in a background tab. The next start plays from the top.
    }
  }

  function stop() {
    play += 1;
    playing = false;
    root.style.opacity = "1";
  }

  // Plays only while at least a third of the window is on screen in a visible tab.
  function update() {
    if (onScreen && !document.hidden) {
      if (!playing) loop();
    } else if (playing) {
      stop();
    }
  }

  bar.classList.remove("w-[60%]", "[transform:none]");
  bar.style.transform = "scaleX(0.6)";

  new IntersectionObserver(
    (entries) => {
      onScreen = entries.some((entry) => entry.isIntersecting);
      update();
    },
    { threshold: 0.35 },
  ).observe(root);
  document.addEventListener("visibilitychange", update);
})();
