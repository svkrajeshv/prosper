import type { Settings } from '../api/types'
import { chipView, dataStatus, heldFor, riskPlaceholder, rupee } from './format'

describe('heldFor', () => {
  it('formats hours, minutes and seconds like the classic dashboard', () => {
    expect(heldFor('2026-12-02 09:20:00', '2026-12-02 10:25:30')).toBe('1h 5m')
    expect(heldFor('2026-12-02 09:20:00', '2026-12-02 09:23:20')).toBe('3m 20s')
    expect(heldFor('2026-12-02 09:20:00', '2026-12-02 09:20:45')).toBe('45s')
  })

  it('shows a dash for missing or reversed times', () => {
    expect(heldFor('', '2026-12-02 09:20:45')).toBe('-')
    expect(heldFor('2026-12-02 09:21:00', '2026-12-02 09:20:00')).toBe('-')
  })
})

describe('rupee', () => {
  it('puts the sign before the symbol and uses Indian digit grouping', () => {
    expect(rupee(-123456.789)).toBe('-₹1,23,456.79')
    expect(rupee(500000)).toBe('₹5,00,000')
  })
})

describe('chipView', () => {
  it('maps indicator states to labels and colours', () => {
    expect(chipView(['ON', 1, ''])).toEqual({ label: 'ON ▲', color: 'teal', tooltip: 'bullish' })
    expect(chipView(['ON', -1, ''])).toMatchObject({ label: 'ON ▼', color: 'red' })
    expect(chipView(['ON', 0, 'inside CPR'])).toEqual({ label: 'ON NEUTRAL', color: 'gray', tooltip: 'inside CPR' })
    expect(chipView(['SHIFTED', -1, ''])).toMatchObject({ label: 'SHIFTED ▼', color: 'yellow' })
    expect(chipView(['OFF', 0, 'RSI filter switch is off'])).toEqual(
      { label: 'OFF', color: 'gray', tooltip: 'RSI filter switch is off' })
    expect(chipView(null)).toBeNull()
  })
})

describe('dataStatus', () => {
  const status = { msg: 'running - websocket live', updated: '10:00:00' }

  it('is live only for running Angel data', () => {
    expect(dataStatus({ source: 'angel', status }).live).toBe(true)
    expect(dataStatus({ source: 'angel', status: { ...status, msg: 'market closed' } }).live).toBe(false)
    expect(dataStatus({ source: 'angel', status: { ...status, msg: 'running - websocket connecting' } }).live).toBe(false)
    expect(dataStatus({ source: 'demo', status })).toMatchObject({ label: 'Demo Data', live: false })
  })
})

describe('riskPlaceholder', () => {
  const settings = { sl_pts: 20, mcx_fut_sl: 0.5, mcx_mode: 'futures' } as Settings

  it('uses % futures defaults only for MCX in futures mode', () => {
    expect(riskPlaceholder({ exchange: 'MCX' }, settings, 'sl')).toBe('0.5%')
    expect(riskPlaceholder({ exchange: 'NSE' }, settings, 'sl')).toBe('20')
    expect(riskPlaceholder({ exchange: 'MCX' }, { ...settings, mcx_mode: 'options' }, 'sl')).toBe('20')
  })
})
