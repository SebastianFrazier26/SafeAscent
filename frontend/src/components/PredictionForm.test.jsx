import { afterEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { render, screen, waitFor } from '../test/utils';
import PredictionForm from './PredictionForm';

const json = (body, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));

afterEach(() => vi.unstubAllGlobals());

describe('PredictionForm search', () => {
  it('labels the search input', () => {
    render(<PredictionForm onRouteSelect={() => {}} />);
    expect(screen.getByLabelText(/Route Name/)).toBeInTheDocument();
  });

  it('aborts the superseded search so a late reply cannot replace newer options', async () => {
    const signals = [];
    vi.stubGlobal('fetch', vi.fn((url, { signal }) => {
      signals.push({ url, signal });
      const q = new URL(url).searchParams.get('search');
      if (url.includes('/locations')) return json({ data: [] });
      return json({ data: [{ mp_route_id: 1, name: `Route ${q}`, type: 'Trad' }] });
    }));
    render(<PredictionForm onRouteSelect={() => {}} />);
    const input = screen.getByRole('combobox');
    await userEvent.type(input, 'mo');
    await waitFor(() => expect(signals.length).toBe(2));
    await userEvent.type(input, 'b');
    await waitFor(() => expect(signals.length).toBe(4));
    expect(signals[0].signal.aborted).toBe(true);
    expect(signals[2].signal.aborted).toBe(false);
    expect(await screen.findByText('Route mob')).toBeInTheDocument();
    expect(screen.queryByText('Route mo')).not.toBeInTheDocument();
  });

  it('says search is unavailable on an HTTP error instead of "No results"', async () => {
    vi.stubGlobal('fetch', vi.fn(() => json({ detail: 'boom' }, 503)));
    render(<PredictionForm onRouteSelect={() => {}} />);
    await userEvent.type(screen.getByRole('combobox'), 'moby');
    expect(await screen.findByText(/Search is unavailable/)).toBeInTheDocument();
  });
});
