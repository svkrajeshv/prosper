import { Button, Group, Stack } from '@mantine/core'
import { useLocalStorage } from '@mantine/hooks'
import { useAppState } from '../api/queries'
import { PaperKpis } from '../components/PaperKpis'
import { SidePanel } from './dashboard/SidePanel'
import { AlertsFeed, SignalStatus } from './dashboard/SignalStatus'
import { WatchlistTable } from './dashboard/WatchlistTable'
import classes from './DashboardPage.module.css'

export function DashboardPage() {
  const { data: state } = useAppState()
  // Same key and format as the classic dashboard, so the choice carries over.
  const [hideSide, setHideSide] = useLocalStorage<boolean>({
    key: 'hideSide', defaultValue: false, serialize: (v) => (v ? '1' : ''), deserialize: (v) => v === '1',
  })
  if (!state) return null

  return (
    <>
      <PaperKpis paper={state.paper} tiles={['signals', 'open', 'opened', 'unreal', 'realized', 'mtm', 'day']} />
      <Group justify="flex-end" mb="xs">
        <Button size="xs" variant="default" onClick={() => setHideSide(!hideSide)}>
          {hideSide ? '▶ Show panel' : '◀ Hide panel'}
        </Button>
      </Group>
      <div className={classes.grid} data-side={hideSide ? 'hidden' : 'shown'}>
        {!hideSide && <SidePanel state={state} />}
        <Stack gap="md" miw={0}>
          <WatchlistTable watch={state.watch} settings={state.settings} />
          <SignalStatus watch={state.watch} />
          <AlertsFeed alerts={state.alerts} />
        </Stack>
      </div>
    </>
  )
}
