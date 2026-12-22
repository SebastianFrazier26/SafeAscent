export type SheetSnap = 'peek' | 'half' | 'full';

export const SNAPS: SheetSnap[] = ['peek', 'half', 'full'];
export const HANDLE_HEIGHT = 40;
export const FULL_GAP = 8;
// A fling faster than this (px/ms) moves one snap in its direction even on a short drag.
const FLING_VELOCITY = 0.5;
export const DRAG_SLOP = 6;
export const VELOCITY_STALE_MS = 100;

export const SNAP_LABEL: Record<SheetSnap, string> = {
  peek: 'collapsed',
  half: 'half open',
  full: 'fully open',
};

// Visible height per snap in CSS, so resting positions need no measuring; only a drag
// reads the sheet's pixel height.
export const visibleCss = (snap: SheetSnap, peekHeight: number): string =>
  snap === 'peek' ? `${peekHeight}px` : snap === 'half' ? '50%' : `calc(100% - ${FULL_GAP}px)`;

export const nearestSnap = (
  visiblePx: number,
  containerPx: number,
  peekHeight: number,
  velocity: number,
  from: SheetSnap,
): SheetSnap => {
  const fromIndex = SNAPS.indexOf(from);
  if (Math.abs(velocity) > FLING_VELOCITY) {
    // Positive velocity is downward (closing).
    const next = fromIndex + (velocity > 0 ? -1 : 1);
    return SNAPS[Math.min(SNAPS.length - 1, Math.max(0, next))];
  }
  const heights: Record<SheetSnap, number> = {
    peek: peekHeight,
    half: containerPx / 2,
    full: containerPx - FULL_GAP,
  };
  return SNAPS.reduce((best, snap) =>
    Math.abs(heights[snap] - visiblePx) < Math.abs(heights[best] - visiblePx) ? snap : best,
  );
};

