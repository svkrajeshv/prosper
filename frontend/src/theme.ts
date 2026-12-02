import { createTheme } from '@mantine/core'

export const theme = createTheme({
  primaryColor: 'indigo',
  fontFamily: 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
  defaultRadius: 'md',
  colors: {
    // Same dark palette as the classic dashboard (#0e1116 page, #171b22 cards, #2a303a borders).
    dark: ['#e6e9ee', '#b8bfca', '#8b94a3', '#5c6573', '#2a303a', '#232831', '#171b22', '#12161d', '#0e1116', '#0a0c10'],
  },
})
