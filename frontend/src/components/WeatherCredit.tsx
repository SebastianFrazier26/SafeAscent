import { Link, Typography } from '@mui/material';
import {
  C3S_CREDIT,
  C3S_DISCLAIMER,
  OPEN_METEO_CHANGES,
  OPEN_METEO_CREDIT,
  OPEN_METEO_LICENCE_URL,
  OPEN_METEO_URL,
} from '../utils/credits';
import NewTabHint from './NewTabHint';

// Open-Meteo's licence asks for the link next to every place its data is shown, so each
// weather-bearing tab renders this rather than one credit for the whole dialog.
export default function WeatherCredit() {
  return (
    <Typography variant="caption" component="p" color="text.secondary" sx={{ mt: 2 }} data-testid="weather-credit">
      <Link href={OPEN_METEO_URL} target="_blank" rel="noopener noreferrer" color="inherit">
        {OPEN_METEO_CREDIT}
        <NewTabHint />
      </Link>{' '}
      (
      <Link href={OPEN_METEO_LICENCE_URL} target="_blank" rel="noopener noreferrer" color="inherit">
        CC BY 4.0
        <NewTabHint />
      </Link>
      , {OPEN_METEO_CHANGES}). {C3S_CREDIT}. {C3S_DISCLAIMER}
    </Typography>
  );
}
