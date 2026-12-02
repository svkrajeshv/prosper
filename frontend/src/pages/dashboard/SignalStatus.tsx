import { Group, Stack, Table, Text } from '@mantine/core'
import { isSignalRow } from '../../api/types'
import type { Alert, WatchEntry } from '../../api/types'
import { IndicatorChip, Pill, SectionCard } from '../../components/ui'

const INDICATORS = [
  { key: 'bb', label: 'BB Mid' },
  { key: 'rsi', label: 'RSI' },
  { key: 'macd', label: 'MACD' },
  { key: 'st', label: 'Supertrend' },
  { key: 'cpr', label: 'CPR / R1 / S1' },
] as const

export function SignalStatus({ watch }: { watch: WatchEntry[] }) {
  const enabled = watch.filter((w) => w.enabled)
  return (
    <SectionCard title="Signal status">
      <Group gap="xs" mb="xs">
        <Pill color="teal">ON ▲</Pill><Text size="xs" c="dimmed">bullish</Text>
        <Pill color="red">ON ▼</Pill><Text size="xs" c="dimmed">bearish</Text>
        <Pill color="yellow">SHIFTED</Pill><Text size="xs" c="dimmed">changed direction on the latest candle</Text>
        <Pill color="gray">OFF</Pill><Text size="xs" c="dimmed">not used with the current settings</Text>
      </Group>
      <Table.ScrollContainer minWidth={600}>
        <Table verticalSpacing={6} style={{ whiteSpace: 'nowrap' }}>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Symbol</Table.Th>
              <Table.Th>TF</Table.Th>
              <Table.Th>Signal</Table.Th>
              {INDICATORS.map((i) => <Table.Th key={i.key}>{i.label}</Table.Th>)}
              <Table.Th>Last signal</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {enabled.map((w) => {
              const row = isSignalRow(w.row) ? w.row : null
              return (
                <Table.Tr key={w.symbol}>
                  <Table.Td>
                    <Text fw={700} size="sm" span>{w.symbol}</Text>
                    {w.exchange === 'MCX' && <Text c="dimmed" size="xs" span> MCX</Text>}
                  </Table.Td>
                  <Table.Td>{w.row?.tf ?? '-'}</Table.Td>
                  <Table.Td><IndicatorChip chip={row?.ind?.sig} /></Table.Td>
                  {INDICATORS.map((i) => <Table.Td key={i.key}><IndicatorChip chip={row?.ind?.[i.key]} /></Table.Td>)}
                  <Table.Td><Text c="dimmed" size="sm">{row?.last ?? '-'}</Text></Table.Td>
                </Table.Tr>
              )
            })}
            {enabled.length === 0 && (
              <Table.Tr><Table.Td colSpan={9}><Text c="dimmed" size="sm">No symbols</Text></Table.Td></Table.Tr>
            )}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
    </SectionCard>
  )
}

export function AlertsFeed({ alerts }: { alerts: Alert[] }) {
  return (
    <SectionCard title="Signal alerts">
      {alerts.length === 0 ? (
        <Text c="dimmed" size="sm">No signals yet</Text>
      ) : (
        <Stack gap={6}>
          {alerts.map((a, i) => (
            <Text key={`${a.time}|${a.text}|${i}`} size="sm" p={8} bg="dark.8"
              style={{ borderLeft: `3px solid var(--mantine-color-${a.side === 'BUY' ? 'teal' : 'red'}-6)`,
                borderRadius: 4, overflowWrap: 'anywhere' }}>
              <b>{a.time}</b>&nbsp; {a.text}
            </Text>
          ))}
        </Stack>
      )}
    </SectionCard>
  )
}
