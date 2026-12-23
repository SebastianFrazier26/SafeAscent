import { useState } from 'react';
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Link, Typography } from '@mui/material';

// Draft text (2026-12-22), flagged for the owner's review. Time-neutral on purpose: served scores
// are monthly today and are moving to daily, so the copy claims neither until that work lands.
const PARAGRAPHS = [
  'Each score is a statistical estimate of how the risk of an accident on this route compares with other routes of the same type. It is built from past accident reports, the route’s type and location, how much similar routes are climbed, and weather.',
  'The number is relative, not absolute: it ranks the route against similar routes on a 0–100 scale. It is not the chance that something goes wrong, and a lower number does not mean a route is safe.',
  'Accident reporting is incomplete, so some routes have too little evidence to score (gray) or no score yet (an empty ring). A hatched marker means the estimate has a wide likely range.',
  'Scores know nothing about current conditions on the route, your party, or your experience. They are not safety advice. Climbing is dangerous: check the route page, current conditions and local sources, and use your own judgment.',
];

export default function HowScoresWork({ label = 'How scores work' }: { label?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Link component="button" type="button" variant="caption" onClick={() => setOpen(true)} sx={{ verticalAlign: 'baseline' }}>
        {label}
      </Link>
      <Dialog open={open} onClose={() => setOpen(false)} aria-labelledby="how-scores-work-title" maxWidth="sm" fullWidth>
        <DialogTitle id="how-scores-work-title">How scores work</DialogTitle>
        <DialogContent>
          {PARAGRAPHS.map((text) => (
            <Typography key={text.slice(0, 24)} variant="body2" paragraph>
              {text}
            </Typography>
          ))}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpen(false)}>Close</Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
