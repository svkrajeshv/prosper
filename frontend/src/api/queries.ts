import { notifications } from '@mantine/notifications'
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { api, call, describeError } from './client'
import type { PaperSummary, SettingsPatch, State, WatchItem, WatchItemCreate, WatchItemPatch } from './types'

export const STATE_KEY = ['state'] as const

/** Refresh about as often as the engine works, but never slower than 3 s or faster than 1 s. */
export function pollMs(pollSeconds: number | undefined): number {
  if (!pollSeconds || !Number.isFinite(pollSeconds)) return 3000
  return Math.min(3000, Math.max(1000, pollSeconds * 1000))
}

export function useAppState() {
  return useQuery({
    queryKey: STATE_KEY,
    queryFn: () => call(api.GET('/api/v1/state')),
    refetchInterval: (query) => pollMs(query.state.data?.settings.poll_seconds),
    refetchIntervalInBackground: true,         // keep alerts and sounds working in a background tab
  })
}

export function useMeta() {
  return useQuery({ queryKey: ['meta'], queryFn: () => call(api.GET('/api/v1/meta')), staleTime: Infinity })
}

function patchState(qc: QueryClient, update: (state: State) => State) {
  qc.setQueryData<State>(STATE_KEY, (state) => (state ? update(state) : state))
}

function useAction<TVars, TData>(
  failureTitle: string,
  run: (vars: TVars) => Promise<TData>,
  apply?: (qc: QueryClient, data: TData, vars: TVars) => void,
) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: run,
    onSuccess: (data, vars) => {
      apply?.(qc, data, vars)
      void qc.invalidateQueries({ queryKey: STATE_KEY })
    },
    onError: (error) => {
      notifications.show({ color: 'red', title: failureTitle, message: describeError(error) })
    },
  })
}

export const useUpdateSettings = () =>
  useAction('Setting not saved',
    (patch: SettingsPatch) => call(api.PATCH('/api/v1/settings', { body: patch })),
    (qc, settings) => patchState(qc, (s) => ({ ...s, settings })))

export const useAddWatch = () =>
  useAction('Symbol not added', (item: WatchItemCreate) => call(api.POST('/api/v1/watchlist', { body: item })))

function replaceWatch(qc: QueryClient, item: WatchItem) {
  patchState(qc, (s) => ({ ...s, watch: s.watch.map((w) => (w.symbol === item.symbol ? { ...w, ...item } : w)) }))
}

export const useUpdateWatch = () =>
  useAction('Watchlist not updated',
    ({ symbol, patch }: { symbol: string; patch: WatchItemPatch }) =>
      call(api.PATCH('/api/v1/watchlist/{symbol}', { params: { path: { symbol } }, body: patch })),
    (qc, item) => replaceWatch(qc, item))

export const useRemoveWatch = () =>
  useAction('Symbol not removed',
    (symbol: string) => call(api.DELETE('/api/v1/watchlist/{symbol}', { params: { path: { symbol } } })),
    (qc, _data, symbol) => patchState(qc, (s) => ({ ...s, watch: s.watch.filter((w) => w.symbol !== symbol) })))

const setPaper = (qc: QueryClient, paper: PaperSummary) => patchState(qc, (s) => ({ ...s, paper }))

export const useClosePosition = () =>
  useAction('Position not closed',
    (key: string) => call(api.POST('/api/v1/paper/positions/{key}/close', { params: { path: { key } } })),
    setPaper)

export const useCloseAll = () =>
  useAction('Positions not closed', () => call(api.POST('/api/v1/paper/close-all')), setPaper)

export const useResetPaper = () =>
  useAction('Paper account not reset', () => call(api.POST('/api/v1/paper/reset')), setPaper)
