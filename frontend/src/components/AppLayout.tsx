import { Alert, Anchor, Badge, Box, Button, Group, Loader, Tooltip, Title } from '@mantine/core'
import { NavLink, Outlet } from 'react-router'
import { describeError } from '../api/client'
import { useAppState, useCloseAll, useResetPaper } from '../api/queries'
import { dataStatus } from '../lib/format'
import { useTradeSounds } from '../lib/useTradeSounds'
import { confirmAction } from './confirm'
import classes from './AppLayout.module.css'

/** Screens not rebuilt yet open in the classic dashboard. */
const CLASSIC = [
  { label: '💰 P&L', href: '/#pnl' },
  { label: '⚙ Settings', href: '/#settings' },
  { label: 'Logs', href: '/#logs' },
]

export function AppLayout() {
  const state = useAppState()
  const closeAll = useCloseAll()
  const reset = useResetPaper()
  useTradeSounds(state.data)

  const s = state.data
  const status = s ? dataStatus(s) : null

  return (
    <Box p="md" maw={1800} mx="auto">
      <Group component="header" gap="sm" mb="md" wrap="wrap">
        <Title order={1} fz={18}>Prosper</Title>
        {status ? (
          <Tooltip label={status.detail} withArrow>
            <Badge role="status" aria-label={status.detail} color={status.live ? 'teal' : 'red'} variant="light"
              style={{ textTransform: 'none' }}>
              {status.label}
            </Badge>
          </Tooltip>
        ) : (
          <Loader size="xs" aria-label="Loading" />
        )}
        <Button size="xs" variant="default" c="red" disabled={!s} loading={closeAll.isPending}
          onClick={() => confirmAction('Square off all', 'Square off ALL open paper positions now?', 'Square off all',
            () => closeAll.mutate())}>
          ⏹ Square off all
        </Button>
        <Button size="xs" variant="default" disabled={!s} loading={reset.isPending}
          onClick={() => confirmAction('Reset paper account', 'Clear all paper positions and trade history?', 'Reset',
            () => reset.mutate())}>
          Reset paper account
        </Button>
        <Group component="nav" gap={6} ml="auto" wrap="wrap" aria-label="Pages">
          <NavLink to="/" end className={classes.tab}>Dashboard</NavLink>
          <NavLink to="/positions" className={classes.tab}>📌 Positions</NavLink>
          {CLASSIC.map((link) => (
            <Tooltip key={link.href} label="Opens in the classic dashboard" withArrow>
              <Anchor href={link.href} className={classes.tab} underline="never">{link.label} ↗</Anchor>
            </Tooltip>
          ))}
        </Group>
      </Group>

      {s?.status.warn && <Alert color="red" mb="md" role="alert">{s.status.warn}</Alert>}
      {state.isError && (
        <Alert color="red" mb="md" role="alert" title="Dashboard state unavailable">
          {describeError(state.error)}{s ? ' - showing the last data received.' : ''}
        </Alert>
      )}

      {s ? <Outlet /> : !state.isError && <Loader mx="auto" mt="xl" display="block" />}
    </Box>
  )
}
