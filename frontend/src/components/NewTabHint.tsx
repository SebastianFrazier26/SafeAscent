import { Box } from '@mui/material';
import { VISUALLY_HIDDEN } from '../utils/visuallyHidden';

// Screen-reader-only; the data attribute lets tests strip it when pinning visible wording.
// display: block is what browsers compute for an absolute span anyway; jsdom 27 reports inline,
// which makes the accessible name drop the leading space ("Terms of Use(opens in a new tab)").
export default function NewTabHint() {
  return (
    <Box component="span" sx={{ ...VISUALLY_HIDDEN, display: 'block' }} data-new-tab-hint="">
      {' (opens in a new tab)'}
    </Box>
  );
}
