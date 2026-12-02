import { Badge, Paper, Text, Tooltip } from '@mantine/core'
import type { ReactNode } from 'react'
import type { Chip } from '../api/types'
import { chipView } from '../lib/format'

/** Small coloured status pill. */
export function Pill({ color, children, tooltip }: { color: string; children: ReactNode; tooltip?: string }) {
  const pill = (
    <Badge color={color} variant="light" radius="xl" size="sm" style={{ textTransform: 'none' }}>
      {children}
    </Badge>
  )
  return tooltip ? <Tooltip label={tooltip} withArrow multiline maw={320}>{pill}</Tooltip> : pill
}

export function IndicatorChip({ chip }: { chip: Chip | null | undefined }) {
  const view = chipView(chip)
  if (!view) return <Text c="dimmed" span>-</Text>
  return <Pill color={view.color} tooltip={view.tooltip || undefined}>{view.label}</Pill>
}

export function KpiTile({ label, value, color }: { label: string; value: ReactNode; color?: string }) {
  return (
    <Paper withBorder p="sm" radius="md">
      <Text size="xs" c="indigo.3">{label}</Text>
      <Text fw={700} fz={22} c={color} mt={4} style={{ whiteSpace: 'nowrap' }}>{value}</Text>
    </Paper>
  )
}

export function SectionCard({ title, children, right }: { title: ReactNode; children: ReactNode; right?: ReactNode }) {
  return (
    <Paper withBorder p="md" radius="md">
      <Text component="h2" size="xs" fw={600} tt="uppercase" c="dimmed" mb="sm" mt={0} lts="0.08em"
        style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        {title}
        {right && <span style={{ marginLeft: 'auto', textTransform: 'none', letterSpacing: 0 }}>{right}</span>}
      </Text>
      {children}
    </Paper>
  )
}
