import type { components } from './schema'

type Schemas = components['schemas']

export type State = Schemas['State']
export type Settings = Schemas['Settings']
export type SettingsPatch = Schemas['SettingsPatch']
export type Meta = Schemas['Meta']
export type Alert = Schemas['Alert']
export type WatchItem = Schemas['WatchItem']
export type WatchItemPatch = Schemas['WatchItemPatch']
export type WatchItemCreate = Schemas['WatchItemCreate']
export type WatchEntry = Schemas['WatchEntry']
export type SignalRow = Schemas['SignalRow']
export type SignalRowError = Schemas['SignalRowError']
export type Chip = Schemas['Chip']
export type IndicatorChips = Schemas['IndicatorChips']
export type PaperSummary = Schemas['PaperSummary']
export type Position = Schemas['Position']
export type ClosedTrade = Schemas['ClosedTrade']
export type EngineStatus = Schemas['EngineStatus']
export type Timeframe = Schemas['Timeframe']
export type Exchange = Schemas['Exchange']

export type RiskField = 'sl' | 'tgt' | 'trail' | 'trail_tgt'

/** A computed row (as opposed to an error row or no data yet). */
export function isSignalRow(row: WatchEntry['row']): row is SignalRow {
  return row !== null && row.err === ''
}

export function rowError(row: WatchEntry['row']): string {
  return row === null ? '' : row.err
}
