import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { healthCheck } from '../services/api';
import { useApiHealth } from './useApiHealth';

vi.mock('../services/api', () => ({ healthCheck: vi.fn() }));

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(healthCheck).mockReset();
});
afterEach(() => vi.useRealTimers());

describe('useApiHealth', () => {
  it('starts as checking, then reports up', async () => {
    vi.mocked(healthCheck).mockResolvedValue(true);
    const { result } = renderHook(() => useApiHealth(1000));
    expect(result.current).toBe('checking');
    await flush();
    expect(result.current).toBe('up');
  });

  it('reports down when the health check fails, and recovers on the next poll', async () => {
    vi.mocked(healthCheck).mockResolvedValueOnce(false).mockResolvedValue(true);
    const { result } = renderHook(() => useApiHealth(1000));
    await flush();
    expect(result.current).toBe('down');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(result.current).toBe('up');
    expect(healthCheck).toHaveBeenCalledTimes(2);
  });

  it('goes down at once when the browser goes offline', async () => {
    vi.mocked(healthCheck).mockResolvedValue(true);
    const { result } = renderHook(() => useApiHealth(1000));
    await flush();
    act(() => { window.dispatchEvent(new Event('offline')); });
    expect(result.current).toBe('down');
  });

  it('stops polling on unmount', async () => {
    vi.mocked(healthCheck).mockResolvedValue(true);
    const { unmount } = renderHook(() => useApiHealth(1000));
    await flush();
    unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(healthCheck).toHaveBeenCalledTimes(1);
  });
});
