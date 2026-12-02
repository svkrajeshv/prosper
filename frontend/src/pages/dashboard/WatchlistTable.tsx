import { ActionIcon, Button, Checkbox, Group, Menu, NativeSelect, Switch, Table, Text, Tooltip } from '@mantine/core'
import { useMeta, useRemoveWatch, useUpdateWatch } from '../../api/queries'
import { isSignalRow, rowError } from '../../api/types'
import type { RiskField, Settings, SignalRow, WatchEntry, WatchItemPatch } from '../../api/types'
import { CommitNumberInput } from '../../components/CommitNumberInput'
import { Pill, SectionCard } from '../../components/ui'
import { riskPlaceholder } from '../../lib/format'
import { AddSymbol } from './AddSymbol'
import { WATCH_COLUMNS, useHiddenColumns, type ColumnGroup } from './columns'
import classes from './WatchlistTable.module.css'

const RISK: { id: string; field: RiskField; label: string }[] = [
  { id: 'sl', field: 'sl', label: 'SL' },
  { id: 'tgt', field: 'tgt', label: 'Target' },
  { id: 'trail', field: 'trail', label: 'Trail' },
  { id: 'trta', field: 'trail_tgt', label: 'Trail after tgt' },
]

const dash = <Text c="dimmed" span>-</Text>

function dataCells(row: SignalRow | null, settings: Settings): Record<string, React.ReactNode> {
  if (!row) return {}
  const zone = row.zone
  return {
    close: row.close,
    bbmid: row.mid ?? dash,
    bbst: <Pill color={row.bb === 'ABOVE' ? 'teal' : 'red'}>{row.bb}</Pill>,
    rsi: row.rsi ?? dash,
    rsist: !settings.use_rsi ? <Pill color="gray">RSI OFF</Pill>
      : zone === '-' ? dash : <Pill color={zone.startsWith('B') ? 'teal' : 'red'}>{zone}</Pill>,
    st: row.st === 'OFF' ? <Pill color="gray">OFF</Pill> : <Pill color={row.st === 'UP' ? 'teal' : 'red'}>{row.st}</Pill>,
    macd: row.hist === null ? dash : (
      <Group gap={6} wrap="nowrap">
        {row.hist}
        <Pill color={row.hbar === 'dark' ? (row.hist > 0 ? 'teal' : 'red') : row.hbar === 'light' ? 'yellow' : 'gray'}>
          {row.hbar}
        </Pill>
      </Group>
    ),
    atm: row.atm,
    last: <Text c="dimmed" span size="sm">{row.last}</Text>,
  }
}

function WatchRow({ w, settings, timeframes, isShown, dataColumns }: {
  w: WatchEntry
  settings: Settings
  timeframes: string[]
  isShown: (id: string) => boolean
  dataColumns: string[]
}) {
  const update = useUpdateWatch()
  const remove = useRemoveWatch()
  const save = (patch: WatchItemPatch) => update.mutate({ symbol: w.symbol, patch })
  const error = rowError(w.row)
  const cells = dataCells(isSignalRow(w.row) ? w.row : null, settings)

  return (
    <Table.Tr style={{ opacity: w.enabled ? 1 : 0.45 }}>
      <Table.Td>
        <Switch size="sm" color="teal" aria-label={`Watch ${w.symbol}`} checked={w.enabled}
          onChange={(e) => save({ enabled: e.currentTarget.checked })} />
      </Table.Td>
      <Table.Td>
        <Group gap={6} wrap="nowrap">
          <Text fw={700} size="sm">{w.symbol}</Text>
          {w.exchange === 'MCX' && <Text c="dimmed" size="xs">MCX</Text>}
          {error && dataColumns.length === 0 && (
            <Tooltip label={error} withArrow><Pill color="red">error</Pill></Tooltip>
          )}
        </Group>
      </Table.Td>
      {isShown('tf') && (
        <Table.Td>
          <NativeSelect size="xs" w={130} aria-label={`Timeframe for ${w.symbol}`} value={w.timeframe}
            data={[{ value: '', label: `${settings.timeframe} (default)` }, ...timeframes]}
            onChange={(e) => save({ timeframe: e.currentTarget.value as WatchItemPatch['timeframe'] })} />
        </Table.Td>
      )}
      {isShown('lots') && (
        <Table.Td>
          <CommitNumberInput size="xs" w={64} min={0} allowDecimal={false} aria-label={`Lots for ${w.symbol}`}
            title="0 = default lots" value={w.lots} onCommit={(v) => v !== null && save({ lots: v })} />
        </Table.Td>
      )}
      {RISK.filter((r) => isShown(r.id)).map((r) => (
        <Table.Td key={r.id}>
          <CommitNumberInput size="xs" w={72} min={0} allowEmpty aria-label={`${r.label} for ${w.symbol}`}
            placeholder={riskPlaceholder(w, settings, r.field)} value={w[r.field]}
            onCommit={(v) => save({ [r.field]: v })} />
        </Table.Td>
      ))}
      {error && dataColumns.length > 0 ? (
        <Table.Td colSpan={dataColumns.length}><Text c="red" size="sm">{error}</Text></Table.Td>
      ) : (
        dataColumns.map((id) => <Table.Td key={id}>{cells[id] ?? dash}</Table.Td>)
      )}
      <Table.Td>
        <ActionIcon variant="subtle" color="gray" aria-label={`Remove ${w.symbol}`} loading={remove.isPending}
          onClick={() => remove.mutate(w.symbol)}>
          ×
        </ActionIcon>
      </Table.Td>
    </Table.Tr>
  )
}

