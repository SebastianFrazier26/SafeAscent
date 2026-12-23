import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { ThemeProvider } from '@mui/material/styles'
import CssBaseline from '@mui/material/CssBaseline'
import '@fontsource/roboto/400.css'
import '@fontsource/roboto/500.css'
import '@fontsource/roboto/700.css'
import './index.css'
import Root from './Root'
import AppErrorBoundary from './components/AppErrorBoundary'
import { startMonitoring } from './monitoring'
import theme from './theme'

startMonitoring()

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <AppErrorBoundary>
        <Root />
      </AppErrorBoundary>
    </ThemeProvider>
  </StrictMode>,
)
