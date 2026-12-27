import { useState } from 'react';
import { Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, Link, Typography, useMediaQuery } from '@mui/material';
import type { Theme } from '@mui/material/styles';
import HowScoresWork from './HowScoresWork';
import NewTabHint from './NewTabHint';
import { NOTICE_PARAGRAPHS, acceptNotice, hasAcceptedNotice } from '../utils/notice';

export default function FirstVisitNotice() {
  // Read synchronously on first render: a returning visitor never sees the dialog flash.
  const [open, setOpen] = useState(() => !hasAcceptedNotice());
  const fullScreen = useMediaQuery((theme: Theme) => theme.breakpoints.down('sm'), { noSsr: true });

  const accept = () => {
    acceptNotice();
    setOpen(false);
  };

  return (
    <Dialog
      open={open}
      fullScreen={fullScreen}
      maxWidth="sm"
      fullWidth
      // Escape and backdrop clicks do nothing: the only way past is the button.
      onClose={() => {}}
      disableEscapeKeyDown
      aria-labelledby="first-visit-notice-title"
      aria-describedby="first-visit-notice-body"
    >
      <DialogTitle id="first-visit-notice-title">Before you use SafeAscent</DialogTitle>
      <DialogContent>
        <Box id="first-visit-notice-body">
          {NOTICE_PARAGRAPHS.map((text) => (
            <Typography key={text.slice(0, 24)} variant="body1" paragraph>
              {text}
            </Typography>
          ))}
          <Typography variant="body2">
            By continuing you agree to the{' '}
            <Link href="/terms" target="_blank" rel="noopener noreferrer">
              Terms of Use
              <NewTabHint />
            </Link>{' '}
            and{' '}
            <Link href="/privacy" target="_blank" rel="noopener noreferrer">
              Privacy Policy
              <NewTabHint />
            </Link>
            .
          </Typography>
        </Box>
        <Box sx={{ mt: 1.5 }}>
          <HowScoresWork />
        </Box>
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button variant="contained" onClick={accept} autoFocus fullWidth={fullScreen}>
          I understand
        </Button>
      </DialogActions>
    </Dialog>
  );
}
