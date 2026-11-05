import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { ErrorBoundary } from './components/ErrorBoundary'
import { LanguageProvider } from './i18n/LanguageProvider'
import { ThemeProvider } from './theme/ThemeProvider'
import { reloadOnStaleChunk } from './lib/staleChunk'
import './index.css'

// A page loaded on demand whose file a deploy has replaced reloads the tab once (lib/staleChunk.ts).
reloadOnStaleChunk()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ThemeProvider>
      <LanguageProvider>
        <ErrorBoundary label="errorBoundary.appLabel">
          <App />
        </ErrorBoundary>
      </LanguageProvider>
    </ThemeProvider>
  </React.StrictMode>,
)
