// The home page's sample run, played like a short film.
//
// The page is served with a still frame: the moment the resume is being tailored. The
// film carries on from that exact frame (nothing blanks out on arrival): the stage
// finishes, the run lands on "Ready for your review", rests, fades and plays from the
// start: each stage turns active then done, the bar fills, the must-haves come in one by
// one, the score counts up to 82.
//
// Scrolling never restarts it. The film is a list of cues on one clock; off screen or in
// a background tab the clock pauses (and so do the CSS loops), and it resumes from the
// same moment. Only opacity and transform move, plus a 96 px score arc. Under reduced
// motion the still frame stays. Text is only ever set with textContent; no inline style
// attributes (the CSP): element.style and element.animate() only.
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
  if (steps.length !== 5 || !status || !count || !bar || !arc || !score) return;

  const EASE = "cubic-bezier(0.16, 1, 0.3, 1)";
  const SCORE = Number(score.dataset.score) || 82;
  const BLANK = " ";

  // --- What the film can do ------------------------------------------------------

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
    count.textContent = `${done} of ${steps.length}`;
    bar.style.transform = `scaleX(${fraction})`;
  }

  // A stage's state and the line under its title. A new line rises in (.step-detail's
  // own animation); every stage keeps a line, so nothing below it moves.
  function stage(i, state) {
    const li = steps[i];
    li.dataset.state = state;
    const text = state === "pending" ? BLANK : li.dataset[state === "done" ? "done" : "active"];
    const old = li.querySelector(".step-detail");
    if (!old || old.textContent === text) return;
    const next = document.createElement("p");
    next.className = "step-detail";
    next.textContent = text;
    old.replaceWith(next);
  }

  // The score counts up while its arc sweeps round, in the same 1.4 s.
  function countUp() {
    const duration = 1400;
    const start = performance.now();
    arc.style.opacity = "1";
    arc.setAttribute("stroke-dasharray", `${SCORE} 100`);
    arc.animate([{ strokeDasharray: "0 100" }, { strokeDasharray: `${SCORE} 100` }], {
      duration,
      easing: EASE,
    });
    score.animate([{ transform: "scale(0.85)" }, { transform: "scale(1.08)" }, { transform: "none" }], {
      duration: 900,
      easing: EASE,
    });
    const tick = (now) => {
      const t = Math.min(1, (now - start) / duration);
      score.textContent = String(t === 1 ? SCORE : Math.round(SCORE * (1 - Math.pow(2, -10 * t))));
      if (t < 1) window.requestAnimationFrame(tick);
    };
    window.requestAnimationFrame(tick);
  }

  function fade(to) {
    root.animate([{ opacity: to ? 0 : 1 }, { opacity: to }], { duration: 420, easing: "ease" });
    root.style.opacity = String(to); // the end value, so nothing flashes afterwards
  }

  function rewind() {
    root.dataset.phase = "run";
    steps.forEach((_, i) => stage(i, "pending"));
    say("Starting…");
    progress(0, 0.02);
    arc.setAttribute("stroke-dasharray", "0 100");
    arc.style.opacity = "0";
    score.textContent = "–";
    reqs.forEach((req) => req.setAttribute("data-off", ""));
    fade(1);
  }

  // --- The film: cues on one clock (ms from the start of a pass) ----------------

  const cues = [];
  let clock = 0;
  const cue = (after, run) => {
    clock += after;
    cues.push({ at: clock, run });
    return cues.length - 1;
  };

  cue(0, rewind);
  cue(700, () => {
    stage(0, "active");
    say("Reading the job");
    progress(0, 0.1);
  });
  cue(1700, () => {
    stage(0, "done");
    progress(1, 0.2);
  });
  cue(600, () => {
    stage(1, "active");
    say("Matching your evidence");
    progress(1, 0.28);
  });
  for (const req of reqs) cue(480, () => req.removeAttribute("data-off"));
  cue(500, () => {
    stage(1, "done");
    progress(2, 0.4);
    countUp();
  });
  cue(1100, () => {
    stage(2, "active");
    say("Checking for deal-breakers");
    progress(2, 0.48);
  });
  cue(1400, () => {
    stage(2, "done");
    progress(3, 0.6);
  });
  // The page is served showing this moment (home.html's still frame).
  const STILL = cue(600, () => {
    stage(3, "active");
    say("Tailoring your resume");
    progress(3, 0.7);
  });
  cue(2300, () => {
    stage(3, "done");
    progress(4, 0.82);
  });
  cue(600, () => {
    stage(4, "active");
    root.dataset.phase = "ready";
    say("Ready for your review");
    progress(steps.length, 1);
    bloom?.animate([{ opacity: 0 }, { opacity: 1, offset: 0.35 }, { opacity: 0 }], {
      duration: 2600,
      easing: "ease-in-out",
    });
  });
  cue(4800, () => fade(0)); // a rest on the finished run, then out
  cue(450, () => {}); // the fade's length; the pass then starts again

  // --- The player: pauses off screen, never restarts ------------------------------

  let next = STILL + 1; // the next cue to play
  let position = cues[STILL].at; // where the film is, in ms from the start of a pass
  let timer = 0;
  let since = 0;
  let playing = false;

  function schedule() {
    const { at, run } = cues[next];
    since = performance.now();
    timer = window.setTimeout(
      () => {
        position = at;
        run();
        next += 1;
        if (next === cues.length) {
          next = 0;
          position = 0;
        }
        if (playing) schedule();
      },
      Math.max(0, at - position),
    );
  }

  function play() {
    if (playing) return;
    playing = true;
    delete root.dataset.paused;
    schedule();
  }

  function pause() {
    if (!playing) return;
    playing = false;
    window.clearTimeout(timer);
    position = Math.min(cues[next].at, position + performance.now() - since);
    root.dataset.paused = ""; // CSS loops (sift, halo, sheen) pause too
  }

  let onScreen = false;
  function update() {
    if (onScreen && !document.hidden) play();
    else pause();
  }

  // The still frame's bar, now set by the film (the same 70 %, so nothing moves).
  bar.style.transform = "scaleX(0.7)";
  root.dataset.paused = "";

  new IntersectionObserver(
    (entries) => {
      onScreen = entries.some((entry) => entry.isIntersecting);
      update();
    },
    { threshold: 0.25 },
  ).observe(root);
  document.addEventListener("visibilitychange", update);
})();
