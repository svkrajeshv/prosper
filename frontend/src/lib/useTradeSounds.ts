import { useEffect, useRef } from 'react'
import { useLocalStorage } from '@mantine/hooks'
import type { State } from '../api/types'
import { sounds } from './sound'
import { createTradeEventTracker } from './tradeEvents'

export const useSoundEnabled = () => useLocalStorage<boolean>({ key: 'prosper.sound', defaultValue: true })

/** Plays entry / exit sounds for paper trades, and a beep for new signals when paper trading is off. */
export function useTradeSounds(state: State | undefined) {
  const [enabled] = useSoundEnabled()
  const tracker = useRef(createTradeEventTracker())

  useEffect(() => {
    if (!state) return
    const events = tracker.current(state.paper, state.alerts)
    if (!events || !enabled) return
    if (events.entries) sounds.entry()
    if (events.exits.length) {
      const net = events.exits.reduce((sum, t) => sum + t.pnl, 0)
      window.setTimeout(net >= 0 ? sounds.exitProfit : sounds.exitLoss, events.entries ? 600 : 0)
    }
    if (events.alerts && !state.settings.paper_enabled) sounds.signal()
  }, [state, enabled])
}
