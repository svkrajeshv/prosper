// Mild sound alerts for trade ENTRY and EXIT (Web Audio API, no audio files needed)

const TradeSound = (() => {
  let ctx = null;
  let enabled = true;
  const VOLUME = 0.08; // keep it soft (0.0 - 1.0)

  // Browsers block audio until the user interacts with the page once.
  function unlock() {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume();
  }
  ["click", "keydown", "touchstart"].forEach((evt) =>
    document.addEventListener(evt, unlock, { once: false })
  );

  // One soft sine "ding" with a gentle fade in/out
  function tone(freq, startOffset, duration) {
    const t0 = ctx.currentTime + startOffset;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(VOLUME, t0 + 0.03);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + duration);
    osc.connect(gain).connect(ctx.destination);
    osc.start(t0);
    osc.stop(t0 + duration + 0.05);
  }

  function play(notes) {
    if (!enabled) return;
    unlock();
    if (!ctx || ctx.state !== "running") return; // user hasn't interacted yet
    notes.forEach(([freq, offset, dur]) => tone(freq, offset, dur));
  }

  return {
    // Entry: two rising notes (C5 -> E5)
    entry: () => play([[523.25, 0, 0.25], [659.25, 0.18, 0.35]]),
    // Exit profit: three rising notes (C5 -> E5 -> G5)
    exitProfit: () => play([[523.25, 0, 0.2], [659.25, 0.16, 0.2], [783.99, 0.32, 0.4]]),
    // Exit loss: two falling notes (E5 -> C5), still soft
    exitLoss: () => play([[659.25, 0, 0.25], [523.25, 0.18, 0.4]]),
    mute: () => { enabled = false; },
    unmute: () => { enabled = true; },
  };
})();

// ---- How to use ----
// When your page learns about a new trade event (websocket / polling / API response):
//
//   TradeSound.entry();                       // on BUY / order placed
//   TradeSound.exitProfit();                  // on position closed with pnl >= 0
//   TradeSound.exitLoss();                    // on position closed with pnl < 0
//
// Example:
//   function onTradeEvent(evt) {
//     if (evt.type === "ENTRY") TradeSound.entry();
//     if (evt.type === "EXIT")  evt.pnl >= 0 ? TradeSound.exitProfit() : TradeSound.exitLoss();
//   }
