import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { GlobalErrorBoundary, GlobalErrorNotice, installGlobalErrorHandlers } from './components/GlobalErrorBoundary'

installGlobalErrorHandlers()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <>
      <GlobalErrorBoundary><App /></GlobalErrorBoundary>
      <GlobalErrorNotice />
    </>
  </StrictMode>,
)
