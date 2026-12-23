import { browserTracingIntegration, captureException, init } from '@sentry/react';
import { scrubBreadcrumb, scrubEvent } from './scrub';

// Loaded only when VITE_SENTRY_DSN is set (see ./index.ts), so a build without it ships no SDK.
// Named imports only: returning the namespace kept the whole SDK (replay, feedback) in the chunk.
export function initSentry(dsn: string): { captureException: typeof captureException } {
  init({
    dsn,
    environment: import.meta.env.MODE,
    // Owner ruling 2026-12-22: no personal data. Every category off, then scrubbed again below.
    dataCollection: {
      userInfo: false,
      cookies: false,
      httpHeaders: false,
      httpBodies: [],
      urlQueryParams: false,
    },
    integrations: [browserTracingIntegration()],
    tracesSampleRate: 0.05,
    // Empty: a sentry-trace header on API calls would add a CORS preflight the backend
    // does not allow. Session replay is deliberately not installed.
    tracePropagationTargets: [],
    beforeSend: scrubEvent,
    beforeSendTransaction: scrubEvent,
    beforeBreadcrumb: scrubBreadcrumb,
  });
  return { captureException };
}
