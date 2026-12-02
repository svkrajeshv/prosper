import { useState } from 'react'
import { NumberInput, type NumberInputProps } from '@mantine/core'

interface Props extends Omit<NumberInputProps, 'value' | 'onChange' | 'onBlur'> {
  value: number | null | undefined
  /** Called on blur / Enter when the value changed. `null` means the box was cleared. */
  onCommit: (value: number | null) => void
  /** Allow clearing the box (commits `null`); otherwise clearing restores the saved value. */
  allowEmpty?: boolean
}

/**
 * Number box for values that live on the server. While the user is typing, the periodic refresh does
 * not overwrite the draft; the change is sent once, when the box loses focus or Enter is pressed.
 */
export function CommitNumberInput({ value, onCommit, allowEmpty = false, ...rest }: Props) {
  const [draft, setDraft] = useState<string | number | null>(null)

  const commit = () => {
    if (draft === null) return
    setDraft(null)
    const next = draft === '' ? null : Number(draft)
    if (next === null ? !allowEmpty : Number.isNaN(next)) return
    if (next !== (value ?? null)) onCommit(next)
  }

  return (
    <NumberInput
      {...rest}
      value={draft ?? value ?? ''}
      onChange={setDraft}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') e.currentTarget.blur()
        if (e.key === 'Escape') {
          setDraft(null)
          e.currentTarget.blur()
        }
      }}
    />
  )
}
