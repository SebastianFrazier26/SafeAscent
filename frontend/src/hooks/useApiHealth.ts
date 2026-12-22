import { useEffect, useState } from 'react';
import { healthCheck } from '../services/api';

export type ApiHealth = 'checking' | 'up' | 'down';

export const HEALTH_POLL_MS = 60_000;

// Polls only while the tab is visible and re-checks when it comes back or the network
// returns, so the header dot reflects the API rather than always reading "Live".
export function useApiHealth(pollMs: number = HEALTH_POLL_MS): ApiHealth {
  const [health, setHealth] = useState<ApiHealth>('checking');

  useEffect(() => {
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const check = async () => {
      clearTimeout(timer);
      controller?.abort();
      const current = new AbortController();
      controller = current;
      const ok = await healthCheck(current.signal);
      if (current.signal.aborted) return;
      setHealth(ok ? 'up' : 'down');
      if (document.visibilityState === 'visible') timer = setTimeout(check, pollMs);
    };

    const onVisible = () => {
      if (document.visibilityState === 'visible') void check();
    };
    const onOffline = () => setHealth('down');

    void check();
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('online', onVisible);
    window.addEventListener('offline', onOffline);
    return () => {
      clearTimeout(timer);
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('online', onVisible);
      window.removeEventListener('offline', onOffline);
    };
  }, [pollMs]);

  return health;
}
