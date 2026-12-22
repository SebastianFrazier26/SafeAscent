/**
 * MapView Component
 *
 * Interactive Mapbox GL map displaying climbing routes and regional risk information.
 * Features: clickable route markers, safety scores, date-based filtering
 */
import { lazy, Suspense, useId, useState, useRef, useCallback, useEffect, useMemo } from 'react';
import { Map as MapGL, NavigationControl, ScaleControl, Source, Layer, Popup } from 'react-map-gl';
import {
  Backdrop, Box, Paper, Typography, CircularProgress, Dialog, DialogTitle,
  DialogContent, DialogActions, Button, ButtonBase, Chip, Collapse, Divider, ToggleButtonGroup, ToggleButton, useMediaQuery
} from '@mui/material';
import { DatePicker } from '@mui/x-date-pickers/DatePicker';
import { LocalizationProvider } from '@mui/x-date-pickers/LocalizationProvider';
import { AdapterDateFns } from '@mui/x-date-pickers/AdapterDateFns';
import { addDays, startOfToday, format } from 'date-fns';
import { ExpandLess, ExpandMore } from '@mui/icons-material';
import 'mapbox-gl/dist/mapbox-gl.css';
import RiskLegend from './RiskLegend';
import ChunkErrorBoundary from './ChunkErrorBoundary';
import { useRouteSafety } from '../hooks/useRouteSafety';
import { routeSafetyProps } from '../utils/riskUtils';
import {
  CLUSTER_INTERACTIVE_LAYER_IDS,
  CLUSTER_SOURCE_OPTIONS,
  CLUSTER_VIEW_LAYERS,
  HATCH_IMAGE,
  HATCH_IMAGE_ID,
  HATCH_PIXEL_RATIO,
  RISK_INTERACTIVE_LAYER_IDS,
  RISK_VIEW_LAYERS,
} from './mapLayers';

const MAPBOX_TOKEN = import.meta.env.VITE_MAPBOX_TOKEN;

// recharts and the modal are ~300 KB and only needed after a route click, so they leave the
// entry chunk; the idle prefetch below usually has the chunk cached before that click.
const loadRouteAnalyticsModal = () => import('./RouteAnalyticsModal');
// React.lazy caches a rejected import, so a retry needs a fresh lazy component.
const lazyRouteAnalyticsModal = () => lazy(loadRouteAnalyticsModal);

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';

// Default view: Centered on Rocky Mountains (major climbing destination)
const INITIAL_VIEW_STATE = {
  latitude: 40.0150,  // Rocky Mountain National Park
  longitude: -105.2705,
  zoom: 8,
  pitch: 45, // 3D tilt
  bearing: 0,
};

// Map styles for different seasons
const MAP_STYLES = {
  default: 'mapbox://styles/mapbox/outdoors-v12',      // Topographic - good for summer/all
  summer: 'mapbox://styles/mapbox/outdoors-v12',       // Topographic with trails
  winter: 'mapbox://styles/sebfrazi/cml76s6gt009s01s3aue5ghjk', // Custom Outdoors Winter theme
};

/**
 * MapView - Main interactive map component
 */
