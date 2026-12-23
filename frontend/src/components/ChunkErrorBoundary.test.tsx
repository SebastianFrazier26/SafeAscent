import { lazy, Suspense, useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { render, screen, waitFor } from '../test/utils';
import ChunkErrorBoundary from './ChunkErrorBoundary';

const TITLE = "Couldn't load route details";

// Mirrors MapView: the subtree stays mounted once opened, `open` follows the selected route,
// and a retry swaps in a fresh lazy component because React.lazy caches a rejected import.
function makeHarness(outcomes: ('fail' | 'ok')[]) {
  let attempts = 0;
  const load = () => {
    const outcome = outcomes[Math.min(attempts, outcomes.length - 1)];
    attempts += 1;
    return outcome === 'fail'
      ? Promise.reject(new TypeError('Failed to fetch dynamically imported module'))
      : Promise.resolve({ default: ({ open }: { open: boolean }) => (open ? <p>analytics loaded</p> : null) });
  };
  function Harness() {
    const [open, setOpen] = useState(true);
    const [Modal, setModal] = useState(() => lazy(load));
    return (
      <>
        <button type="button" onClick={() => setOpen(true)}>open route</button>
        <ChunkErrorBoundary open={open} onRetry={() => setModal(() => lazy(load))} onClose={() => setOpen(false)}>
          <Suspense fallback={null}>
            <Modal open={open} />
          </Suspense>
        </ChunkErrorBoundary>
      </>
    );
  }
  return { Harness, attempts: () => attempts };
}

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('ChunkErrorBoundary', () => {
  it('turns a failed chunk load into a prompt, and Try again loads a fresh lazy component', async () => {
    const { Harness, attempts } = makeHarness(['fail', 'ok']);
    render(<Harness />);
    expect(await screen.findByText(TITLE)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload page' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('analytics loaded')).toBeInTheDocument();
    expect(attempts()).toBe(2);
  });

  it('stays closed after Close, and retries with a fresh load on the next open', async () => {
    const { Harness, attempts } = makeHarness(['fail', 'ok']);
    render(<Harness />);
    await userEvent.click(await screen.findByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByText(TITLE)).not.toBeInTheDocument());
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument();
    expect(attempts()).toBe(1);

    await userEvent.click(screen.getByRole('button', { name: 'open route' }));
    expect(await screen.findByText('analytics loaded')).toBeInTheDocument();
    expect(attempts()).toBe(2);
  });

  it('shows the prompt again when the reopened load fails too', async () => {
    const { Harness } = makeHarness(['fail']);
    render(<Harness />);
    await userEvent.click(await screen.findByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByText(TITLE)).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole('button', { name: 'open route' }));
    expect(await screen.findByText(TITLE)).toBeInTheDocument();
  });
});