function ColumnMenu({ columns }: { columns: ReturnType<typeof useHiddenColumns> }) {
  const group = (g: ColumnGroup, title: string) => (
    <>
      <Menu.Label>{title}</Menu.Label>
      <Group px="sm" pb="xs" gap="xs" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr' }}>
        {WATCH_COLUMNS.filter((c) => c.group === g).map((c) => (
          <Checkbox key={c.id} size="xs" label={c.label} checked={columns.isShown(c.id)}
            onChange={() => columns.toggle(c.id)} />
        ))}
      </Group>
    </>
  )
  return (
    <Menu closeOnItemClick={false} position="bottom-end" width={320} withinPortal>
      <Menu.Target>
        <Button size="xs" variant="default">◥ Columns</Button>
      </Menu.Target>
      <Menu.Dropdown>
        {group('settings', 'Settings columns')}
        {group('data', 'Live data columns')}
        <Menu.Divider />
        <Group px="sm" py="xs" gap="xs">
          <Button size="compact-xs" variant="default" onClick={() => columns.preset('all')}>Show all</Button>
          <Button size="compact-xs" variant="default" onClick={() => columns.preset('settings')}>Settings only</Button>
          <Button size="compact-xs" variant="default" onClick={() => columns.preset('signals')}>Signals only</Button>
        </Group>
      </Menu.Dropdown>
    </Menu>
  )
}

export function WatchlistTable({ watch, settings }: { watch: WatchEntry[]; settings: Settings }) {
  const meta = useMeta()
  const columns = useHiddenColumns()
  const timeframes = meta.data?.timeframes ?? []
  const visible = WATCH_COLUMNS.filter((c) => columns.isShown(c.id))
  const dataColumns = visible.filter((c) => c.group === 'data').map((c) => c.id)
  const hiddenCount = WATCH_COLUMNS.length - visible.length

  return (
    <SectionCard
      title={
        <>
          Watchlist
          {hiddenCount > 0 && (
            <Text span size="xs" c="dimmed" tt="none">
              {hiddenCount} column{hiddenCount > 1 ? 's' : ''} hidden{' '}
              <Button size="compact-xs" variant="subtle" onClick={() => columns.preset('all')}>Show all columns</Button>
            </Text>
          )}
        </>
      }
      right={<ColumnMenu columns={columns} />}
    >
      <Table.ScrollContainer minWidth={600}>
        <Table verticalSpacing={6} horizontalSpacing={6} style={{ whiteSpace: 'nowrap' }}>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>On</Table.Th>
              <Table.Th>Symbol</Table.Th>
              {visible.map((c) => (
                <Table.Th key={c.id} className={classes.th} title={c.group === 'settings' && c.id !== 'tf' && c.id !== 'lots'
                  ? 'blank = default from Settings' : undefined}>
                  <Group gap={2} wrap="nowrap">
                    {c.label}
                    <ActionIcon className={classes.hide} size="xs" variant="subtle" color="gray"
                      aria-label={`Hide ${c.label} column`} onClick={() => columns.hide(c.id)}>
                      ✕
                    </ActionIcon>
                  </Group>
                </Table.Th>
              ))}
              <Table.Th aria-label="Remove" />
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {watch.map((w) => (
              <WatchRow key={w.symbol} w={w} settings={settings} timeframes={timeframes}
                isShown={columns.isShown} dataColumns={dataColumns} />
            ))}
            {watch.length === 0 && (
              <Table.Tr><Table.Td colSpan={visible.length + 3}><Text c="dimmed" size="sm">No symbols</Text></Table.Td></Table.Tr>
            )}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
      <Text size="xs" c="dimmed" mt="xs">
        SL, Target, Trail and Trail after tgt per symbol: leave blank to use the Settings default (shown greyed), 0
        turns it off for that symbol. Units follow the Settings choice (points or %). Changes apply to open positions
        too.
      </Text>
      <AddSymbol settings={settings} timeframes={timeframes} />
    </SectionCard>
  )
}