export default function MapView({ selectedRouteForZoom }) {
  const mapRef = useRef();
  // Uncontrolled: a controlled view re-rendered this whole component on every animation
  // frame of a pan. This is set once per gesture and read only by the style-keyed remount
  // on a season switch, so the view survives it.
  const [restoreView, setRestoreView] = useState(INITIAL_VIEW_STATE);

  // Selected date for safety calculations (default: today)
  const today = startOfToday();
  const [selectedDate, setSelectedDate] = useState(today);
  const maxDate = addDays(today, 2); // 3-day window

  // Routes data
  const [routes, setRoutes] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  // Selected route for detail popup
  const [selectedRoute, setSelectedRoute] = useState(null);
  // Stays mounted after the first open so the Dialog keeps its close transition.
  const [analyticsMounted, setAnalyticsMounted] = useState(false);
  const [RouteAnalyticsModal, setRouteAnalyticsModal] = useState(lazyRouteAnalyticsModal);
  const retryAnalyticsChunk = useCallback(() => setRouteAnalyticsModal(lazyRouteAnalyticsModal), []);
  if (selectedRoute && !analyticsMounted) setAnalyticsMounted(true);
  const { state: safetyState, retry: retrySafety } = useRouteSafety(
    selectedRoute?.properties?.id ?? null,
    format(selectedDate, 'yyyy-MM-dd'),
  );

  const okSafety = safetyState?.status === 'ok' ? safetyState.data : null;
  const insufficientSafety = safetyState?.status === 'insufficient';
  // Memoized so the modal's props don't change on every map pan/hover render. Keyed on
  // okSafety, not safetyState, since the hook derives a fresh loading object each render.
  const modalRouteData = useMemo(() => (selectedRoute ? {
      route_id: selectedRoute.properties.id,
      name: selectedRoute.properties.name,
      mountain_name: selectedRoute.properties.mountain_name || 'Unknown Mountain',
      type: selectedRoute.properties.type,
      grade: selectedRoute.properties.grade,
      latitude: selectedRoute.geometry.coordinates[1],
      longitude: selectedRoute.geometry.coordinates[0],
      elevation_meters: null,
      risk_score: okSafety ? okSafety.risk_score : null,
      color_code: okSafety ? okSafety.color_code : insufficientSafety ? 'gray' : null,
      data_status: okSafety ? 'ok' : insufficientSafety ? 'insufficient_data' : null,
      mp_route_id: selectedRoute.properties.mp_route_id,
    } : null), [selectedRoute, okSafety, insufficientSafety]);

  const [routesReloadKey, setRoutesReloadKey] = useState(0);
  const retryRoutes = useCallback(() => setRoutesReloadKey((k) => k + 1), []);
  // On a phone the map comes first: map options and the legend start collapsed. Read once
  // for the legend, whose open state is the user's after mount.
  const isPhone = useMediaQuery((theme) => theme.breakpoints.down('md'), { noSsr: true });
  const [controlsOpen, setControlsOpen] = useState(false);
  const controlsId = useId();

  // Map view mode: 'clusters' (navigation) or 'risk' (risk coverage overlay)
  const [mapViewMode, setMapViewMode] = useState('clusters');

  // Hover state for showing route names on hover
  const [hoveredRoute, setHoveredRoute] = useState(null);

  // Season filter: 'rock' (default) or 'winter' (ice/mixed routes)
  const [seasonFilter, setSeasonFilter] = useState('rock');

  // Map style changes are handled by the key prop on MapGL component
  // This forces a full remount when style changes, avoiding race conditions

  /**
   * Routes are now filtered server-side via the `season` query parameter.
   * This useMemo just passes through the data, but is kept for potential
   * future client-side filtering needs.
   */
  const filteredRoutes = useMemo(() => {
    // Server-side filtering handles rock vs ice/mixed
    // Boulder routes have been deleted from the database
    return routes;
  }, [routes]);

  /**
   * Compute map style based on season filter
   * Winter uses satellite imagery to show actual snow coverage
   */
  const currentMapStyle = useMemo(() => {
    if (seasonFilter === 'winter') {
      return MAP_STYLES.winter;
    }
    return MAP_STYLES.default;
  }, [seasonFilter]);


  useEffect(() => {
    const idle = window.requestIdleCallback ?? ((cb) => window.setTimeout(cb, 2000));
    const cancel = window.cancelIdleCallback ?? window.clearTimeout;
    // A failed prefetch is harmless: the real load on click retries and has its own boundary.
    const handle = idle(() => { loadRouteAnalyticsModal().catch(() => {}); });
    return () => cancel(handle);
  }, []);

  /**
   * Fetch routes WITH pre-computed safety scores in a single request.
   * Uses the bulk endpoint /mp-routes/map-with-safety which returns routes
   * with safety scores already embedded - no need for individual API calls!
   */
  useEffect(() => {
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

    const fetchJsonWithRetry = async (url, attempts = 3) => {
      let lastError = null;
      for (let i = 0; i < attempts; i++) {
        try {
          const response = await fetch(url);
          if (!response.ok) {
            throw new Error(`Failed to fetch routes: ${response.status} ${response.statusText}`);
          }
          return await response.json();
        } catch (error) {
          lastError = error;
          if (i < attempts - 1) {
            await sleep((i + 1) * 800);
          }
        }
      }
      throw lastError;
    };

    const fetchRoutesWithSafety = async () => {
      try {
        // Clear old routes immediately to force clean re-render on season change
        setRoutes(null);
        setLoading(true);

        // Format date for API
        const dateStr = format(selectedDate, 'yyyy-MM-dd');

        let data = null;
        try {
          // BULK ENDPOINT: Returns routes WITH safety scores in single request
          // This replaces 168K individual safety API calls with 1 request.
          data = await fetchJsonWithRetry(
            `${API_BASE_URL}/mp-routes/map-with-safety?target_date=${dateStr}&season=${seasonFilter}`,
            3
          );
        } catch (bulkError) {
          console.warn('Bulk safety fetch failed; falling back to routes-only endpoint.', bulkError);
          // Fallback keeps routes visible even if safety payload has transient network issues.
          data = await fetchJsonWithRetry(
            `${API_BASE_URL}/mp-routes/map?season=${seasonFilter}`,
            2
          );
        }

        // Group routes by coordinates to handle overlapping points
        const coordMap = new Map();

        (data.routes || []).forEach((route) => {
          const coordKey = `${route.latitude.toFixed(6)},${route.longitude.toFixed(6)}`;

          if (!coordMap.has(coordKey)) {
            coordMap.set(coordKey, []);
          }
          coordMap.get(coordKey).push(route);
        });

        // Convert to GeoJSON format with auto-spacing for overlapping routes
        const features = [];

        coordMap.forEach((routesAtLocation, _coordKey) => {
          if (routesAtLocation.length === 1) {
            // Single route - use original coordinates
            const route = routesAtLocation[0];
            const safetyProps = routeSafetyProps(route.safety);

            features.push({
              type: 'Feature',
              geometry: {
                type: 'Point',
                coordinates: [route.longitude, route.latitude],
              },
              properties: {
                id: route.mp_route_id,
                name: route.name,
                grade: route.grade || 'N/A',
                type: normalizeRouteTypeForDisplay(route.type),
                mp_route_id: route.mp_route_id,
                location_id: route.location_id,
                // Neither an insufficient nor an unavailable route carries a score, so the cluster
                // average leaves both out. Only insufficient is gray; unavailable is the empty ring,
                // and a mostly-unscored cluster is gray only when insufficient routes outnumber or tie
                // unavailable ones (clusterColorExpression).
                ...safetyProps,
              },
            });
          } else {
            // Multiple routes at same location - arrange in tight grid cluster
            const numRoutes = routesAtLocation.length;

            const baseOffset = 0.00004; // ~4.4 meters at equator
            const cols = Math.ceil(Math.sqrt(numRoutes));
            const rows = Math.ceil(numRoutes / cols);

            const gridWidth = (cols - 1) * baseOffset;
            const gridHeight = (rows - 1) * baseOffset;
            const startLon = routesAtLocation[0].longitude - gridWidth / 2;
            const startLat = routesAtLocation[0].latitude - gridHeight / 2;

            routesAtLocation.forEach((route, index) => {
              const col = index % cols;
              const row = Math.floor(index / cols);
              const offsetLon = startLon + col * baseOffset;
              const offsetLat = startLat + row * baseOffset;

              const safetyProps = routeSafetyProps(route.safety);

              features.push({
                type: 'Feature',
                geometry: {
                  type: 'Point',
                  coordinates: [offsetLon, offsetLat],
                },
                properties: {
                  id: route.mp_route_id,
                  name: route.name,
                  grade: route.grade || 'N/A',
                  type: normalizeRouteTypeForDisplay(route.type),
                  mp_route_id: route.mp_route_id,
                  location_id: route.location_id,
                  ...safetyProps,
                },
              });
            });
          }
        });

        const geojson = {
          type: 'FeatureCollection',
          features: features,
        };

        setRoutes(geojson);
        setError(null);
      } catch (err) {
        console.error('Error fetching routes:', err);
        setError(err.message);
      } finally {
        setLoading(false);
      }
    };

    fetchRoutesWithSafety();
  }, [seasonFilter, selectedDate, routesReloadKey]);

  /**
   * Helper: Check if a route type is ice/mixed (winter season)
   */
  const isWinterRouteType = (routeType) => {
    if (!routeType) return false;
    const normalized = routeType.toLowerCase();
    return normalized.includes('ice') || normalized.includes('mixed');
  };

  /**
   * Handle zoom to route or mountain from search
   * Auto-switches season if route type doesn't match current filter
   */
  useEffect(() => {
    if (!selectedRouteForZoom) return;

    const map = mapRef.current?.getMap();

    // Handle location/area selection
    if (selectedRouteForZoom.resultType === 'location' || selectedRouteForZoom.type === 'location') {
      // Zoom to location
      if (map && selectedRouteForZoom.latitude && selectedRouteForZoom.longitude) {
        map.easeTo({
          center: [selectedRouteForZoom.longitude, selectedRouteForZoom.latitude],
          zoom: 12, // Zoom to see mountain area with routes
          duration: 1000,
        });
      }
      return;
    }

    // Handle route selection - check if we need to switch seasons
    const routeType = selectedRouteForZoom.routeType || selectedRouteForZoom.type;
    const isWinterRoute = isWinterRouteType(routeType);
    const needsSeasonSwitch = (isWinterRoute && seasonFilter === 'rock') ||
                              (!isWinterRoute && seasonFilter === 'winter');

    if (needsSeasonSwitch) {
      // Switch to the correct season - route data will reload via useEffect
      setSeasonFilter(isWinterRoute ? 'winter' : 'rock');
      // Don't zoom yet - wait for routes to reload (handled in next render)
      return;
    }

    // Routes are already loaded for correct season - find and zoom to route
    if (!routes) return;

    const routeFeature = routes.features.find(
      (f) => f.properties.id === selectedRouteForZoom.route_id
    );

    if (routeFeature && map) {
      // Zoom to route
      map.easeTo({
        center: routeFeature.geometry.coordinates,
        zoom: 14, // Close zoom to see individual route
        duration: 1000,
      });

      // Open route details after zoom
      setTimeout(() => {
        setSelectedRoute(routeFeature);
      }, 500);
    }
  }, [selectedRouteForZoom, routes, seasonFilter]);

  /**
   * Handle click on route marker or cluster
   */
  const handleMarkerClick = useCallback((event) => {
    const feature = event.features?.[0];
    if (!feature) return;

    // Handle cluster click - zoom in to expand
    if (feature.layer.id === 'clusters') {
      const clusterId = feature.properties.cluster_id;
      const mapboxMap = mapRef.current?.getMap();
      const source = mapboxMap?.getSource('routes');

      if (source && 'getClusterExpansionZoom' in source) {
        source.getClusterExpansionZoom(clusterId, (err, zoom) => {
          if (err) return;

          mapboxMap.easeTo({
            center: feature.geometry.coordinates,
            zoom: zoom + 0.5, // Zoom in slightly more for better visualization
            duration: 500,
          });
        });
      }
      return;
    }

    // Handle individual route click - show details
    if (feature.layer.id === 'unclustered-point' || feature.layer.id === 'individual-routes') {
      setSelectedRoute(feature);
    }
  }, []);

  /**
   * Handle mouse move for hover tooltips
   */
  const handleMouseMove = useCallback((event) => {
    const feature = event.features?.[0];
    if (!feature) {
      setHoveredRoute(null);
      return;
    }

    // Show hover tooltip for route markers (not clusters)
    if (feature.layer.id === 'unclustered-point' || feature.layer.id === 'individual-routes') {
      // mousemove fires per pixel; returning the same object skips the re-render.
      setHoveredRoute((prev) => (prev?.id === feature.properties.id ? prev : {
        id: feature.properties.id,
        name: feature.properties.name,
        coordinates: feature.geometry.coordinates,
      }));
    } else {
      setHoveredRoute(null);
    }
  }, []);

  /**
   * Handle mouse leave - clear hover state
   */
  const handleMouseLeave = useCallback(() => {
    setHoveredRoute(null);
  }, []);

  /**
   * Handle map load - register the hatch image
   */
  const handleMapLoad = useCallback(() => {
    const map = mapRef.current?.getMap();
    if (!map) return;
    // MapGL is keyed on the style, so every style switch remounts and re-runs this.
    if (!map.hasImage(HATCH_IMAGE_ID)) map.addImage(HATCH_IMAGE_ID, HATCH_IMAGE, { pixelRatio: HATCH_PIXEL_RATIO });
  }, []);


  return (
    <LocalizationProvider dateAdapter={AdapterDateFns}>
      <Box sx={{ position: 'relative', width: '100%', height: '100%' }}>
        <MapGL
          key={currentMapStyle}
          ref={mapRef}
          initialViewState={restoreView}
          onMoveEnd={(evt) => setRestoreView(evt.viewState)}
          onLoad={handleMapLoad}
          onClick={handleMarkerClick}
          onMouseMove={handleMouseMove}
          onMouseLeave={handleMouseLeave}
          interactiveLayerIds={mapViewMode === 'clusters' ? CLUSTER_INTERACTIVE_LAYER_IDS : RISK_INTERACTIVE_LAYER_IDS}
          mapboxAccessToken={MAPBOX_TOKEN}
          mapStyle={currentMapStyle}
          style={{ width: '100%', height: '100%' }}
          cursor="pointer"
        >
          {/* Navigation controls */}
          <NavigationControl position="top-right" />
          <ScaleControl position="bottom-right" />

          {routes && mapViewMode === 'clusters' && (
            <Source
              key={`routes-clusters-${seasonFilter}`}
              id="routes"
              type="geojson"
              data={filteredRoutes}
              {...CLUSTER_SOURCE_OPTIONS}
            >
              {CLUSTER_VIEW_LAYERS.map((layer) => <Layer key={layer.id} {...layer} />)}
            </Source>
          )}

          {routes && mapViewMode === 'risk' && (
            <Source
              key={`routes-risk-${seasonFilter}`}
              id="routes"
              type="geojson"
              data={filteredRoutes}
              cluster={false}
            >
              {RISK_VIEW_LAYERS.map((layer) => <Layer key={layer.id} {...layer} />)}
            </Source>
          )}

          {/* Hover Tooltip - Shows route name on hover */}
          {hoveredRoute && (
            <Popup
              longitude={hoveredRoute.coordinates[0]}
              latitude={hoveredRoute.coordinates[1]}
              closeButton={false}
              closeOnClick={false}
              anchor="bottom"
              offset={10}
              style={{
                pointerEvents: 'none',  // Don't interfere with mouse events
              }}
            >
              <Typography variant="body2" sx={{ fontWeight: 600, fontSize: '0.875rem' }}>
                {hoveredRoute.name}
              </Typography>
            </Popup>
          )}
        </MapGL>

        {/* Date Picker - Controls safety score date */}
        <Paper
          elevation={3}
          sx={{
            position: 'absolute',
            top: 16,
            left: 16,
            p: 1.25,  // More compact
            zIndex: 2,
            bgcolor: 'background.paper',
            borderRadius: 2,
            maxWidth: 240,
          }}
        >
          {isPhone && (
            <ButtonBase
              onClick={() => setControlsOpen((v) => !v)}
              aria-expanded={controlsOpen}
              aria-controls={controlsId}
              sx={{ width: '100%', justifyContent: 'space-between', gap: 1, borderRadius: 1, px: 0.5, py: 0.25 }}
            >
              <Box sx={{ textAlign: 'left' }}>
                <Typography variant="body2" component="span" fontWeight={600} sx={{ display: 'block', fontSize: '0.85rem' }}>
                  Map options
                </Typography>
                <Typography variant="caption" component="span" color="text.secondary" sx={{ display: 'block' }}>
                  {format(selectedDate, 'MMM d')} · {mapViewMode === 'clusters' ? 'Clusters' : 'Risk coverage'} · {seasonFilter === 'rock' ? 'Rock' : 'Ice'}
                </Typography>
              </Box>
              {controlsOpen ? <ExpandLess fontSize="small" /> : <ExpandMore fontSize="small" />}
            </ButtonBase>
          )}
          <Collapse in={!isPhone || controlsOpen} id={controlsId}>
          <Box sx={{ pt: isPhone ? 1 : 0 }}>
            <Typography variant="body2" fontWeight={600} gutterBottom sx={{ mb: 0.75, fontSize: '0.85rem' }}>
              📅 Forecast Date
            </Typography>
            <DatePicker
              value={selectedDate}
              onChange={(newDate) => setSelectedDate(newDate)}
              minDate={today}
              maxDate={maxDate}
              slotProps={{
                textField: {
                  size: 'small',
                  helperText: '3-day forecast',
                  sx: {
                    width: 210,
                    '& .MuiInputBase-root': {
                      fontSize: '0.875rem',
                    },
                    '& .MuiFormHelperText-root': {
                      fontSize: '0.65rem',
                      marginTop: '2px',
                    }
                  }
                }
              }}
            />

            <Divider sx={{ my: 1.25 }} />

            <Typography variant="body2" fontWeight={600} gutterBottom sx={{ mb: 0.75, fontSize: '0.85rem' }}>
              🗺️ Map View
            </Typography>
            <ToggleButtonGroup
              value={mapViewMode}
              exclusive
              onChange={(event, newMode) => {
                if (newMode !== null) {
                  setMapViewMode(newMode);
                }
              }}
              size="small"
              fullWidth
              sx={{
                mb: 0.5,
                '& .MuiToggleButton-root': {
                  fontSize: '0.75rem',
                  py: 0.5,
                }
              }}
            >
              <ToggleButton value="clusters">
                Clusters
              </ToggleButton>
              <ToggleButton value="risk">
                Risk Coverage
              </ToggleButton>
            </ToggleButtonGroup>
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', fontSize: '0.65rem', lineHeight: 1.25 }}>
              {mapViewMode === 'clusters'
                ? 'Cluster navigation mode'
                : 'Regional risk overlay mode'}
            </Typography>

            <Divider sx={{ my: 1.25 }} />

            <Typography variant="body2" fontWeight={600} gutterBottom sx={{ mb: 0.75, fontSize: '0.85rem' }}>
              🧗 Route Season
            </Typography>
            <ToggleButtonGroup
              value={seasonFilter}
              exclusive
              onChange={(event, newFilter) => {
                if (newFilter !== null) {
                  setSeasonFilter(newFilter);
                }
              }}
              size="small"
              fullWidth
              sx={{
                mb: 0.5,
                '& .MuiToggleButton-root': {
                  fontSize: '0.8rem',
                  py: 0.5,
                  px: 2,
                }
              }}
            >
              <ToggleButton value="rock">
                🪨 Rock
              </ToggleButton>
              <ToggleButton value="winter">
                ❄️ Ice
              </ToggleButton>
            </ToggleButtonGroup>
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', fontSize: '0.65rem', lineHeight: 1.25 }}>
              {seasonFilter === 'rock'
                ? 'Rock routes (alpine, trad, sport, aid)'
                : 'Ice & mixed routes'}
            </Typography>
          </Box>
          </Collapse>
        </Paper>

        {error && (
          <Paper
            role="alert"
            elevation={3}
            sx={{
              position: 'absolute',
              top: 16,
              left: { xs: 16, md: '50%' },
              right: { xs: 16, md: 'auto' },
              transform: { xs: 'none', md: 'translateX(-50%)' },
              zIndex: 2,
              px: 2,
              py: 1,
              display: 'flex',
              alignItems: 'center',
              gap: 1.5,
              maxWidth: 'calc(100% - 32px)',
              bgcolor: 'error.light',
              color: 'error.contrastText',
            }}
          >
            <Typography variant="body2">Couldn&apos;t load routes: {error}</Typography>
            <Button size="small" variant="outlined" color="inherit" onClick={retryRoutes} disabled={loading} sx={{ flexShrink: 0 }}>
              Retry
            </Button>
          </Paper>
        )}

        {/* Route count indicator */}
        {routes && !loading && (
          <Paper
            elevation={2}
            sx={{
              display: { xs: 'none', md: 'block' },
              position: 'absolute',
              top: 16,
              left: '50%',
              transform: 'translateX(-50%)',
              px: 2,
              py: 0.5,
              bgcolor: 'rgba(255, 255, 255, 0.95)',
            }}
          >
            <Typography variant="caption" color="text.secondary">
              📍 <Box component="span" fontWeight={600}>
                {filteredRoutes?.features?.length?.toLocaleString() || 0}
              </Box> {seasonFilter === 'rock' ? 'rock' : 'ice'} routes loaded
            </Typography>
          </Paper>
        )}

        <Box
          sx={{
            position: 'absolute',
            // Starts below the date/view panel so an open legend scrolls instead of covering it.
            top: { xs: 80, md: 340 },
            bottom: 40,
            left: 16,
            right: { xs: 16, sm: 'auto' },
            zIndex: 1,
            display: 'flex',
            alignItems: 'flex-end',
            gap: 1,
            pointerEvents: 'none',
            '& > *': { pointerEvents: 'auto' },
          }}
        >
          <RiskLegend defaultExpanded={!isPhone} />
          {loading && (
            <Paper role="status" elevation={3} sx={{ display: 'flex', alignItems: 'center', gap: 1, px: 1.5, py: 1, borderRadius: 2 }}>
              <CircularProgress size={16} thickness={5} aria-hidden />
              <Typography variant="body2" fontWeight={600} sx={{ fontSize: '0.85rem' }}>
                Loading routes…
              </Typography>
            </Paper>
          )}
        </Box>

        {/* Mapbox attribution (required) */}
        <Paper
          sx={{
            position: 'absolute',
            bottom: 8,
            left: 8,
            px: 1,
            py: 0.5,
            pointerEvents: 'none',
            bgcolor: 'rgba(255, 255, 255, 0.8)',
          }}
        >
          <Typography variant="caption" color="text.secondary">
            © Mapbox | © OpenStreetMap
          </Typography>
        </Paper>
      </Box>

      {analyticsMounted && (
        <ChunkErrorBoundary open={!!selectedRoute} onRetry={retryAnalyticsChunk} onClose={() => setSelectedRoute(null)}>
          <Suspense
            fallback={
              <Backdrop open={!!selectedRoute} sx={{ zIndex: (theme) => theme.zIndex.modal }}>
                <CircularProgress color="inherit" aria-label="Loading route analytics" />
              </Backdrop>
            }
          >
            <RouteAnalyticsModal
              open={!!selectedRoute}
              onClose={() => setSelectedRoute(null)}
              routeData={modalRouteData}
              selectedDate={format(selectedDate, 'yyyy-MM-dd')}
              safety={safetyState}
              onRetrySafety={retrySafety}
            />
          </Suspense>
        </ChunkErrorBoundary>
      )}
    </LocalizationProvider>
  );
}

/**
 * Normalize route type for display
 * Converts "YDS" (grading system) to actual route types
 */
function normalizeRouteTypeForDisplay(routeType) {
  if (!routeType || routeType === 'unknown') {
    return 'Trad/Sport';
  }

  const normalized = routeType.toLowerCase().trim();

  // YDS is a grading system, not a route type
  if (normalized === 'yds') {
    return 'Trad/Sport';
  }

  // Map common variations
  const typeMap = {
    'traditional': 'Trad',
    'sport climb': 'Sport',
    'ice climb': 'Ice',
    'ice climbing': 'Ice',
    'alpine climb': 'Alpine',
    'mountaineering': 'Alpine',
    'bouldering': 'Boulder',
    'big_wall': 'Big Wall',
    'aid climb': 'Aid',
  };

  if (typeMap[normalized]) {
    return typeMap[normalized];
  }

  // Capitalize first letter for known types
  const knownTypes = ['trad', 'sport', 'alpine', 'ice', 'mixed', 'aid', 'boulder'];
  if (knownTypes.includes(normalized)) {
    return normalized.charAt(0).toUpperCase() + normalized.slice(1);
  }

  return 'Trad/Sport'; // Default fallback
}
