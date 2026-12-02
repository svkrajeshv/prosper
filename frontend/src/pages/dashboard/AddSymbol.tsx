import { useState } from 'react'
import { Autocomplete, Button, Group, NativeSelect, SegmentedControl, Text } from '@mantine/core'
import { useAddWatch, useUpdateSettings } from '../../api/queries'
import type { Exchange, Settings, WatchItemCreate } from '../../api/types'

const SUGGESTIONS = ['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY', 'SENSEX', 'CRUDEOIL', 'CRUDEOILM', 'NATURALGAS',
  'GOLD', 'GOLDM', 'SILVER', 'SILVERM', 'COPPER', 'ZINC']

export function AddSymbol({ settings, timeframes }: { settings: Settings; timeframes: string[] }) {
  const add = useAddWatch()
  const update = useUpdateSettings()
  const [symbol, setSymbol] = useState('')
  const [exchange, setExchange] = useState<Exchange>('NSE')
  const [timeframe, setTimeframe] = useState('')
  const [message, setMessage] = useState('')

  const submit = () => {
    const sym = symbol.trim()
    if (!sym) {
      setMessage('Type a symbol first, e.g. NIFTY')
      return
    }
    setMessage('')
    add.mutate({ symbol: sym, exchange, timeframe: timeframe as WatchItemCreate['timeframe'] },
      { onSuccess: () => setSymbol('') })
  }

  return (
    <Group mt="sm" gap="xs" wrap="wrap" align="center">
      <Autocomplete size="xs" w={180} aria-label="Symbol" placeholder="Symbol e.g. FINNIFTY" data={SUGGESTIONS}
        value={symbol} onChange={setSymbol} onKeyDown={(e) => e.key === 'Enter' && submit()} />
      <NativeSelect size="xs" aria-label="Exchange" data={['NSE', 'BSE', 'MCX']} value={exchange}
        onChange={(e) => setExchange(e.currentTarget.value as Exchange)} />
      <NativeSelect size="xs" aria-label="Timeframe for new symbol" value={timeframe}
        data={[{ value: '', label: 'default TF' }, ...timeframes]} onChange={(e) => setTimeframe(e.currentTarget.value)} />
      <Button size="xs" variant="default" onClick={submit} loading={add.isPending}>+ Add</Button>
      {message && <Text size="sm" c="yellow">{message}</Text>}

      <Group gap="xs" ml="auto" wrap="wrap">
        <Text size="sm" c="dimmed">MCX trades</Text>
        <SegmentedControl size="xs" aria-label="MCX instrument" value={settings.mcx_mode}
          data={[{ value: 'options', label: 'Options' }, { value: 'futures', label: 'Futures' }]}
          onChange={(v) => update.mutate({ mcx_mode: v as Settings['mcx_mode'] })} />
        {settings.mcx_mode === 'futures' && (
          <>
            <Text size="sm" c="dimmed">Contract</Text>
            <SegmentedControl size="xs" aria-label="MCX futures contract" value={settings.mcx_fut_contract}
              data={[{ value: 'Nearest', label: 'Nearest' }, { value: 'Next', label: 'Next month' }]}
              onChange={(v) => update.mutate({ mcx_fut_contract: v as Settings['mcx_fut_contract'] })} />
          </>
        )}
      </Group>
    </Group>
  )
}
