/**
 * PredictionForm Component - Material Design
 *
 * Form for searching routes and selecting prediction dates.
 */
import { useState, useEffect } from 'react';
import {
  Card,
  CardContent,
  Typography,
  TextField,
  Button,
  Box,
  CircularProgress,
  InputAdornment,
  Autocomplete,
} from '@mui/material';
import { Search as SearchIcon } from '@mui/icons-material';

// Kept for screen readers when the phone sheet hides the visible heading and label.
const visuallyHidden = {
  border: 0, clip: 'rect(0 0 0 0)', height: '1px', margin: '-1px', overflow: 'hidden',
  padding: 0, position: 'absolute', whiteSpace: 'nowrap', width: '1px',
};

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';

/**
 * PredictionForm - Route search. Selecting a result zooms the map to it; the risk score
 * comes from the route's marker (the arbitrary-point /predict flow was retired with the kernel).
 *
 * @param {{ onRouteSelect?: (value: unknown) => void, compact?: boolean }} props - onRouteSelect gets the
 *   chosen route or area; compact (phone sheet) drops the intro and tip so the field fits the sheet's peek.
 */
export default function PredictionForm({ onRouteSelect, compact = false }) {
  const [routeSearch, setRouteSearch] = useState('');
  const [routeOptions, setRouteOptions] = useState([]);
  const [loadingRoutes, setLoadingRoutes] = useState(false);
  const [selectedRoute, setSelectedRoute] = useState(null);
  const [searchError, setSearchError] = useState(null);

  // Fetch route and mountain suggestions when user types
  useEffect(() => {
    if (!routeSearch || routeSearch.length < 2) {
      setRouteOptions([]);
      setLoadingRoutes(false);
      return;
    }

    // Each keystroke aborts the previous search, so a slow earlier response can never
    // overwrite the options for what is typed now.
    const controller = new AbortController();
    const fetchJson = async (url) => {
      const response = await fetch(url, { signal: controller.signal });
      if (!response.ok) throw new Error(`Search failed: HTTP ${response.status}`);
      return response.json();
    };

    const fetchOptions = async () => {
      setLoadingRoutes(true);
      try {
        const query = encodeURIComponent(routeSearch);
        const [routesData, locationsData] = await Promise.all([
          fetchJson(`${API_BASE_URL}/mp-routes?search=${query}&limit=8`),
          fetchJson(`${API_BASE_URL}/locations?search=${query}&limit=5`),
        ]);

        // Locations first; resultType keeps a search hit's kind apart from a route's climbing type.
        const locations = (locationsData.data || []).map(loc => ({
          ...loc,
          resultType: 'location',
          route_count: loc.route_count || 0,
          mountain_id: loc.mp_id
        }));

        const routes = (routesData.data || []).map(r => ({
          ...r,
          resultType: 'route',
          routeType: r.type,
          route_id: r.mp_route_id
        }));

        setRouteOptions([...locations, ...routes]);
        setSearchError(null);
      } catch (err) {
        if (controller.signal.aborted) return;
        console.error('Error fetching options:', err);
        setRouteOptions([]);
        setSearchError('Search is unavailable right now. Try again in a moment.');
      } finally {
        if (!controller.signal.aborted) setLoadingRoutes(false);
      }
    };

    const timeout = setTimeout(fetchOptions, 300);
    return () => {
      clearTimeout(timeout);
      controller.abort();
    };
  }, [routeSearch]);

  const handleRouteSelect = (event, value) => {
    setSelectedRoute(value);
    if (value && onRouteSelect) {
      // Pass the selected item (route or mountain) to parent
      onRouteSelect(value);
    }
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    if (selectedRoute && onRouteSelect) onRouteSelect(selectedRoute);
  };

  return (
    <Card elevation={compact ? 0 : 3} sx={compact ? { bgcolor: 'transparent', backgroundImage: 'none' } : undefined}>
      <CardContent sx={compact ? { p: 0, '&:last-child': { pb: 0 } } : undefined}>
        <Typography
          variant="h5"
          component="h2"
          gutterBottom={!compact}
          fontWeight={500}
          sx={compact ? visuallyHidden : undefined}
        >
          Route Search
        </Typography>

        {!compact && (
          <Typography variant="body2" color="text.secondary" sx={{ mb: 3 }}>
            Search for a route or area to find it on the map, then click its marker for the risk score.
          </Typography>
        )}

        <Box component="form" onSubmit={handleSubmit}>
          {/* Route Search */}
          <Box sx={{ mb: compact ? 2 : 3 }}>
            <Typography
              variant="subtitle1"
              component="label"
              htmlFor="route-search"
              fontWeight={500}
              gutterBottom
              sx={compact ? visuallyHidden : { display: 'block' }}
            >
              Route Name
            </Typography>
            <Autocomplete
              id="route-search"
              value={selectedRoute}
              onChange={handleRouteSelect}
              inputValue={routeSearch}
              onInputChange={(event, newValue) => setRouteSearch(newValue)}
              options={routeOptions}
              getOptionLabel={(option) => option.name || ''}
              loading={loadingRoutes}
              groupBy={(option) => option.resultType === 'location' ? 'Locations' : 'Routes'}
              renderInput={(params) => (
                <TextField
                  {...params}
                  placeholder="e.g., Moby Grape, El Capitan"
                  required
                  InputProps={{
                    ...params.InputProps,
                    startAdornment: (
                      <>
                        <InputAdornment position="start">
                          <SearchIcon color="action" />
                        </InputAdornment>
                        {params.InputProps.startAdornment}
                      </>
                    ),
                    endAdornment: (
                      <>
                        {loadingRoutes ? <CircularProgress color="inherit" size={20} /> : null}
                        {params.InputProps.endAdornment}
                      </>
                    ),
                  }}
                />
              )}
              renderOption={(props, option) => (
                <Box component="li" {...props}>
                  <Box sx={{ flexGrow: 1 }}>
                    <Typography
                      variant="body2"
                      sx={{ fontWeight: option.resultType === 'location' ? 600 : 400 }}
                    >
                      {option.name}
                      {option.resultType === 'location' && option.route_count > 0 && (
                        <Typography component="span" variant="caption" sx={{ ml: 1, color: 'primary.main' }}>
                          ({option.route_count} routes)
                        </Typography>
                      )}
                    </Typography>
                    {option.resultType === 'route' && (
                      <Typography variant="caption" color="text.secondary">
                        {option.grade || 'N/A'} • {option.routeType || 'Unknown type'}
                      </Typography>
                    )}
                    {option.resultType === 'location' && (
                      <Typography variant="caption" color="text.secondary">
                        {option.latitude && option.longitude
                          ? `${option.latitude.toFixed(2)}°, ${option.longitude.toFixed(2)}°`
                          : 'Coordinates unknown'}
                      </Typography>
                    )}
                  </Box>
                </Box>
              )}
              noOptionsText={
                routeSearch.length < 2 ? 'Type to search routes or locations...' : searchError ?? 'No results found'
              }
            />
            {!compact && (
              <Typography variant="caption" color="text.secondary" sx={{ mt: 0.5, display: 'block' }}>
                Search by route name or climbing area (case-insensitive) • Click route markers for details
              </Typography>
            )}
          </Box>

          {/* Submit Button */}
          <Button
            type="submit"
            variant="contained"
            color="primary"
            size="large"
            fullWidth
            disabled={!selectedRoute}
            startIcon={<SearchIcon />}
            sx={{
              py: 1.5,
              fontWeight: 600,
              fontSize: '1rem',
            }}
          >
            Show on map
          </Button>
        </Box>

        {!compact && (
          <Box sx={{ mt: 3, p: 2, bgcolor: 'info.50', borderRadius: 1, border: 1, borderColor: 'info.200' }}>
            <Typography variant="body2" color="text.secondary">
              <strong>💡 Tip:</strong> Route data includes elevation and route type automatically.
              Click route markers on the map to quickly select popular routes.
            </Typography>
          </Box>
        )}
      </CardContent>
    </Card>
  );
}
