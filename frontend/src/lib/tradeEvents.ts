import type { Alert, ClosedTrade, PaperSummary } from '../api/types'

export interface TradeEvents {
  /** New open positions since the last update. */
  entries: number
  /** Trades closed since the last update. */
  exits: ClosedTrade[]
  /** New signal alerts since the last update. */
  alerts: number
}

const positionKey = (p: { opt: string; entry_time: string }) => `${p.opt}|${p.entry_time}`
const tradeKey = (t: ClosedTrade) => `${positionKey(t)}|${t.exit_time}`
const alertKey = (a: Alert) => `${a.time}|${a.side}|${a.text}`

/**
 * Compares each snapshot with what was seen before. The first snapshot after the page opens only
 * records what already exists, so reloading the page never replays old sounds.
 */
export function createTradeEventTracker() {
  const seenPositions = new Set<string>()
  const seenTrades = new Set<string>()
  const seenAlerts = new Set<string>()
  let primed = false

  return (paper: PaperSummary, alerts: Alert[]): TradeEvents | null => {
    const entries = paper.pos.map(positionKey).filter((k) => !seenPositions.has(k))
    const exits = paper.trades.filter((t) => !seenTrades.has(tradeKey(t)))
    const newAlerts = alerts.filter((a) => !seenAlerts.has(alertKey(a)))
    entries.forEach((k) => seenPositions.add(k))
    exits.forEach((t) => seenTrades.add(tradeKey(t)))
    newAlerts.forEach((a) => seenAlerts.add(alertKey(a)))
    if (!primed) {
      primed = true
      return null
    }
    return { entries: entries.length, exits, alerts: newAlerts.length }
  }
}
