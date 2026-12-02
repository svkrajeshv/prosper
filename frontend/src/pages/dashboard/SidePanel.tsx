import { Select, Stack, Switch, Text } from '@mantine/core'
import { useMeta, useUpdateSettings } from '../../api/queries'
import type { Settings, SettingsPatch, State } from '../../api/types'
import { CommitNumberInput } from '../../components/CommitNumberInput'
import { SectionCard } from '../../components/ui'
import { useSoundEnabled } from '../../lib/useTradeSounds'

const SEND_ON = [{ value: 'closed', label: 'Closed candle' }, { value: 'live', label: 'Live candle' }]
const DIRECTION = [{ value: 'both', label: 'CE and PE' }, { value: 'ce', label: 'CE only' }, { value: 'pe', label: 'PE only' }]

const INDICATORS: { label: string; key: keyof Settings }[] = [
  { label: 'RSI filter', key: 'use_rsi' },
  { label: 'BB Mid Band filter', key: 'bb_on' },
  { label: 'CPR / R1 / S1 filter', key: 'cpr_on' },
  { label: 'Supertrend', key: 'st_on' },
  { label: 'Supertrend confirms entry', key: 'st_confirm' },
]

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
      <Text size="sm">{label}</Text>
      {children}
    </label>
  )
}

export function SidePanel({ state }: { state: State }) {
  const { settings } = state
  const meta = useMeta()
  const update = useUpdateSettings()
  const [sound, setSound] = useSoundEnabled()
  const save = (patch: SettingsPatch) => update.mutate(patch)
  const timeframes = meta.data?.timeframes ?? [settings.timeframe]

  return (
    <Stack gap="md">
      <SectionCard title="Timeframe & execution">
        <Stack gap="xs">
          <Row label="Timeframe">
            <Select size="xs" w={140} aria-label="Timeframe" data={timeframes} value={settings.timeframe}
              allowDeselect={false} onChange={(v) => v && save({ timeframe: v as Settings['timeframe'] })} />
          </Row>
          <Row label="Send signal on">
            <Select size="xs" w={140} aria-label="Send signal on" data={SEND_ON} value={settings.send_on}
              allowDeselect={false} onChange={(v) => v && save({ send_on: v as Settings['send_on'] })} />
          </Row>
          <Row label="Refresh (sec)">
            <CommitNumberInput size="xs" w={140} aria-label="Refresh (sec)" min={0.2} max={300} decimalScale={2}
              value={settings.poll_seconds} onCommit={(v) => v !== null && save({ poll_seconds: v })} />
          </Row>
          <Row label="Signal direction">
            <Select size="xs" w={140} aria-label="Signal direction" data={DIRECTION} value={settings.direction}
              allowDeselect={false} onChange={(v) => v && save({ direction: v as Settings['direction'] })} />
          </Row>
        </Stack>
      </SectionCard>

      <SectionCard title="Indicators">
        <Stack gap="xs">
          <Row label="MACD momentum">
            <Switch aria-label="MACD momentum" color="teal" checked={settings.strategy === 'macd'}
              onChange={(e) => save({ strategy: e.currentTarget.checked ? 'macd' : 'bb' })} />
          </Row>
          {INDICATORS.map(({ label, key }) => (
            <Row key={key} label={label}>
              <Switch aria-label={label} color="teal" checked={Boolean(settings[key])}
                onChange={(e) => save({ [key]: e.currentTarget.checked })} />
            </Row>
          ))}
          <Text size="xs" c="dimmed">
            RSI filter on: BUY needs RSI 50 or above, SELL needs RSI below 50 (works with both strategies). MACD
            momentum on: signals come from the MACD histogram; RSI, BB Mid Band and CPR then act as extra filters on
            its entries. With MACD off, the BB Mid Band is the strategy itself. Supertrend flips always exit;
            "confirms entry" also requires its direction to agree.
          </Text>
        </Stack>
      </SectionCard>

      <SectionCard title="Alerts & outputs">
        <Stack gap="xs">
          <Row label="Browser sound">
            <Switch aria-label="Browser sound" color="teal" checked={sound}
              onChange={(e) => setSound(e.currentTarget.checked)} />
          </Row>
          <Row label="Telegram alert">
            <Switch aria-label="Telegram alert" color="teal" checked={settings.tg_on}
              onChange={(e) => save({ tg_on: e.currentTarget.checked })} />
          </Row>
          {state.source === 'demo' && (
            <Text size="xs" c="dimmed">Demo mode: simulated prices, Telegram sends disabled.</Text>
          )}
        </Stack>
      </SectionCard>
    </Stack>
  )
}
