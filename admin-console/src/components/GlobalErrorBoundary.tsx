import { Component, useEffect, useState } from 'react';
import type { ErrorInfo, ReactNode } from 'react';
import { reportClientError, PROJECT_ERROR_MESSAGE } from '../lib/api';

let handlersInstalled = false;

export function installGlobalErrorHandlers() {
  if (handlersInstalled) return;
  handlersInstalled = true;
  window.addEventListener('error', (event) => {
    reportClientError(event.error || event.message, 'window.error');
  });
  window.addEventListener('unhandledrejection', (event) => {
    reportClientError(event.reason, 'unhandledrejection');
  });
}

export class GlobalErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    reportClientError(new Error(`${error.message}\n${info.componentStack || ''}`), 'react-render');
  }

  render() {
    if (this.state.failed) {
      return (
        <main className="global-error-screen" role="alert">
          <span className="global-error-mark">!</span>
          <h1>{PROJECT_ERROR_MESSAGE}</h1>
          <button onClick={() => window.location.reload()}>重新加载</button>
        </main>
      );
    }
    return this.props.children;
  }
}

export function GlobalErrorNotice() {
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const show = () => setVisible(true);
    window.addEventListener('ai-project-error', show);
    return () => window.removeEventListener('ai-project-error', show);
  }, []);

  if (!visible) return null;
  return (
    <div className="global-error-notice" role="alert">
      <span>{PROJECT_ERROR_MESSAGE}</span>
      <button onClick={() => window.location.reload()}>重新加载</button>
    </div>
  );
}