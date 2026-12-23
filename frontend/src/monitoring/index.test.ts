import { beforeEach, describe, expect, it, vi } from 'vitest';

const captureException = vi.fn();
const initSentry = vi.fn(() => ({ captureException }));
vi.mock('./sentry', () => ({ initSentry }));

beforeEach(() => {
  vi.resetModules();
  captureException.mockReset();
  initSentry.mockClear();
});

describe('monitoring', () => {
  it('does nothing without a DSN', async () => {
    const m = await import('./index');
    await m.startMonitoring('');
    m.reportError(new Error('x'));
    expect(initSentry).not.toHaveBeenCalled();
    expect(captureException).not.toHaveBeenCalled();
  });

  it('initialises with the DSN and flushes errors reported before the SDK loaded', async () => {
    const m = await import('./index');
    const started = m.startMonitoring('https://key@o0.ingest.sentry.io/1');
    const early = new Error('early');
    m.reportError(early);
    await started;
    expect(initSentry).toHaveBeenCalledWith('https://key@o0.ingest.sentry.io/1');
    expect(captureException).toHaveBeenCalledWith(early);
    m.reportError(new Error('late'));
    expect(captureException).toHaveBeenCalledTimes(2);
  });
});
