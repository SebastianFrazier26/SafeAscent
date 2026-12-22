import { lazy, Suspense, useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { render, screen } from '../test/utils';
import ChunkErrorBoundary from './ChunkErrorBoundary';

describe('ChunkErrorBoundary', () => {
  it('turns a failed chunk load into a prompt, and Try again loads a fresh lazy component', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let attempts = 0;
    const load = () => {
      attempts += 1;
      return attempts === 1
        ? Promise.reject(new TypeError('Failed to fetch dynamically imported module'))
        : Promise.resolve({ default: () => <p>analytics loaded</p> });
    };
    const onClose = vi.fn();

    function Harness() {
      const [Modal, setModal] = useState(() => lazy(load));
      return (
        <ChunkErrorBoundary onRetry={() => setModal(() => lazy(load))} onClose={onClose}>
          <Suspense fallback={<p>loading</p>}>
            <Modal />
          </Suspense>
        </ChunkErrorBoundary>
      );
    }

    render(<Harness />);
    expect(await screen.findByText("Couldn't load route details")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload page' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('analytics loaded')).toBeInTheDocument();
    expect(attempts).toBe(2);
  });

  it('Close resets and hands control back', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const onClose = vi.fn();
    const Broken = lazy(() => Promise.reject(new Error('404')));
    render(
      <ChunkErrorBoundary onRetry={() => {}} onClose={onClose}>
        <Suspense fallback={null}>
          <Broken />
        </Suspense>
      </ChunkErrorBoundary>,
    );
    await userEvent.click(await screen.findByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalled();
  });
});
