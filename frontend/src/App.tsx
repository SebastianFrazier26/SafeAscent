/**
 * SafeAscent - Main Application (Material Design)
 *
 * Homepage with interactive map and relative risk estimates for climbing routes.
 */
import { useCallback, useState } from 'react';
import {
  Box,
  AppBar,
  Toolbar,
  Typography,
  Paper,
  List,
  ListItem,
  ListItemText,
  Drawer,
  useMediaQuery,
} from '@mui/material';
import type { Theme } from '@mui/material/styles';
import { Terrain as TerrainIcon } from '@mui/icons-material';
import MapView from './components/MapView';
import PredictionForm from './components/PredictionForm';
import BottomSheet, { type SheetSnap } from './components/BottomSheet';
import HowScoresWork from './components/HowScoresWork';
import FirstVisitNotice from './components/FirstVisitNotice';
import { useApiHealth, type ApiHealth } from './hooks/useApiHealth';

const HEALTH_DISPLAY: Record<ApiHealth, { label: string; color: string; pulse: boolean }> = {
  checking: { label: 'Connecting', color: 'grey.400', pulse: false },
  up: { label: 'Live', color: 'success.light', pulse: true },
  down: { label: 'Offline', color: 'error.light', pulse: false },
};

const DISCLAIMER =
  'SafeAscent is a tool to assist climbers with route-selection & preparation - it is NEVER a replacement for good judgement and experience';

// Peek shows the handle plus the search field.
const SHEET_PEEK_PX = 120;

function HowItWorks() {
  return (
    <Paper
      elevation={0}
      sx={{
        mt: 3,
        p: 2.5,
        bgcolor: 'primary.50',
        border: 1,
        borderColor: 'primary.200',
      }}
    >
      <Typography variant="subtitle1" component="h2" fontWeight={600} color="primary.main" gutterBottom>
        How It Works
      </Typography>
      <List dense sx={{ pt: 1 }}>
        <ListItem sx={{ px: 0 }}>
          <ListItemText
            primary="1. Search for a route by name or ID, or click a route marker on the map"
            primaryTypographyProps={{ variant: 'body2', color: 'text.primary' }}
          />
        </ListItem>
        <ListItem sx={{ px: 0 }}>
          <ListItemText
            primary="2. Click the route marker to see its risk score and analytics"
            primaryTypographyProps={{ variant: 'body2', color: 'text.primary' }}
          />
        </ListItem>
      </List>
      <HowScoresWork />
    </Paper>
  );
}

function App() {
  const [selectedRouteForZoom, setSelectedRouteForZoom] = useState<unknown>(null);
  const [sheetSnap, setSheetSnap] = useState<SheetSnap>('peek');
  const health = HEALTH_DISPLAY[useApiHealth()];
  const isPhone = useMediaQuery((theme: Theme) => theme.breakpoints.down('md'), { noSsr: true });

  // On a phone the sheet drops back to peek so the map can show where the result is.
  const selectRoute = useCallback(
    (route: unknown) => {
      setSelectedRouteForZoom(route);
      if (isPhone) setSheetSnap('peek');
    },
    [isPhone],
  );

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        height: '100vh',
        // dvh tracks the phone's collapsing browser bars; 100vh alone hides the sheet under them.
        '@supports (height: 100dvh)': { height: '100dvh' },
      }}
    >
      <AppBar position="static" elevation={4}>
        <Toolbar variant={isPhone ? 'dense' : 'regular'} sx={{ py: isPhone ? 0.5 : 0 }}>
          <TerrainIcon sx={{ mr: { xs: 1.5, md: 2 }, fontSize: { xs: 26, md: 32 } }} />
          <Box sx={{ flexGrow: 1, minWidth: 0 }}>
            <Typography variant="h5" component="h1" fontWeight={600} sx={{ fontSize: { xs: '1.15rem', md: undefined } }}>
              SafeAscent
            </Typography>
            <Typography variant="caption" sx={{ color: 'primary.50', display: { xs: 'none', md: 'block' } }}>
              relative risk estimates for climbing routes
            </Typography>
            <Typography
              variant="caption"
              sx={{
                display: 'block',
                color: 'warning.light',
                fontWeight: 700,
                letterSpacing: 0.3,
                fontSize: { xs: '0.65rem', md: undefined },
                lineHeight: 1.3,
              }}
            >
              CHECK ROUTE PAGE FOR MOST UP-TO-DATE AND PRECISE INFORMATION
            </Typography>
          </Box>
          <Box
            role="status"
            aria-label={`API status: ${health.label}`}
            sx={{ display: 'flex', alignItems: 'center', gap: { xs: 1, md: 2 }, ml: 1 }}
          >
            <Box
              aria-hidden
              sx={{
                width: 8,
                height: 8,
                borderRadius: '50%',
                bgcolor: health.color,
                animation: health.pulse ? 'pulse 2s cubic-bezier(0.4, 0, 0.6, 1) infinite' : 'none',
                '@keyframes pulse': {
                  '0%, 100%': { opacity: 1 },
                  '50%': { opacity: 0.5 },
                },
              }}
            />
            <Typography variant="body2" sx={{ display: { xs: 'none', sm: 'block' } }}>
              {health.label}
            </Typography>
          </Box>
        </Toolbar>
      </AppBar>

      <Box component="main" sx={{ display: 'flex', flex: 1, overflow: 'hidden', position: 'relative' }}>
        {/* The map stops where the collapsed sheet starts, so Mapbox's logo, attribution and
            scale stay visible; the sheet only covers the map when pulled up. */}
        <Box sx={{ flex: 1, position: 'relative', mb: isPhone ? `${SHEET_PEEK_PX}px` : 0 }}>
          <MapView selectedRouteForZoom={selectedRouteForZoom} />
        </Box>

        {isPhone ? (
          <BottomSheet snap={sheetSnap} onSnapChange={setSheetSnap} title="Search routes" peekHeight={SHEET_PEEK_PX}>
            <PredictionForm onRouteSelect={selectRoute} compact />
            <HowItWorks />
            <Typography variant="caption" component="p" color="text.secondary" sx={{ mt: 2, textAlign: 'center' }}>
              SafeAscent © 2026 • {DISCLAIMER}
            </Typography>
          </BottomSheet>
        ) : (
          <Drawer
            variant="permanent"
            anchor="right"
            sx={{
              width: 400,
              flexShrink: 0,
              '& .MuiDrawer-paper': {
                width: 400,
                position: 'relative',
                boxSizing: 'border-box',
                borderLeft: 1,
                borderColor: 'divider',
              },
            }}
          >
            <Box sx={{ overflow: 'auto', p: 3 }}>
              <PredictionForm onRouteSelect={selectRoute} />
              <HowItWorks />
            </Box>
          </Drawer>
        )}
      </Box>

      {!isPhone && (
        <Box
          component="footer"
          sx={{
            py: 1.5,
            px: 2,
            textAlign: 'center',
            bgcolor: 'grey.900',
            color: 'grey.300',
            borderTop: 1,
            borderColor: 'divider',
          }}
        >
          <Typography variant="caption">SafeAscent © 2026 • {DISCLAIMER}</Typography>
        </Box>
      )}
      <FirstVisitNotice />
    </Box>
  );
}

export default App;
