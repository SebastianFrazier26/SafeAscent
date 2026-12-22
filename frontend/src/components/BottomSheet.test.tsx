import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { render, screen } from '../test/utils';
import BottomSheet, { type SheetSnap } from './BottomSheet';

function Harness({ initial = 'peek' as SheetSnap }) {
  const [snap, setSnap] = useState<SheetSnap>(initial);
  return (
    <BottomSheet snap={snap} onSnapChange={setSnap} title="Search routes">
      <input aria-label="query" />
    </BottomSheet>
  );
}

const sheet = () => screen.getByRole('region', { name: 'Search routes' });
const handle = () => screen.getByRole('button', { name: /Search routes/ });

describe('BottomSheet', () => {
  it('is a labelled region whose handle reports and controls the content', () => {
    render(<Harness />);
    expect(sheet()).toHaveAttribute('data-snap', 'peek');
    expect(handle()).toHaveAttribute('aria-expanded', 'false');
    expect(document.getElementById(handle().getAttribute('aria-controls')!)).toContainElement(screen.getByLabelText('query'));
  });

  it('cycles peek -> half -> full -> peek on activation', async () => {
    render(<Harness />);
    for (const next of ['half', 'full', 'peek']) {
      await userEvent.click(handle());
      expect(sheet()).toHaveAttribute('data-snap', next);
    }
  });

  it('resizes with the arrow keys', async () => {
    render(<Harness />);
    handle().focus();
    await userEvent.keyboard('{ArrowUp}{ArrowUp}{ArrowUp}');
    expect(sheet()).toHaveAttribute('data-snap', 'full');
    await userEvent.keyboard('{ArrowDown}');
    expect(sheet()).toHaveAttribute('data-snap', 'half');
  });

  it('opens fully when focus enters the content, so a focused field clears the keyboard', async () => {
    render(<Harness />);
    await userEvent.click(screen.getByLabelText('query'));
    expect(sheet()).toHaveAttribute('data-snap', 'full');
  });

  it('collapses on Escape and returns focus to the handle', async () => {
    render(<Harness initial="full" />);
    await userEvent.click(screen.getByLabelText('query'));
    await userEvent.keyboard('{Escape}');
    expect(sheet()).toHaveAttribute('data-snap', 'peek');
    expect(handle()).toHaveFocus();
  });
});
