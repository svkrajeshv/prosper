import { Badge, Button, Stack, Table, Text, Tooltip } from '@mantine/core'
import { useAppState, useCloseAll, useClosePosition } from '../api/queries'
import type { ClosedTrade, Position } from '../api/types'
import { confirmAction } from '../components/confirm'
import { PaperKpis } from '../components/PaperKpis'
import { Pill, SectionCard } from '../components/ui'
import { heldFor, n2, pnlColor, positionLabel } from '../lib/format'

const positionKey = (p: Position) => `${p.symbol}|${p.tf}`

function OpenPositionRow({ p }: { p: Position }) {
  const close = useClosePosition()
  const cost = p.entry * p.qty
  const pct = cost ? (p.pnl / cost) * 100 : 0
  return (
    <Table.Tr>
      <Table.Td>
        <Text fw={700} size="sm" span>{p.opt}</Text>{' '}
        <Text c="dimmed" size="xs" span>{p.tf}{p.src === 'live' ? '' : ' est.'}</Text>
        {p.tgt_hit && <> <Pill color="teal">Target hit</Pill></>}
        {p.src !== 'live' && p.why && <Text c="dimmed" size="xs">{p.why}</Text>}
      </Table.Td>
      <Table.Td><Pill color={p.dir > 0 ? 'teal' : 'red'}>{positionLabel(p)}</Pill></Table.Td>
      <Table.Td>{p.qty}</Table.Td>
      <Table.Td>{n2(p.entry)}</Table.Td>
      <Table.Td>{n2(p.prem)}</Table.Td>
      <Table.Td><Text c={pnlColor(p.pnl)} size="sm">{n2(p.pnl)}</Text></Table.Td>
      <Table.Td><Text c={pnlColor(pct)} size="sm">{pct.toFixed(1)}%</Text></Table.Td>
      <Table.Td>{p.stop == null ? '-' : n2(p.stop)}</Table.Td>
      <Table.Td><Text c="dimmed" size="sm">{p.entry_time}</Text></Table.Td>
      <Table.Td>
        <Button size="compact-xs" variant="default" loading={close.isPending}
          onClick={() => confirmAction('Exit position', `Square off ${p.symbol} now?`, 'Square off',
            () => close.mutate(positionKey(p)))}>
          Exit
        </Button>
      </Table.Td>
    </Table.Tr>
  )
}

function reasonColor(reason: string) {
  return reason === 'Target' ? 'teal' : reason.includes('SL') ? 'red' : 'gray'
}

function TradeRow({ t }: { t: ClosedTrade }) {
  return (
    <Table.Tr>
      <Table.Td>
        <Text fw={700} size="sm" span>{t.opt}</Text>
        {t.src !== 'live' && (
          <Tooltip label={t.why || 'Modelled premium'} withArrow>
            <Text c="dimmed" size="xs" span> est.</Text>
          </Tooltip>
        )}
      </Table.Td>
      <Table.Td>{t.tf}</Table.Td>
      <Table.Td>{t.qty}</Table.Td>
      <Table.Td>{t.entry_time}</Table.Td>
      <Table.Td>{t.exit_time}</Table.Td>
      <Table.Td>{heldFor(t.entry_time, t.exit_time)}</Table.Td>
      <Table.Td>{n2(t.entry)}</Table.Td>
      <Table.Td>{n2(t.exit)}</Table.Td>
      <Table.Td><Text c={pnlColor(t.pnl)} size="sm">{n2(t.pnl)}</Text></Table.Td>
      <Table.Td><Pill color={reasonColor(t.reason)}>{t.reason}</Pill></Table.Td>
    </Table.Tr>
  )
}

export function PositionsPage() {
  const { data: state } = useAppState()
  const closeAll = useCloseAll()
  if (!state) return null
  const { paper } = state

  return (
    <Stack gap="md">
      <PaperKpis paper={paper} tiles={['open', 'unreal', 'day', 'mtm']} />
      <SectionCard
        title={<>Open positions <Badge variant="default" size="sm">{paper.pos.length}</Badge></>}
        right={
          <Button size="xs" variant="default" c="red" disabled={!paper.pos.length} loading={closeAll.isPending}
            onClick={() => confirmAction('Square off all', 'Square off ALL open paper positions now?',
              'Square off all', () => closeAll.mutate())}>
            ⏹ Square off all
          </Button>
        }
      >
        <Table.ScrollContainer minWidth={800}>
          <Table verticalSpacing={6} style={{ whiteSpace: 'nowrap' }}>
            <Table.Thead>
              <Table.Tr>
                {['Open position', 'Dir', 'Qty', 'Entry prem', 'Last prem', 'Open P&L', 'P&L %', 'Trail stop', 'Entry time']
                  .map((h) => <Table.Th key={h}>{h}</Table.Th>)}
                <Table.Th aria-label="Actions" />
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {paper.pos.map((p) => <OpenPositionRow key={positionKey(p)} p={p} />)}
              {paper.pos.length === 0 && (
                <Table.Tr><Table.Td colSpan={10}><Text c="dimmed" size="sm">No open positions</Text></Table.Td></Table.Tr>
              )}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      </SectionCard>

      <SectionCard title="Trade history">
        <Table.ScrollContainer minWidth={900}>
          <Table verticalSpacing={6} style={{ whiteSpace: 'nowrap' }}>
            <Table.Thead>
              <Table.Tr>
                {['Option', 'TF', 'Qty', 'Entry time', 'Exit time', 'Held', 'Entry prem', 'Exit prem', 'Net P&L', 'Exit reason']
                  .map((h) => <Table.Th key={h}>{h}</Table.Th>)}
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {paper.trades.map((t) => <TradeRow key={`${t.opt}|${t.entry_time}|${t.exit_time}`} t={t} />)}
              {paper.trades.length === 0 && (
                <Table.Tr><Table.Td colSpan={10}><Text c="dimmed" size="sm">No closed trades yet</Text></Table.Td></Table.Tr>
              )}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
        <Text size="xs" c="dimmed" mt="xs">Showing the last 50 closed trades. Full history is on the P&amp;L page.</Text>
      </SectionCard>
    </Stack>
  )
}
