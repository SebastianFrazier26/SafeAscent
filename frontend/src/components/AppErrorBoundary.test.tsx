import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '../test/utils';
import AppErrorBoundary from './AppErrorBoundary';
import { reportError } from '../monitoring';

vi.mock('../monitoring', () => ({ reportError: vi.fn() }));

function Boom(): never {
  throw new Error('render failed');
}

describe('AppErrorBoundary', () => {
  it('shows a reload screen and reports the error', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    render(
      <AppErrorBoundary>
        <Boom />
      </AppErrorBoundary>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong');
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
    expect(reportError).toHaveBeenCalledWith(expect.objectContaining({ message: 'render failed' }));
  });
});
