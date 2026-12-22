import { useId, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react';
import { Box, ButtonBase, Paper, Typography } from '@mui/material';
import { VELOCITY_STALE_MS, DRAG_SLOP, HANDLE_HEIGHT, SNAPS, SNAP_LABEL, FULL_GAP, nearestSnap, visibleCss, type SheetSnap } from '../utils/sheetSnap';

export type { SheetSnap };


type Props = {
  snap: SheetSnap;
  onSnapChange: (snap: SheetSnap) => void;
  title: string;
  peekHeight?: number;
  children: ReactNode;
};

/**
 * Map-first phone layout: a sheet over the bottom of the map with three resting heights.
 * Dragged by its handle only, so scrolling the content never fights the drag. Focus moving
 * into collapsed content (Tab, or tapping the search field) opens it fully, which keeps a
 * focused input above the on-screen keyboard; Escape collapses it and returns focus to the
 * handle.
 */
export default function BottomSheet({ snap, onSnapChange, title, peekHeight = 148, children }: Props) {
  const sheetRef = useRef<HTMLDivElement>(null);
  const handleRef = useRef<HTMLButtonElement>(null);
  const drag = useRef<{ startY: number; startVisible: number; containerPx: number; lastY: number; lastT: number; velocity: number } | null>(null);
  const suppressClickAfterDrag = useRef(false);
  const [dragVisible, setDragVisible] = useState<number | null>(null);
  const contentId = useId();

  const onPointerDown = (e: PointerEvent<HTMLButtonElement>) => {
    const sheet = sheetRef.current;
    const container = sheet?.parentElement;
    if (!sheet || !container) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const containerPx = container.clientHeight;
    drag.current = {
      startY: e.clientY,
      startVisible: sheet.getBoundingClientRect().height,
      containerPx,
      lastY: e.clientY,
      lastT: e.timeStamp,
      velocity: 0,
    };
  };

  const onPointerMove = (e: PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    if (!d) return;
    const dt = e.timeStamp - d.lastT;
    if (dt > 0) d.velocity = (e.clientY - d.lastY) / dt;
    d.lastY = e.clientY;
    d.lastT = e.timeStamp;
    const visible = d.startVisible - (e.clientY - d.startY);
    setDragVisible(Math.min(d.containerPx - FULL_GAP, Math.max(HANDLE_HEIGHT, visible)));
  };

  const endDrag = (e: PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    drag.current = null;
    if (!d) return;
    const moved = Math.abs(e.clientY - d.startY);
    // A finger that stopped before lifting is not a fling, however fast it moved earlier.
    const velocity = e.timeStamp - d.lastT > VELOCITY_STALE_MS ? 0 : d.velocity;
    setDragVisible(null);
    // A tap is handled by onClick; only a real drag snaps here, and swallows the click after it.
    suppressClickAfterDrag.current = moved >= DRAG_SLOP;
    if (!suppressClickAfterDrag.current) return;
    const visible = d.startVisible - (e.clientY - d.startY);
    onSnapChange(nearestSnap(visible, d.containerPx, peekHeight, velocity, snap));
  };

  const onClick = () => {
    if (suppressClickAfterDrag.current) {
      suppressClickAfterDrag.current = false;
      return;
    }
    onSnapChange(snap === 'peek' ? 'half' : snap === 'half' ? 'full' : 'peek');
  };

  const onHandleKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    const i = SNAPS.indexOf(snap);
    if (e.key === 'ArrowUp' && i < SNAPS.length - 1) {
      e.preventDefault();
      onSnapChange(SNAPS[i + 1]);
    } else if (e.key === 'ArrowDown' && i > 0) {
      e.preventDefault();
      onSnapChange(SNAPS[i - 1]);
    }
  };

  const onSheetKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    // An open search popup handles its own Escape (and marks it handled) before the sheet does.
    if (e.key === 'Escape' && !e.defaultPrevented && snap !== 'peek') {
      onSnapChange('peek');
      handleRef.current?.focus();
    }
  };

  const onContentFocus = () => {
    if (snap !== 'full') onSnapChange('full');
  };

  const height = dragVisible !== null ? `${dragVisible}px` : visibleCss(snap, peekHeight);

  return (
    <Paper
      ref={sheetRef}
      component="section"
      aria-label={title}
      elevation={8}
      onKeyDown={onSheetKeyDown}
      data-snap={snap}
      sx={{
        position: 'absolute',
        left: 0,
        right: 0,
        bottom: 0,
        zIndex: 3,
        height,
        display: 'flex',
        flexDirection: 'column',
        borderTopLeftRadius: 16,
        borderTopRightRadius: 16,
        overflow: 'hidden',
        transition: dragVisible !== null ? 'none' : 'height 220ms ease-out',
        '@media (prefers-reduced-motion: reduce)': { transition: 'none' },
        pb: 'env(safe-area-inset-bottom)',
      }}
    >
      <ButtonBase
        ref={handleRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onClick={onClick}
        onKeyDown={onHandleKeyDown}
        aria-controls={contentId}
        aria-expanded={snap !== 'peek'}
        aria-label={`${title}, ${SNAP_LABEL[snap]}. Activate to ${snap === 'full' ? 'collapse' : 'expand'}; arrow keys resize.`}
        sx={{
          flexShrink: 0,
          height: HANDLE_HEIGHT,
          width: '100%',
          flexDirection: 'column',
          gap: 0.5,
          touchAction: 'none',
          cursor: 'grab',
        }}
      >
        <Box aria-hidden sx={{ width: 40, height: 5, borderRadius: 3, bgcolor: 'grey.600' }} />
        <Typography variant="caption" color="text.secondary" aria-hidden>
          {title}
        </Typography>
      </ButtonBase>
      <Box
        id={contentId}
        onFocus={onContentFocus}
        sx={{ flex: 1, minHeight: 0, overflowY: snap === 'peek' ? 'hidden' : 'auto', overscrollBehavior: 'contain', px: 2, pb: 2 }}
      >
        {children}
      </Box>
    </Paper>
  );
}
