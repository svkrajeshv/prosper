import { SimpleGrid } from '@mantine/core'
import type { PaperSummary } from '../api/types'
import { pnlColor, rupee } from '../lib/format'
import { KpiTile } from './ui'

type TileId = 'signals' | 'open' | 'opened' | 'unreal' | 'realized' | 'mtm' | 'day'

function tile(p: PaperSummary, id: TileId) {
  switch (id) {
    case 'signals': return { label: "Today's signals", value: p.signals }
    case 'open': return { label: 'Open positions', value: p.pos.length }
    case 'opened': return { label: 'Executed today', value: p.opened }
    case 'unreal': return { label: 'Unrealised P&L', value: rupee(p.unreal), color: pnlColor(p.unreal) }
    case 'realized': return { label: 'Realised P&L', value: rupee(p.realized), color: pnlColor(p.realized) }
    case 'mtm': return { label: 'MTM', value: rupee(p.mtm), color: pnlColor(p.mtm) }
    case 'day': {
      const note = p.blocked ? ' (stopped)' : p.trail_on ? ' (trailing)' : ''
      return { label: 'Day P&L', value: rupee(p.day) + note, color: pnlColor(p.day) }
    }
  }
}

export function PaperKpis({ paper, tiles }: { paper: PaperSummary; tiles: TileId[] }) {
  return (
    <SimpleGrid cols={{ base: 2, sm: 4, lg: tiles.length }} spacing="sm" mb="md">
      {tiles.map((id) => {
        const t = tile(paper, id)
        return <KpiTile key={id} label={t.label} value={t.value} color={t.color} />
      })}
    </SimpleGrid>
  )
}
