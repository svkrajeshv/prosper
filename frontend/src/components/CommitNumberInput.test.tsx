import { MantineProvider } from '@mantine/core'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CommitNumberInput } from './CommitNumberInput'

function setup(value: number | null, allowEmpty = false) {
  const onCommit = vi.fn()
  const view = render(
    <MantineProvider>
      <CommitNumberInput aria-label="SL" value={value} onCommit={onCommit} allowEmpty={allowEmpty} />
    </MantineProvider>,
  )
  return { onCommit, input: screen.getByRole('textbox', { name: 'SL' }), view }
}

describe('CommitNumberInput', () => {
  it('sends the new value once, on Enter', async () => {
    const { onCommit, input } = setup(20)
    await userEvent.clear(input)
    await userEvent.type(input, '15{Enter}')
    expect(onCommit).toHaveBeenCalledTimes(1)
    expect(onCommit).toHaveBeenCalledWith(15)
  })

  it('keeps the draft while the server value refreshes', async () => {
    const { input, view } = setup(20)
    await userEvent.clear(input)
    await userEvent.type(input, '7')
    view.rerender(
      <MantineProvider>
        <CommitNumberInput aria-label="SL" value={25} onCommit={() => {}} />
      </MantineProvider>,
    )
    expect(input).toHaveValue('7')
  })

  it('sends null when an optional box is cleared, and nothing when unchanged', async () => {
    const optional = setup(15, true)
    await userEvent.clear(optional.input)
    await userEvent.tab()
    expect(optional.onCommit).toHaveBeenCalledWith(null)
    optional.view.unmount()

    const unchanged = setup(15)
    await userEvent.click(unchanged.input)
    await userEvent.tab()
    expect(unchanged.onCommit).not.toHaveBeenCalled()
  })

  it('restores the saved value when a required box is cleared', async () => {
    const { onCommit, input } = setup(2)
    await userEvent.clear(input)
    await userEvent.tab()
    expect(onCommit).not.toHaveBeenCalled()
    expect(input).toHaveValue('2')
  })
})
