import type { Chip, Position, Settings, State, WatchItem, RiskField } from '../api/types'

const inr = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 })

export const n2 = (value: number) => inr.format(value)

export const rupee = (value: number) => (value < 0 ? '-' : '') + '₹' + inr.format(Math.abs(value))

/** Mantine colour for a profit / loss number. */
export const pnlColor = (value: number) => (value > 0 ? 'teal' : value < 0 ? 'red' : undefined)

/** Holding time between two IST timestamps "YYYY-MM-DD HH:MM:SS", e.g. "1h 5m", "3m 20s", "45s". */
export function heldFor(entry: string, exit: string): string {
  const seconds = (Date.parse(exit.replace(' ', 'T')) - Date.parse(entry.replace(' ', 'T'))) / 1000
  if (!Number.isFinite(seconds) || seconds < 0) return '-'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  return h ? `${h}h ${m}m` : m ? `${m}m ${s}s` : `${s}s`
}

export interface ChipView {
  label: string
  color: string
  tooltip: string
}

/** Indicator chip `[state, direction, reason]` as shown in the signal status table. */
export function chipView(chip: Chip | null | undefined): ChipView | null {
  if (!chip) return null
  const [state, dir, reason] = chip
  const arrow = dir > 0 ? '▲' : dir < 0 ? '▼' : ''
  const tooltip = reason || (dir > 0 ? 'bullish' : dir < 0 ? 'bearish' : '')
  if (state === 'OFF' || state === 'WAIT') return { label: state, color: 'gray', tooltip }
  if (state === 'SHIFTED') return { label: `SHIFTED ${arrow}`, color: 'yellow', tooltip }
  if (dir === 0) return { label: 'ON NEUTRAL', color: 'gray', tooltip }
  return { label: `ON ${arrow}`, color: dir > 0 ? 'teal' : 'red', tooltip }
}

/** Header data chip: green only while live Angel data is flowing. */
export function dataStatus(state: Pick<State, 'source' | 'status'>) {
  const { source, status } = state
  const name = source === 'angel' ? 'Angel' : source === 'demo' ? 'Demo' : source.toUpperCase()
  const live = source === 'angel' && ['running', 'running - websocket live'].includes(status.msg)
  return { label: `${name} Data`, live, detail: `${name} Data: ${status.msg}; last update ${status.updated}` }
}

export function positionLabel(p: Pick<Position, 'inst' | 'dir'>): string {
  if (p.inst === 'FUT') return p.dir > 0 ? 'FUT long' : 'FUT short'
  return p.dir > 0 ? 'CE long' : 'PE long'
}

const RISK_DEFAULTS: Record<RiskField, { options: keyof Settings; futures: keyof Settings }> = {
  sl: { options: 'sl_pts', futures: 'mcx_fut_sl' },
  tgt: { options: 'tgt_pts', futures: 'mcx_fut_tgt' },
  trail: { options: 'trail_pts', futures: 'mcx_fut_trail' },
  trail_tgt: { options: 'trail_after_tgt', futures: 'mcx_fut_trail_tgt' },
}

/** The Settings default a blank per-symbol risk box falls back to (MCX futures use % of entry). */
export function riskPlaceholder(item: Pick<WatchItem, 'exchange'>, settings: Settings, field: RiskField): string {
  const futures = item.exchange === 'MCX' && settings.mcx_mode === 'futures'
  const value = settings[RISK_DEFAULTS[field][futures ? 'futures' : 'options']]
  return futures ? `${value}%` : String(value)
}
