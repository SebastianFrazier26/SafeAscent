/**
 * SafeAscent - Main Application (Material Design)
 *
 * Homepage with interactive map and route safety predictions.
 */
import { useState } from 'react';
import {
  Box,
  AppBar,
  Toolbar,
  Typography,
  Container,
  Paper,
  List,
  ListItem,
  ListItemText,
  IconButton,
  Drawer,
} from '@mui/material';
import {
  Terrain as TerrainIcon,
  Close as CloseIcon,
} from '@mui/icons-material';
import MapView from './components/MapView';
import PredictionForm from './components/PredictionForm';
import { useApiHealth } from './hooks/useApiHealth';

const HEALTH_DISPLAY = {
  checking: { label: 'Connecting', color: 'grey.400', pulse: false },
  up: { label: 'Live', color: 'success.light', pulse: true },
  down: { label: 'Offline', color: 'error.light', pulse: false },
};

function App() {
  const [selectedRouteForZoom, setSelectedRouteForZoom] = useState(null);
  const health = HEALTH_DISPLAY[useApiHealth()];

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
      {/* Header */}
      <AppBar position="static" elevation={4}>
        <Toolbar>
          <TerrainIcon sx={{ mr: 2, fontSize: 32 }} />
          <Box sx={{ flexGrow: 1 }}>
            <Typography variant="h5" component="h1" fontWeight={600}>
              SafeAscent
            </Typography>
            <Typography variant="caption" sx={{ color: 'primary.50' }}>
              route safety predictions & weather reporting
            </Typography>
            <Typography
              variant="caption"
              sx={{
                display: 'block',
                color: 'warning.light',
                fontWeight: 700,
                letterSpacing: 0.3,
              }}
            >
              CHECK ROUTE PAGE FOR MOST UP-TO-DATE AND PRECISE INFORMATION
            </Typography>
          </Box>
          <Box
            role="status"
            aria-label={`API status: ${health.label}`}
            sx={{ display: { xs: 'none', md: 'flex' }, alignItems: 'center', gap: 2 }}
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
            <Typography variant="body2">{health.label}</Typography>
          </Box>
        </Toolbar>
      </AppBar>

      <Box component="main" sx={{ display: 'flex', flex: 1, overflow: 'hidden' }}>
        {/* Map Section (Left) */}
        <Box sx={{ flex: 1, position: 'relative' }}>
          <MapView selectedRouteForZoom={selectedRouteForZoom} />
        </Box>

        {/* Sidebar (Right) */}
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
            <PredictionForm onRouteSelect={setSelectedRouteForZoom} />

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
                    primaryTypographyProps={{
                      variant: 'body2',
                      color: 'text.primary',
                    }}
                  />
                </ListItem>
                <ListItem sx={{ px: 0 }}>
                  <ListItemText
                    primary="2. Click the route marker to see its risk score and analytics"
                    primaryTypographyProps={{
                      variant: 'body2',
                      color: 'text.primary',
                    }}
                  />
                </ListItem>
              </List>
            </Paper>
          </Box>
        </Drawer>
      </Box>

      {/* Footer */}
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
        <Typography variant="caption">
          SafeAscent © 2026 • SafeAscent is a tool to assist climbers with route-selection & preparation - it is NEVER a replacement for good judgement and experience
        </Typography>
      </Box>
    </Box>
  );
}

export default App;
