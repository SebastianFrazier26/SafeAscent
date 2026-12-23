import { Box } from '@mui/material';
import { VISUALLY_HIDDEN } from '../utils/visuallyHidden';

// Screen-reader-only; the data attribute lets tests strip it when pinning visible wording.
export default function NewTabHint() {
  return (
    <Box component="span" sx={VISUALLY_HIDDEN} data-new-tab-hint="">
      {' (opens in a new tab)'}
    </Box>
  );
}
