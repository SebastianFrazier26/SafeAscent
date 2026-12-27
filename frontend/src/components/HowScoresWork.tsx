import { useState } from 'react';
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Link, Typography } from '@mui/material';
import { HOW_SCORES_WORK_PARAGRAPHS } from '../utils/howScoresWork';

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
          {HOW_SCORES_WORK_PARAGRAPHS.map((text) => (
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
