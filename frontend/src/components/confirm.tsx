import { Text } from '@mantine/core'
import { modals } from '@mantine/modals'

/** Ask before an action that cannot be undone. */
export function confirmAction(title: string, message: string, confirmLabel: string, onConfirm: () => void) {
  modals.openConfirmModal({
    title,
    children: <Text size="sm">{message}</Text>,
    labels: { confirm: confirmLabel, cancel: 'Cancel' },
    confirmProps: { color: 'red' },
    onConfirm,
  })
}
