import { describe, expect, it } from 'vitest';
import { nearestSnap, visibleCss } from './sheetSnap';

const H = 700;
const PEEK = 148;

describe('nearestSnap', () => {
  it.each([
    [150, 'peek'],
    [240, 'peek'],
    [260, 'half'],
    [330, 'half'],
    [350, 'half'],
    [520, 'half'],
    [540, 'full'],
    [690, 'full'],
  ] as const)('rests a slow drag at %ipx visible on %s', (visible, snap) => {
    expect(nearestSnap(visible, H, PEEK, 0, 'half')).toBe(snap);
  });

  it('moves one snap in the direction of a fling, whatever the distance', () => {
    expect(nearestSnap(360, H, PEEK, -1, 'half')).toBe('full');
    expect(nearestSnap(340, H, PEEK, 1, 'half')).toBe('peek');
  });

  it('clamps a fling at the ends', () => {
    expect(nearestSnap(150, H, PEEK, 2, 'peek')).toBe('peek');
    expect(nearestSnap(690, H, PEEK, -2, 'full')).toBe('full');
  });
});

describe('visibleCss', () => {
  it('maps each snap to a CSS height', () => {
    expect(visibleCss('peek', PEEK)).toBe('148px');
    expect(visibleCss('half', PEEK)).toBe('50%');
    expect(visibleCss('full', PEEK)).toBe('calc(100% - 8px)');
  });
});
