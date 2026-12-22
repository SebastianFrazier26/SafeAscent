import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { act } from '@testing-library/react';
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

describe('BottomSheet drag', () => {
  // jsdom lays nothing out, so the container and sheet heights are stubbed.
  const setup = (initial: SheetSnap) => {
    render(
      <div style={{ position: 'relative' }} data-testid="container">
        <Harness initial={initial} />
      </div>,
    );
    Object.defineProperty(screen.getByTestId('container'), 'clientHeight', { value: 700 });
    const sheetEl = sheet();
    sheetEl.getBoundingClientRect = () => ({ height: initial === 'peek' ? 148 : 350 }) as DOMRect;
  };
  const pointer = (type: string, clientY: number, timeStamp: number) => {
    const ev = new MouseEvent(type, { bubbles: true, clientY });
    // React reads a 0 timeStamp as missing and substitutes Date.now(), so offset every stamp.
    Object.defineProperty(ev, 'timeStamp', { value: 1000 + timeStamp });
    Object.defineProperty(ev, 'pointerId', { value: 1 });
    handle().dispatchEvent(ev);
  };

  it('snaps a slow drag to the nearest height', () => {
    setup('peek');
    act(() => {
      pointer('pointerdown', 600, 0);
      pointer('pointermove', 400, 400);
      pointer('pointermove', 400, 800);
      pointer('pointerup', 400, 1000);
    });
    expect(sheet()).toHaveAttribute('data-snap', 'half');
  });

  it('treats a quick flick as one step in its direction', () => {
    setup('half');
    act(() => {
      pointer('pointerdown', 400, 0);
      pointer('pointermove', 380, 10);
      pointer('pointerup', 370, 20);
    });
    expect(sheet()).toHaveAttribute('data-snap', 'full');
  });

  it('ignores the speed of a drag that paused before release', () => {
    setup('half');
    act(() => {
      pointer('pointerdown', 400, 0);
      pointer('pointermove', 380, 10);
      pointer('pointerup', 380, 500);
    });
    expect(sheet()).toHaveAttribute('data-snap', 'half');
  });
});
