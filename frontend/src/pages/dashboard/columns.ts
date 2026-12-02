import { useLocalStorage } from '@mantine/hooks'

export type ColumnGroup = 'settings' | 'data'

export interface WatchColumn {
  id: string
  label: string
  group: ColumnGroup
}

// Ids match the classic dashboard, so a column choice made there carries over (same browser storage).
export const WATCH_COLUMNS: WatchColumn[] = [
  { id: 'tf', label: 'TF', group: 'settings' },
  { id: 'lots', label: 'Lots', group: 'settings' },
  { id: 'sl', label: 'SL', group: 'settings' },
  { id: 'tgt', label: 'Target', group: 'settings' },
  { id: 'trail', label: 'Trail', group: 'settings' },
  { id: 'trta', label: 'Trail after tgt', group: 'settings' },
  { id: 'close', label: 'Close', group: 'data' },
  { id: 'bbmid', label: 'BB Mid', group: 'data' },
  { id: 'bbst', label: 'BB status', group: 'data' },
  { id: 'rsi', label: 'RSI', group: 'data' },
  { id: 'rsist', label: 'RSI status', group: 'data' },
  { id: 'st', label: 'Supertrend', group: 'data' },
  { id: 'macd', label: 'MACD hist', group: 'data' },
  { id: 'atm', label: 'ATM', group: 'data' },
  { id: 'last', label: 'Last signal', group: 'data' },
]

export type ColumnPreset = 'all' | 'settings' | 'signals'

/** Columns to hide for each preset: "settings" keeps only settings columns, "signals" keeps TF + data. */
export function presetHidden(preset: ColumnPreset): string[] {
  if (preset === 'all') return []
  if (preset === 'settings') return WATCH_COLUMNS.filter((c) => c.group === 'data').map((c) => c.id)
  return WATCH_COLUMNS.filter((c) => c.group === 'settings' && c.id !== 'tf').map((c) => c.id)
}

export function useHiddenColumns() {
  const [hidden, setHidden] = useLocalStorage<string[]>({ key: 'wl_hidden_cols', defaultValue: [] })
  const known = new Set(WATCH_COLUMNS.map((c) => c.id))
  const set = new Set(hidden.filter((id) => known.has(id)))
  return {
    hidden: set,
    isShown: (id: string) => !set.has(id),
    toggle: (id: string) => setHidden(set.has(id) ? [...set].filter((x) => x !== id) : [...set, id]),
    hide: (id: string) => setHidden([...set, id]),
    preset: (p: ColumnPreset) => setHidden(presetHidden(p)),
  }
}
