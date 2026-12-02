// Soft Web Audio sounds for trade entry / exit and new signals (same notes as the classic sound_alert.js).

type Note = [frequency: number, offset: number, duration: number]

const VOLUME = 0.08
let ctx: AudioContext | null = null

// Browsers only allow audio after the user has interacted with the page once.
function unlock() {
  ctx ??= new AudioContext()
  if (ctx.state === 'suspended') void ctx.resume()
}

if (typeof document !== 'undefined') {
  for (const event of ['click', 'keydown', 'touchstart']) {
    document.addEventListener(event, () => {
      try {
        unlock()
      } catch {
        // no Web Audio support: stay silent
      }
    })
  }
}

function play(notes: Note[]) {
  try {
    unlock()
  } catch {
    return
  }
  if (!ctx || ctx.state !== 'running') return
  for (const [frequency, offset, duration] of notes) {
    const t0 = ctx.currentTime + offset
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = 'sine'
    osc.frequency.value = frequency
    gain.gain.setValueAtTime(0.0001, t0)
    gain.gain.exponentialRampToValueAtTime(VOLUME, t0 + 0.03)
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + duration)
    osc.connect(gain).connect(ctx.destination)
    osc.start(t0)
    osc.stop(t0 + duration + 0.05)
  }
}

export const sounds = {
  entry: () => play([[523.25, 0, 0.25], [659.25, 0.18, 0.35]]),
  exitProfit: () => play([[523.25, 0, 0.2], [659.25, 0.16, 0.2], [783.99, 0.32, 0.4]]),
  exitLoss: () => play([[659.25, 0, 0.25], [523.25, 0.18, 0.4]]),
  signal: () => play([[880, 0, 0.25]]),
}
