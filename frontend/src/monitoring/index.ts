type Reporter = { captureException: (error: unknown) => unknown };

let enabled = false;
let sentry: Reporter | null = null;
const pending: unknown[] = [];
const MAX_PENDING = 10;

export function startMonitoring(dsn: string | undefined = import.meta.env.VITE_SENTRY_DSN): Promise<void> {
  if (!dsn || enabled) return Promise.resolve();
  enabled = true;
  return import('./sentry').then(({ initSentry }) => {
    sentry = initSentry(dsn);
    for (const error of pending.splice(0)) sentry.captureException(error);
  });
}

// Errors caught before the SDK chunk arrives are held and sent once it does.
export function reportError(error: unknown): void {
  if (sentry) sentry.captureException(error);
  else if (enabled && pending.length < MAX_PENDING) pending.push(error);
}
