import type { Alert, ClosedTrade, PaperSummary, Position } from '../api/types'
import { createTradeEventTracker } from './tradeEvents'

const position = (opt: string, entry_time = '2026-12-02 10:00:00') => ({ opt, entry_time }) as Position
const trade = (opt: string, pnl: number) =>
  ({ opt, entry_time: '2026-12-02 10:00:00', exit_time: '2026-12-02 10:05:00', pnl }) as ClosedTrade
const paper = (pos: Position[], trades: ClosedTrade[] = []) => ({ pos, trades }) as PaperSummary
const alert = (time: string): Alert => ({ time, side: 'BUY', text: 'BUY signal' })

describe('createTradeEventTracker', () => {
  it('stays silent for what already exists when the page opens', () => {
    const track = createTradeEventTracker()
    expect(track(paper([position('A')], [trade('B', 10)]), [alert('09:30:00')])).toBeNull()
    expect(track(paper([position('A')], [trade('B', 10)]), [alert('09:30:00')]))
      .toEqual({ entries: 0, exits: [], alerts: 0 })
  })

  it('reports each new entry, exit and alert once', () => {
    const track = createTradeEventTracker()
    track(paper([]), [])
    const loss = trade('A', -25)
    expect(track(paper([position('A')]), [alert('10:00:00')])).toEqual({ entries: 1, exits: [], alerts: 1 })
    expect(track(paper([], [loss]), [alert('10:00:00')])).toEqual({ entries: 0, exits: [loss], alerts: 0 })
    expect(track(paper([], [loss]), [alert('10:00:00')])).toEqual({ entries: 0, exits: [], alerts: 0 })
  })

  it('treats a re-entry in the same contract at a new time as a new entry', () => {
    const track = createTradeEventTracker()
    track(paper([position('A', '2026-12-02 10:00:00')]), [])
    expect(track(paper([position('A', '2026-12-02 11:00:00')]), [])?.entries).toBe(1)
  })
})
