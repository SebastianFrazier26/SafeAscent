import React, { useState, useEffect, useRef } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  Box,
  Tabs,
  Tab,
  Typography,
  IconButton,
  CircularProgress,
  Card,
  CardContent,
  Grid,
  Chip,
  Divider,
  Alert,
  List,
  ListItem,
  ListItemText,
  Paper,
  Button,
  Menu,
  MenuItem,
  useMediaQuery,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import DownloadIcon from '@mui/icons-material/Download';
import LinearProgress from '@mui/material/LinearProgress';
import { keyframes } from '@mui/system';

// Custom shimmer animation for loading states
const shimmer = keyframes`
  0% { background-position: -200% 0; }
  100% { background-position: 200% 0; }
`;

/**
 * Get themed icon and color for route type
 * Returns emoji + label + color theme for consistent route type display
 */
function getRouteTypeTheme(type) {
  const normalizedType = (type || '').toLowerCase().trim();

  const themes = {
    'rock': { icon: '🪨', label: 'Rock', color: '#8B7355', bgColor: '#F5F0E8' },
    'trad': { icon: '🪨', label: 'Trad', color: '#8B7355', bgColor: '#F5F0E8' },
    'sport': { icon: '⚡', label: 'Sport', color: '#FF6B35', bgColor: '#FFF3EE' },
    'alpine': { icon: '🏔️', label: 'Alpine', color: '#4A90A4', bgColor: '#E8F4F8' },
    'ice': { icon: '🧊', label: 'Ice', color: '#00BCD4', bgColor: '#E0F7FA' },
    'mixed': { icon: '🧊🪨', label: 'Mixed', color: '#7B68EE', bgColor: '#F0EBFF' },
    'aid': { icon: '🔩', label: 'Aid', color: '#607D8B', bgColor: '#ECEFF1' },
    'toprope': { icon: '🧗', label: 'Top Rope', color: '#4CAF50', bgColor: '#E8F5E9' },
    'boulder': { icon: '💪', label: 'Boulder', color: '#FF9800', bgColor: '#FFF8E1' },
  };

  // Check for ice/mixed combinations
  if (normalizedType.includes('ice') && normalizedType.includes('mixed')) {
    return themes['mixed'];
  }
  if (normalizedType.includes('ice')) {
    return themes['ice'];
  }
  if (normalizedType.includes('mixed')) {
    return themes['mixed'];
  }

  // Direct matches
  if (themes[normalizedType]) {
    return themes[normalizedType];
  }

  // Default for unknown types
  return { icon: '🧗', label: type || 'Unknown', color: '#9E9E9E', bgColor: '#F5F5F5' };
}

// Loading component with Material Design 3 styling
function LoadingState({ message = 'Loading data...' }) {
  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: 'center',
        minHeight: 400,
        gap: 3,
      }}
    >
      <Box
        sx={{
          width: 80,
          height: 80,
          borderRadius: '50%',
          background: 'linear-gradient(135deg, #1976d2 0%, #42a5f5 50%, #1976d2 100%)',
          backgroundSize: '200% 200%',
          animation: `${shimmer} 2s ease-in-out infinite`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          boxShadow: '0 4px 20px rgba(25, 118, 210, 0.3)',
        }}
      >
        <CircularProgress
          size={48}
          thickness={2}
          sx={{
            color: 'white',
            '& .MuiCircularProgress-circle': {
              strokeLinecap: 'round',
            },
          }}
        />
      </Box>
      <Box sx={{ textAlign: 'center' }}>
        <Typography variant="h6" fontWeight={500} color="primary.main">
          {message}
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
          Analyzing route conditions...
        </Typography>
      </Box>
      <LinearProgress
        sx={{
          width: 200,
          height: 6,
          borderRadius: 3,
          bgcolor: 'grey.200',
          '& .MuiLinearProgress-bar': {
            borderRadius: 3,
            background: 'linear-gradient(90deg, #1976d2, #42a5f5, #1976d2)',
            backgroundSize: '200% 100%',
            animation: `${shimmer} 1.5s ease-in-out infinite`,
          },
        }}
      />
    </Box>
  );
}

// Fun "Data on its way" component for routes without data yet
const roadblockBounce = keyframes`
  0%, 100% { transform: translateY(0) rotate(-5deg); }
  50% { transform: translateY(-8px) rotate(5deg); }
`;

const progressPulse = keyframes`
  0% { width: 15%; left: 0; }
  50% { width: 35%; left: 30%; }
  100% { width: 15%; left: 85%; }
`;

function DataOnTheWay({ title = "Data on its way!", message }) {
  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        minHeight: 350,
        textAlign: 'center',
        py: 4,
      }}
    >
      {/* Animated roadblock emojis */}
      <Box sx={{ display: 'flex', gap: 2, mb: 3 }}>
        <Typography
          variant="h2"
          sx={{
            animation: `${roadblockBounce} 1.2s ease-in-out infinite`,
            animationDelay: '0s',
          }}
        >
          🚧
        </Typography>
        <Typography
          variant="h2"
          sx={{
            animation: `${roadblockBounce} 1.2s ease-in-out infinite`,
            animationDelay: '0.2s',
          }}
        >
          🏔️
        </Typography>
        <Typography
          variant="h2"
          sx={{
            animation: `${roadblockBounce} 1.2s ease-in-out infinite`,
            animationDelay: '0.4s',
          }}
        >
          🚧
        </Typography>
      </Box>

      {/* Title */}
      <Typography
        variant="h5"
        fontWeight={600}
        color="primary.main"
        gutterBottom
      >
        {title}
      </Typography>

      {/* Custom message */}
      {message && (
        <Typography
          variant="body1"
          color="text.secondary"
          sx={{ maxWidth: 400, mb: 3 }}
        >
          {message}
        </Typography>
      )}

      {/* Kinetic progress bar */}
      <Box
        sx={{
          width: 280,
          height: 8,
          bgcolor: 'grey.200',
          borderRadius: 4,
          overflow: 'hidden',
          position: 'relative',
        }}
      >
        <Box
          sx={{
            position: 'absolute',
            height: '100%',
            background: 'linear-gradient(90deg, #ff9800, #ffc107, #ff9800)',
            borderRadius: 4,
            animation: `${progressPulse} 2s ease-in-out infinite`,
          }}
        />
      </Box>

      {/* Check back later */}
      <Typography
        variant="body2"
        color="text.secondary"
        sx={{ mt: 2, fontStyle: 'italic' }}
      >
        🕐 Check back later for updates!
      </Typography>
    </Box>
  );
}

import {
  LineChart,
  Line,
  BarChart,
  Bar,
  ComposedChart,
  Scatter,
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
  PieChart,
  Pie,
  Cell,
  ReferenceLine,
  ReferenceDot,
} from 'recharts';
import { format, parseISO } from 'date-fns';
import {
  CONFIDENCE_LABEL,
  describeWeather,
  formatDaysAhead,
  formatEvidence,
  INSUFFICIENT_DATA_LABEL,
  markerStyle,
  INSUFFICIENT_DATA_MESSAGE,
  NO_RISK_HEX,
  UNAVAILABLE_CHIP_STYLE,
  formatRiskScore,
  formatRiskTooltip,
  formatScoreWithRange,
  isInsufficientData,
  isRiskScore,
  riskChipStyle,
} from '../utils/riskUtils';
import { SCORE_UNAVAILABLE_MESSAGE } from '../services/api';
import RiskScoreSummary from './RiskScoreSummary';
import AscentsHeadline from './AscentsHeadline';
import RiskSwatch from './RiskSwatch';
import WeatherCredit from './WeatherCredit';
import { readableTextOn } from '../utils/color';
import {
  LOGGED_ASCENTS_NOTE,
  formatAccidentAscentCounts,
  formatAccidentsWithoutAscents,
  formatCount,
  formatDataSpans,
  formatUndated,
} from '../utils/ascentCounts';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';

const chipColorsOn = (bgcolor) => ({ bgcolor, color: readableTextOn(bgcolor) });

// A stored-score cell: a number (ok), gray "Insufficient data" (no evidence), or an em-dash
// when the model has no row at all. Never 0.
function storedScoreChipLabel(cell) {
  if (isInsufficientData(cell)) return INSUFFICIENT_DATA_LABEL;
  return isRiskScore(cell?.risk_score) ? cell.risk_score.toFixed(1) : '—';
}

function formatScoreRange(range) {
  if (!Array.isArray(range) || range.length !== 2 || !range.every(isRiskScore)) return null;
  return `${range[0].toFixed(1)}–${range[1].toFixed(1)}`;
}

// Hexes, not theme names, so the text colour can be computed from them.
const SEVERITY_BG = { fatal: '#b71c1c', serious: '#e65100', moderate: '#f57c00', minor: '#fbc02d' };

function severityBg(severity) {
  const s = severity.toLowerCase();
  if (s.includes('fatal') || s.includes('death')) return SEVERITY_BG.fatal;
  if (s.includes('serious') || s.includes('severe')) return SEVERITY_BG.serious;
  if (s.includes('moderate')) return SEVERITY_BG.moderate;
  if (s.includes('minor')) return SEVERITY_BG.minor;
  return NO_RISK_HEX;
}

/**
 * Check if a string segment looks like malformed MP IDs (mostly numbers/slashes)
 */
function isMalformedSegment(segment) {
  if (!segment || typeof segment !== 'string') return true;
  const cleaned = segment.trim();
  if (cleaned.length < 2) return true;

  // Count letters vs digits/slashes/commas
  const letterCount = (cleaned.match(/[a-zA-Z]/g) || []).length;
  const digitSlashCount = (cleaned.match(/[0-9/,]/g) || []).length;

  // If more than 2x as many digits/slashes as letters and more than 5 total, it's malformed
  return digitSlashCount > letterCount * 2 && digitSlashCount > 5;
}

/**
 * Clean a single location name segment
 */
function cleanSegment(segment) {
  if (!segment || typeof segment !== 'string') return null;

  let cleaned = segment.trim();

  // Strip trailing numeric/stat blobs sometimes appended to area names
  // (e.g., "Joshua Tree National Park4,829/761/858/1,759/0/29/0/0/7,975")
  const statsMatch = cleaned.match(/([0-9][0-9,/]+)\s*$/);
  if (statsMatch) {
    const tail = statsMatch[1];
    const hasDelimiters = tail.includes('/') || tail.includes(',');
    if (hasDelimiters || tail.length >= 5) {
      cleaned = cleaned.slice(0, statsMatch.index).trim();
    }
  }

  // Check if it's mostly numbers and slashes (malformed MP IDs)
  if (isMalformedSegment(cleaned)) return null;

  // Remove trailing ", the" or ", The"
  cleaned = cleaned.replace(/,\s*[Tt]he\s*$/, '').trim();

  // Remove leading/trailing commas
  cleaned = cleaned.replace(/^,\s*/, '').replace(/,\s*$/, '').trim();

  // If result is empty or just whitespace, return null
  if (!cleaned || cleaned.length < 2) return null;

  return cleaned;
}

/**
 * Clean up malformed location names
 * Handles:
 * - Names ending with ", the" or starting with commas
 * - Names that are just numbers/slashes (e.g., "565/1,324/203/533")
 * - Breadcrumb paths with " → " separators (cleans each segment)
 * - Empty or whitespace-only names
 */
function cleanLocationName(name) {
  if (!name || typeof name !== 'string') return null;

  // Check if it's a breadcrumb path (contains " → ")
  if (name.includes(' → ')) {
    const segments = name.split(' → ');
    const cleanedSegments = segments
      .map(seg => cleanSegment(seg))
      .filter(seg => seg !== null);

    if (cleanedSegments.length === 0) return null;
    return cleanedSegments.join(' → ');
  }

  // Single segment - clean directly
  return cleanSegment(name);
}

/**
 * Get best available location name from multiple sources
 */
function getBestLocationName(sources) {
  for (const source of sources) {
    const cleaned = cleanLocationName(source);
    if (cleaned) return cleaned;
  }
  return 'Location unavailable';
}

/**
 * Display-only cleanup for winter route titles where type suffix lacks separator.
 * Example: "North Face Ice" -> "North Face - Ice"
 */
function formatRouteNameWithType(name, routeType) {
  const safeName = (name || '').trim();
  const safeType = (routeType || '').trim();

  if (!safeName || !safeType) return safeName || 'Unknown Route';

  const normalizedType = safeType.toLowerCase();
  if (!['ice', 'mixed'].includes(normalizedType)) {
    return safeName;
  }

  const dashedSuffix = new RegExp(`\\s[-–—]\\s${normalizedType}\\b\\s*$`, 'i');
  if (dashedSuffix.test(safeName)) {
    return safeName;
  }

  const spacedSuffix = new RegExp(`\\s+${normalizedType}\\b\\s*$`, 'i');
  if (spacedSuffix.test(safeName)) {
    return safeName.replace(spacedSuffix, ` - ${safeType}`);
  }

  return safeName;
}

// Driven by the fetch state, not routeData.risk_score, so "still loading" and "failed"
// read differently and neither shows a number.
function headerRiskChip(safety) {
  if (!safety || safety.status === 'loading') {
    return { label: 'Risk: loading…', colors: UNAVAILABLE_CHIP_STYLE };
  }
  if (safety.status === 'error') {
    return { label: 'Risk: Unavailable', colors: UNAVAILABLE_CHIP_STYLE };
  }
  if (safety.status === 'insufficient') {
    return { label: `Risk: ${INSUFFICIENT_DATA_LABEL}`, colors: riskChipStyle(safety.data), cell: safety.data };
  }
  const lowConfidence = safety.data.confidence === 'low' ? ` (${CONFIDENCE_LABEL.low.toLowerCase()})` : '';
  return {
    label: `Risk: ${formatRiskScore(safety.data.risk_score)}${lowConfidence}`,
    colors: riskChipStyle(safety.data),
    cell: safety.data,
  };
}

// Tab panel component
function TabPanel({ children, value, index, ...other }) {
  return (
    <div
      role="tabpanel"
      hidden={value !== index}
      id={`analytics-tabpanel-${index}`}
      aria-labelledby={`analytics-tab-${index}`}
      {...other}
    >
      {value === index && <Box sx={{ py: 3 }}>{children}</Box>}
    </div>
  );
}

const EMPTY_TAB_DATA = {
  forecast: null,
  routeDetails: null,
  accidents: null,
  breakdown: null,
  historical: null,
  timeOfDay: null,
  ascents: null,
};

export default function RouteAnalyticsModal({ open, onClose, routeData, selectedDate, safety, onRetrySafety }) {
  const [currentTab, setCurrentTab] = useState(1);  // Default to Route Details tab
  const fullScreen = useMediaQuery((theme) => theme.breakpoints.down('md'));
  const [loading, setLoading] = useState({});
  const routeId = routeData?.route_id ?? null;
  const routeDateKey = routeId === null ? null : `${routeId}|${selectedDate}`;
  // Every change of route or date opens a new visit, so A -> B -> A does not accept
  // responses still in flight from the first visit to A.
  const [visit, setVisit] = useState({ routeDateKey, n: 0 });
  if (visit.routeDateKey !== routeDateKey) setVisit({ routeDateKey, n: visit.n + 1 });
  const dataKey = routeDateKey === null ? null : `${routeDateKey}#${visit.n}`;
  const [tabData, setTabData] = useState({ key: null, ...EMPTY_TAB_DATA });
  // Tab data is filed under the visit it was requested in, so another route's (or date's)
  // response can never render here even if it lands after a switch.
  const data = tabData.key === dataKey ? tabData : EMPTY_TAB_DATA;
  const currentKeyRef = useRef(dataKey);
  const [error, setError] = useState(null);
  const [exportMenuAnchor, setExportMenuAnchor] = useState(null);
  const displayRouteName = formatRouteNameWithType(routeData?.name, routeData?.type);
  const riskChip = headerRiskChip(safety);
  const headerHatch = markerStyle(riskChip.cell);

  // Reset tab when modal opens - default to Route Details (tab 1)
  useEffect(() => {
    if (open) {
      setCurrentTab(1);  // Route Details as default tab
      setError(null);
    }
  }, [open]);

  useEffect(() => {
    currentKeyRef.current = dataKey;
    setLoading({});
    setError(null);
  }, [dataKey]);

  // Fetch data based on current tab
  useEffect(() => {
    if (!open || dataKey === null) return;

    const requestKey = dataKey;
    const isCurrent = () => currentKeyRef.current === requestKey;
    const store = (field, value) => {
      if (!isCurrent()) return;
      setTabData(prev => ({
        ...(prev.key === requestKey ? prev : { key: requestKey, ...EMPTY_TAB_DATA }),
        [field]: value,
      }));
    };
    const settle = (field) => {
      if (isCurrent()) setLoading(prev => ({ ...prev, [field]: false }));
    };

    const fetchTabData = async () => {
      try {
        switch (currentTab) {
          case 0: // 7-Day Forecast
            if (!data.forecast) {
              setLoading(prev => ({ ...prev, forecast: true }));
              const response = await fetch(
                `${API_BASE}/mp-routes/${routeId}/forecast?start_date=${selectedDate}`
              );
              if (!response.ok) throw new Error('Failed to fetch forecast data');
              const forecastData = await response.json();
              store('forecast', forecastData);
              settle('forecast');
            }
            break;

          case 1: // Route Characteristics
            if (!data.routeDetails) {
              setLoading(prev => ({ ...prev, routeDetails: true }));
              const response = await fetch(`${API_BASE}/mp-routes/${routeId}`);
              if (!response.ok) throw new Error('Failed to fetch route details');
              const routeDetails = await response.json();
              store('routeDetails', routeDetails);
              settle('routeDetails');
            }
            break;

          case 2: // Accident Reports
            if (!data.accidents) {
              setLoading(prev => ({ ...prev, accidents: true }));
              const response = await fetch(
                `${API_BASE}/mp-routes/${routeId}/accidents`
              );
              if (!response.ok) throw new Error('Failed to fetch accident data');
              const accidentData = await response.json();
              store('accidents', accidentData);
              settle('accidents');
            }
            break;

          case 3: // Risk Score Breakdown
            if (!data.breakdown) {
              setLoading(prev => ({ ...prev, breakdown: true }));
              try {
                const response = await fetch(
                  `${API_BASE}/mp-routes/${routeId}/risk-breakdown?target_date=${selectedDate}`
                );
                if (response.status === 404) {
                  store('breakdown', { error: SCORE_UNAVAILABLE_MESSAGE });
                } else if (!response.ok) {
                  const errorText = await response.text();
                  store('breakdown', { error: `API error: ${response.status} - ${errorText.substring(0, 100)}` });
                } else {
                  const breakdownData = await response.json();
                  store('breakdown', breakdownData);
                }
              } catch (fetchErr) {
                store('breakdown', { error: `Network error: ${fetchErr.message}` });
              }
              settle('breakdown');
            }
            break;

          case 4: // Risk Trends (Historical)
            if (!data.historical || data.historical.reference_date !== selectedDate) {
              setLoading(prev => ({ ...prev, historical: true }));
              const response = await fetch(
                `${API_BASE}/mp-routes/${routeId}/historical-trends?days=365&target_date=${encodeURIComponent(selectedDate)}`
              );
              if (!response.ok) throw new Error('Failed to fetch historical data');
              const historicalData = await response.json();
              store('historical', historicalData);
              settle('historical');
            }
            break;

          case 5: // Time of Day Analysis
            if (!data.timeOfDay) {
              setLoading(prev => ({ ...prev, timeOfDay: true }));
              try {
                const response = await fetch(
                  `${API_BASE}/mp-routes/${routeId}/time-of-day?target_date=${selectedDate}`
                );
                if (!response.ok) {
                  const errorText = await response.text();
                  store('timeOfDay', { error: `API error: ${response.status} - ${errorText.substring(0, 100)}` });
                } else {
                  const timeOfDayData = await response.json();
                  store('timeOfDay', timeOfDayData);
                }
              } catch (fetchErr) {
                store('timeOfDay', { error: `Network error: ${fetchErr.message}` });
              }
              settle('timeOfDay');
            }
            break;

          case 6: // Ascent Analytics
            if (!data.ascents) {
              setLoading(prev => ({ ...prev, ascents: true }));
              const response = await fetch(
                `${API_BASE}/mp-routes/${routeId}/ascent-analytics`
              );
              if (!response.ok) throw new Error('Failed to fetch ascent analytics');
              const ascentsData = await response.json();
              store('ascents', ascentsData);
              settle('ascents');
            }
            break;

          default:
            break;
        }
      } catch (err) {
        if (!isCurrent()) return;
        console.error('Error fetching tab data:', err);
        setError(err.message);
        // Clear loading state for the current tab
        const tabKeys = ['forecast', 'routeDetails', 'accidents', 'breakdown', 'historical', 'timeOfDay', 'ascents'];
        const currentTabKey = tabKeys[currentTab];
        if (currentTabKey) {
          settle(currentTabKey);
        }
      }
    };

    fetchTabData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentTab, open, dataKey]);
  // Note: data.* intentionally excluded - we only fetch when data is null, not on every change

  const handleTabChange = (event, newValue) => {
    setCurrentTab(newValue);
    setError(null);
  };

  // Export functions
  const handleExportClick = (event) => {
    setExportMenuAnchor(event.currentTarget);
  };

  const handleExportClose = () => {
    setExportMenuAnchor(null);
  };

  const exportAsJSON = () => {
    const exportData = {
      route: routeData,
      date: selectedDate,
      analytics: data,
      exported_at: new Date().toISOString(),
    };

    const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${displayRouteName.replace(/[^a-z0-9]/gi, '_')}_analytics_${selectedDate}.json`;
    link.click();
    URL.revokeObjectURL(url);
    handleExportClose();
  };

  const exportAsCSV = () => {
    // Build CSV with key metrics
    let csv = 'SafeAscent Route Analytics Export\n\n';
    csv += `Route Name,${displayRouteName}\n`;
    csv += `Location,${getBestLocationName([data.routeDetails?.location_name, routeData.mountain_name, routeData.location_name])}\n`;
    csv += `Type,${routeData.type}\n`;
    csv += `Grade,${routeData.grade}\n`;
    // Bare number like the forecast rows so the column stays numeric; missing -> empty cell.
    csv += `Risk Score,${isRiskScore(routeData.risk_score) ? routeData.risk_score : ''}\n`;
    if (routeData.data_status) csv += `Data Status,${routeData.data_status}\n`;
    csv += `Date,${selectedDate}\n\n`;

    // Add 7-day forecast if available
    if (data.forecast && data.forecast.forecast_days) {
      csv += '\n7-Day Forecast\n';
      csv += 'Date,Risk Score,Weather Summary,Temp High,Temp Low,Precip,Wind Speed,Data Status\n';
      data.forecast.forecast_days.forEach(day => {
        const precipMm = day.precip_mm || 0;
        csv += `${day.date},${isRiskScore(day.risk_score) ? day.risk_score : ''},"${day.weather_summary}",${day.temp_high},${day.temp_low},${precipMm},${day.wind_speed},${day.data_status ?? ''}\n`;
      });
    }

    // Add accident reports if available
    if (data.accidents && data.accidents.accidents) {
      csv += '\nAccident Reports\n';
      csv += 'Date,Route,Same Route,Severity,Description\n';
      data.accidents.accidents.slice(0, 20).forEach(acc => {
        const desc = (acc.description || '').replace(/"/g, '""').substring(0, 100);
        csv += `${acc.date || 'Unknown'},${acc.route_name},${acc.same_route ? 'Yes' : 'No'},${acc.injury_severity || 'Unknown'},"${desc}"\n`;
      });
    }

    const blob = new Blob([csv], { type: 'text/csv' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${displayRouteName.replace(/[^a-z0-9]/gi, '_')}_analytics_${selectedDate}.csv`;
    link.click();
    URL.revokeObjectURL(url);
    handleExportClose();
  };

  if (!routeData) return null;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      maxWidth="xl"
      fullWidth
      fullScreen={fullScreen}
      PaperProps={{
        sx: fullScreen ? {} : {
          height: '90vh',
          maxHeight: '90vh',
        },
      }}
    >
      <DialogTitle sx={{ bgcolor: 'primary.main', color: 'white', pr: 14 }}>
        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', pr: 8 }}>
          <Box sx={{ flex: 1 }}>
            <Typography variant="h5" component="div" fontWeight={600}>
              {displayRouteName}
            </Typography>
            <Typography variant="body2" sx={{ opacity: 0.9, mt: 0.5 }}>
              {getBestLocationName([data.routeDetails?.location_name, routeData.mountain_name, routeData.location_name])} • {routeData.type} • Grade {routeData.grade}
            </Typography>
          </Box>
          <Chip
            label={riskChip.label}
            icon={headerHatch.hatch ? (
              <RiskSwatch fill={headerHatch.fill} hatch borderColor={riskChip.colors.color} testId="risk-header-hatch" />
            ) : undefined}
            sx={{
              ...riskChip.colors,
              fontWeight: 600,
              fontSize: '1rem',
              mr: 2,
            }}
          />
        </Box>
        <IconButton
          onClick={handleExportClick}
          sx={{
            position: 'absolute',
            right: 56,
            top: 12,
            color: 'white',
            '&:hover': { bgcolor: 'rgba(255,255,255,0.1)' },
          }}
          title="Export Analytics Data"
        >
          <DownloadIcon />
        </IconButton>
        <IconButton
          onClick={onClose}
          sx={{
            position: 'absolute',
            right: 12,
            top: 12,
            color: 'white',
            '&:hover': { bgcolor: 'rgba(255,255,255,0.1)' },
          }}
        >
          <CloseIcon />
        </IconButton>
        <Menu
          anchorEl={exportMenuAnchor}
          open={Boolean(exportMenuAnchor)}
          onClose={handleExportClose}
        >
          <MenuItem onClick={exportAsJSON}>
            <Typography variant="body2">📄 Export as JSON</Typography>
          </MenuItem>
          <MenuItem onClick={exportAsCSV}>
            <Typography variant="body2">📊 Export as CSV</Typography>
          </MenuItem>
        </Menu>
      </DialogTitle>

      <Box sx={{ borderBottom: 1, borderColor: 'divider', bgcolor: 'grey.50' }}>
        <Tabs
          value={currentTab}
          onChange={handleTabChange}
          variant="fullWidth"
          sx={{
            '& .MuiTab-root': {
              minHeight: 64,
              fontSize: '0.9rem',
              fontWeight: 500,
            },
          }}
        >
          <Tab label="7-Day Forecast" />
          <Tab label="Route Details" />
          <Tab label="Accident Reports" />
          <Tab label="Risk Breakdown" />
          <Tab label="Risk Trends" />
          <Tab label="Time of Day" />
          <Tab label="Ascents" />
        </Tabs>
      </Box>

      <DialogContent sx={{ bgcolor: 'grey.50', overflow: 'auto' }}>
        {safety?.status === 'error' && !safety.unavailable && (
          <Alert
            severity="error"
            sx={{ mb: 2 }}
            action={
              <Button color="inherit" size="small" onClick={onRetrySafety}>
                Retry
              </Button>
            }
          >
            Couldn&apos;t load the risk score for this route. {safety.message}
          </Alert>
        )}
        <RiskScoreSummary safety={safety} />
        {error && (
          <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
            {error}
          </Alert>
        )}

        {/* Tab 0: 7-Day Forecast */}
        <TabPanel value={currentTab} index={0}>
          <ForecastTab
            data={data.forecast}
            loading={loading.forecast}
            selectedDate={selectedDate}
            routeData={routeData}
            routeDetails={data.routeDetails}
          />
          <WeatherCredit />
        </TabPanel>

        {/* Tab 1: Route Characteristics */}
        <TabPanel value={currentTab} index={1}>
          <RouteDetailsTab
            data={data.routeDetails}
            loading={loading.routeDetails}
            routeData={routeData}
          />
        </TabPanel>

        {/* Tab 2: Accident Reports */}
        <TabPanel value={currentTab} index={2}>
          <AccidentsTab
            data={data.accidents}
            loading={loading.accidents}
            routeData={routeData}
          />
          <WeatherCredit />
        </TabPanel>

        {/* Tab 3: Risk Score Breakdown */}
        <TabPanel value={currentTab} index={3}>
          <RiskBreakdownTab
            data={data.breakdown}
            loading={loading.breakdown}
            routeData={routeData}
          />
          <WeatherCredit />
        </TabPanel>

        {/* Tab 4: Risk Trends (Historical) */}
        <TabPanel value={currentTab} index={4}>
          <RiskTrendsTab
            data={data.historical}
            loading={loading.historical}
            routeData={routeData}
            selectedDate={selectedDate}
          />
          <WeatherCredit />
        </TabPanel>

        {/* Tab 5: Time of Day Analysis */}
        <TabPanel value={currentTab} index={5}>
          <TimeOfDayTab
            data={data.timeOfDay}
            loading={loading.timeOfDay}
            routeData={routeData}
            selectedDate={selectedDate}
          />
          <WeatherCredit />
        </TabPanel>

        {/* Tab 6: Ascent Analytics */}
        <TabPanel value={currentTab} index={6}>
          <AscentsHeadline safety={safety} routeType={routeData?.type} selectedDate={selectedDate} />
          <AscentsTab
            data={data.ascents}
            loading={loading.ascents}
            routeData={routeData}
          />
        </TabPanel>
      </DialogContent>
    </Dialog>
  );
}

// ============================================================================
// TAB COMPONENTS
// ============================================================================

// Helper to convert Celsius to Fahrenheit
const celsiusToFahrenheit = (celsius) => {
  if (celsius === null || celsius === undefined) return null;
  return Math.round(celsius * 9/5 + 32);
};

// Helper to convert m/s to mph
const msToMph = (ms) => {
  if (ms === null || ms === undefined) return null;
  return Math.round(ms * 2.237);
};

// Helper to convert Celsius to Fahrenheit without integer rounding (for chart math)
const celsiusToFahrenheitPrecise = (celsius) => {
  if (celsius === null || celsius === undefined || Number.isNaN(Number(celsius))) return null;
  return (Number(celsius) * 9) / 5 + 32;
};

// Parse YYYY-MM-DD as local date to avoid timezone day-shift in UI labels.
const parseDateForDisplay = (value) => {
  if (!value) return null;
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value;
  }

  if (typeof value === 'string') {
    const dateOnlyMatch = value.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (dateOnlyMatch) {
      const year = Number(dateOnlyMatch[1]);
      const month = Number(dateOnlyMatch[2]);
      const day = Number(dateOnlyMatch[3]);
      return new Date(year, month - 1, day);
    }

    const parsedIso = parseISO(value);
    if (!Number.isNaN(parsedIso.getTime())) {
      return parsedIso;
    }

    const fallback = new Date(value);
    if (!Number.isNaN(fallback.getTime())) {
      return fallback;
    }
  }

  return null;
};

const formatDateForDisplay = (value, pattern, fallback = 'N/A') => {
  const parsed = parseDateForDisplay(value);
  return parsed ? format(parsed, pattern) : fallback;
};

function ForecastTab({ data, loading, selectedDate: _selectedDate, routeData, routeDetails }) {
  if (loading) {
    return <LoadingState message="Loading forecast data..." />;
  }

  if (!data) {
    return (
      <Alert severity="info">
        No forecast data available. Try selecting a different date.
      </Alert>
    );
  }

  // Get today's data from forecast
  const today = data.today || data.forecast_days?.[0] || {};

  // Convert temps from Celsius to Fahrenheit for display
  const tempHighF = celsiusToFahrenheit(today.temp_high);
  const tempLowF = celsiusToFahrenheit(today.temp_low);
  const windMph = msToMph(today.wind_speed);

  // Handle precipitation - show actual value, 0 if data exists but is 0, N/A if null/undefined
  const precipMm = today.precip_mm;
  const precipChance = today.precip_chance !== undefined && today.precip_chance !== null
    ? today.precip_chance
    : (precipMm !== undefined && precipMm !== null ? Math.min(Math.round(precipMm * 10), 100) : null);

  // Get elevation from forecast API, routeDetails, or fallback to routeData
  const elevationMeters = data?.elevation_meters || routeDetails?.elevation_meters || routeData?.elevation_meters;

  return (
    <Grid container spacing={3}>
      {/* Today's Weather Highlight */}
      <Grid size={12}>
        <Card elevation={3}>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              📍 Today's Conditions at Route Location
            </Typography>
            <Grid container spacing={2} sx={{ mt: 1 }}>
              <Grid size={{ xs: 6, md: 3 }}>
                <Typography variant="body2" color="text.secondary">Temperature</Typography>
                <Typography variant="h5" fontWeight={600}>
                  {tempHighF !== null && tempLowF !== null
                    ? `${tempHighF}°F / ${tempLowF}°F`
                    : today.temp_high !== null && today.temp_low !== null
                      ? `${Math.round(today.temp_high)}°C / ${Math.round(today.temp_low)}°C`
                      : 'N/A'}
                </Typography>
              </Grid>
              <Grid size={{ xs: 6, md: 3 }}>
                <Typography variant="body2" color="text.secondary">Precipitation</Typography>
                <Typography variant="h5" fontWeight={600}>
                  {precipMm !== null && precipMm !== undefined ? `${precipMm.toFixed(1)} mm` : 'N/A'}
                </Typography>
                {precipChance !== null && (
                  <Typography variant="caption" color="text.secondary">
                    {precipChance}% chance
                  </Typography>
                )}
              </Grid>
              <Grid size={{ xs: 6, md: 3 }}>
                <Typography variant="body2" color="text.secondary">Wind Speed</Typography>
                <Typography variant="h5" fontWeight={600}>
                  {windMph !== null ? `${windMph} mph` : today.wind_speed !== null ? `${Math.round(today.wind_speed)} m/s` : 'N/A'}
                </Typography>
              </Grid>
              <Grid size={{ xs: 6, md: 3 }}>
                <Typography variant="body2" color="text.secondary">Elevation</Typography>
                <Typography variant="h5" fontWeight={600}>
                  {elevationMeters ? `${Math.round(elevationMeters * 3.28084).toLocaleString()} ft` : 'N/A'}
                </Typography>
              </Grid>
            </Grid>
          </CardContent>
        </Card>
      </Grid>

      {/* 7-Day Risk Score Trend */}
      <Grid size={{ xs: 12, md: 8 }}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              7-Day Risk Score Forecast
            </Typography>
            <ResponsiveContainer width="100%" height={300}>
              <LineChart data={data.forecast_days || []}>
                <CartesianGrid strokeDasharray="3 3" />
                <XAxis
                  dataKey="date"
                  tickFormatter={(date) => formatDateForDisplay(date, 'EEE M/d', String(date))}
                />
                <YAxis
                  domain={[
                    (dataMin) => Math.max(0, Math.floor(dataMin / 10) * 10 - 10),
                    (dataMax) => Math.min(100, Math.ceil(dataMax / 10) * 10 + 10)
                  ]}
                  tickCount={6}
                />
                <Tooltip
                  labelFormatter={(date) => formatDateForDisplay(date, 'EEEE, MMM d', String(date))}
                  formatter={formatRiskTooltip}
                />
                <Legend />
                <Line
                  type="monotone"
                  dataKey="risk_score"
                  stroke="#1976d2"
                  strokeWidth={3}
                  name="Risk Score"
                  dot={{ r: 6 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      </Grid>

      {/* 7-Day Weather Summary */}
      <Grid size={{ xs: 12, md: 4 }}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              Weather Summary
            </Typography>
            <List dense>
              {data.forecast_days?.slice(0, 7).map((day, idx) => (
                <React.Fragment key={idx}>
                  <ListItem>
                    <ListItemText
                      primary={
                        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <Typography variant="body1" fontWeight={500}>
                            {formatDateForDisplay(day.date, 'EEE M/d', String(day.date))}
                          </Typography>
                          <Chip
                            size="small"
                            label={
                              isInsufficientData(day)
                                ? INSUFFICIENT_DATA_LABEL
                                : isRiskScore(day.risk_score) ? day.risk_score.toFixed(1) : 'N/A'
                            }
                            sx={{
                              ...riskChipStyle(day),
                              fontWeight: 600,
                            }}
                          />
                        </Box>
                      }
                      secondary={
                        <Typography variant="caption" component="div">
                          {day.weather_summary || 'No data'}
                        </Typography>
                      }
                    />
                  </ListItem>
                  {idx < 6 && <Divider />}
                </React.Fragment>
              ))}
            </List>
          </CardContent>
        </Card>
      </Grid>
    </Grid>
  );
}

function RouteDetailsTab({ data, loading, routeData }) {
  if (loading) {
    return <LoadingState message="Loading route details..." />;
  }

  const details = data || routeData;
  const routeTheme = getRouteTypeTheme(details.type);
  const displayDetailsName = formatRouteNameWithType(details.name, details.type);

  // Format elevation display
  const elevationDisplay = details.elevation_meters
    ? `${Math.round(details.elevation_meters * 3.28084).toLocaleString()} ft (${Math.round(details.elevation_meters).toLocaleString()}m)`
    : null;

  // Format coordinates
  const coordsDisplay = details.latitude && details.longitude
    ? `${details.latitude.toFixed(4)}°, ${details.longitude.toFixed(4)}°`
    : null;

  return (
    <Card elevation={2}>
      <CardContent sx={{ p: 3 }}>
        {/* Route Header with Type Badge */}
        <Box sx={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', mb: 3 }}>
          <Box sx={{ flex: 1 }}>
            <Typography variant="h5" fontWeight={700} gutterBottom>
              {displayDetailsName}
            </Typography>
            <Typography variant="body1" color="text.secondary">
              📍 {getBestLocationName([details.location_name, details.mountain_name])}
            </Typography>
          </Box>

          {/* Route Type Badge */}
          <Chip
            label={
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                <span style={{ fontSize: '1.1rem' }}>{routeTheme.icon}</span>
                <span>{routeTheme.label}</span>
              </Box>
            }
            sx={{
              bgcolor: routeTheme.bgColor,
              color: routeTheme.color,
              fontWeight: 600,
              fontSize: '0.95rem',
              py: 2.5,
              px: 1,
              border: `1.5px solid ${routeTheme.color}20`,
            }}
          />
        </Box>

        <Divider sx={{ mb: 3 }} />

        {/* Route Details Grid */}
        <Grid container spacing={3}>
          {/* Grade */}
          <Grid size={{ xs: 6, sm: 3, md: 2.4 }}>
            <Box sx={{ textAlign: 'center', p: 2, bgcolor: 'primary.50', borderRadius: 2, border: '1px solid', borderColor: 'primary.100' }}>
              <Typography variant="h4" fontWeight={700} sx={{ color: '#1565c0' }}>
                {details.grade || '—'}
              </Typography>
              <Typography variant="body2" sx={{ color: '#424242', fontWeight: 500 }}>
                🎯 Grade
              </Typography>
            </Box>
          </Grid>

          {/* Pitches */}
          <Grid size={{ xs: 6, sm: 3, md: 2.4 }}>
            <Box sx={{ textAlign: 'center', p: 2, bgcolor: '#f5f5f5', borderRadius: 2, border: '1px solid #e0e0e0' }}>
              <Typography variant="h4" fontWeight={700} sx={{ color: '#212121' }}>
                {details.pitches ? Math.round(details.pitches) : 1}
              </Typography>
              <Typography variant="body2" sx={{ color: '#424242', fontWeight: 500 }}>
                📏 Pitches
              </Typography>
            </Box>
          </Grid>

          {/* Elevation */}
          <Grid size={{ xs: 6, sm: 3, md: 2.4 }}>
            <Box sx={{ textAlign: 'center', p: 2, bgcolor: '#e8f5e9', borderRadius: 2, border: '1px solid #c8e6c9' }}>
              <Typography variant="h4" fontWeight={700} sx={{ color: '#2e7d32' }}>
                {elevationDisplay ? elevationDisplay.split(' ')[0] : '—'}
              </Typography>
              <Typography variant="body2" sx={{ color: '#424242', fontWeight: 500 }}>
                ⛰️ Elevation
              </Typography>
            </Box>
          </Grid>

          {/* Coordinates */}
          <Grid size={{ xs: 6, sm: 3, md: 4.8 }}>
            <Box sx={{ textAlign: 'center', p: 2, bgcolor: '#fff3e0', borderRadius: 2, border: '1px solid #ffe0b2' }}>
              <Typography variant="h6" fontWeight={600} sx={{ color: '#e65100', fontFamily: 'monospace' }}>
                {coordsDisplay || '—'}
              </Typography>
              <Typography variant="body2" sx={{ color: '#424242', fontWeight: 500 }}>
                🧭 GPS Coordinates
              </Typography>
            </Box>
          </Grid>
        </Grid>

        {/* Mountain Project Link */}
        {details.url && (
          <Box sx={{ mt: 3, pt: 3, borderTop: '1px solid', borderColor: 'divider' }}>
            <Button
              component="a"
              href={details.url}
              target="_blank"
              rel="noopener noreferrer"
              variant="outlined"
              fullWidth
              sx={{
                py: 1.5,
                fontSize: '1rem',
                fontWeight: 600,
                borderRadius: 2,
                textTransform: 'none',
              }}
            >
              🏔️ View on Mountain Project ↗
            </Button>
          </Box>
        )}

        {/* Approach Notes (if available) */}
        {details.approach_notes && (
          <Box sx={{ mt: 3, pt: 3, borderTop: '1px solid', borderColor: 'divider' }}>
            <Typography variant="subtitle1" fontWeight={600} gutterBottom>
              🥾 Approach Notes
            </Typography>
            <Typography variant="body2" color="text.secondary" sx={{ lineHeight: 1.7 }}>
              {details.approach_notes}
            </Typography>
          </Box>
        )}
      </CardContent>
    </Card>
  );
}

const NEARBY_UNAVAILABLE_MESSAGE = "Nearby accidents unavailable: this route's area has no coordinates.";

function AccidentsTab({ data, loading, routeData }) {
  const [showCount, setShowCount] = useState(10);

  if (loading) {
    return <LoadingState message="Loading accident reports..." />;
  }

  // Without route coordinates only linked reports can be listed, so an empty or short
  // list must not read as "no accidents around here".
  const nearbyUnavailable = data?.nearby_search === false;
  const nearbyUnavailableAlert = (
    <Alert severity="warning" sx={{ mb: 2 }}>
      {NEARBY_UNAVAILABLE_MESSAGE}
    </Alert>
  );

  if (!data || data.accidents?.length === 0) {
    return nearbyUnavailable ? nearbyUnavailableAlert : (
      <Alert severity="info">
        No accident reports found for this mountain.
      </Alert>
    );
  }

  const displayedAccidents = data.accidents.slice(0, showCount);
  const hasMore = data.accidents.length > showCount;
  const totalAccidents = Number.isInteger(data.total_accidents) && data.total_accidents >= data.accidents.length
    ? data.total_accidents
    : data.accidents.length;

  return (
    <Box>
      <Typography variant="h6" gutterBottom fontWeight={600}>
        ⚠️ Accident Reports for {getBestLocationName([data.location_name, routeData.mountain_name, formatRouteNameWithType(routeData.name, routeData.type)])}
      </Typography>
      <Typography variant="body2" color="text.secondary" paragraph>
        Showing {displayedAccidents.length} of {totalAccidents} accidents
        {totalAccidents > data.accidents.length && ` (first ${data.accidents.length} loaded)`}.
        Accidents on the same route are highlighted.
      </Typography>
      {nearbyUnavailable && nearbyUnavailableAlert}

      <Grid container spacing={2}>
        {displayedAccidents.map((accident, idx) => (
          <Grid size={12} key={idx}>
            <Card
              elevation={accident.same_route ? 4 : 1}
              sx={{
                border: accident.same_route ? 2 : 1,
                borderColor: accident.same_route ? 'error.main' : 'divider',
                bgcolor: accident.same_route ? 'error.50' : 'background.paper',
              }}
            >
              <CardContent>
                {/* Header Row: Date, Severity Badge, Relevance */}
                <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', mb: 2 }}>
                  <Box sx={{ flex: 1 }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mb: 1 }}>
                      <Typography variant="subtitle1" fontWeight={700} sx={{ color: 'text.primary' }}>
                        📅 {accident.date ? formatDateForDisplay(accident.date, 'MMMM d, yyyy', 'Date unknown') : 'Date unknown'}
                      </Typography>
                      {accident.same_route && (
                        <Chip label="SAME ROUTE" size="small" color="error" sx={{ fontWeight: 600 }} />
                      )}
                      {accident.injury_severity && (
                        <Chip
                          label={accident.injury_severity}
                          size="small"
                          sx={{
                            fontWeight: 600,
                            ...chipColorsOn(severityBg(accident.injury_severity)),
                          }}
                        />
                      )}
                    </Box>
                  </Box>

                  {/* Impact bar visualization with distance */}
                  <Box sx={{ width: 180, textAlign: 'right', flexShrink: 0 }}>
                    <Typography variant="caption" sx={{ fontSize: '0.7rem', color: 'text.secondary' }}>
                      Proximity: {Number.isFinite(accident.impact_score) ? `${Math.round(accident.impact_score)}%` : '—'}
                    </Typography>
                    <Box sx={{ height: 6, bgcolor: 'grey.200', borderRadius: 1, overflow: 'hidden', mt: 0.5 }}>
                      <Box
                        sx={{
                          height: '100%',
                          width: `${Number.isFinite(accident.impact_score) ? accident.impact_score : 0}%`,
                          bgcolor: accident.same_route ? 'error.main' : (Number.isFinite(accident.impact_score) && accident.impact_score > 50 ? 'warning.main' : 'info.main'),
                        }}
                      />
                    </Box>
                    <Typography variant="caption" color="text.secondary" sx={{ fontSize: '0.65rem' }}>
                      {Number.isFinite(accident.distance_km) ? `${accident.distance_km.toFixed(1)} km away` : 'Distance unknown'}
                    </Typography>
                  </Box>
                </Box>

                {/* Location & Route Info Grid */}
                <Paper sx={{ p: 1.5, bgcolor: '#f5f5f5', mb: 2, borderRadius: 1 }}>
                  <Grid container spacing={1}>
                    <Grid size={{ xs: 6, sm: 3 }}>
                      <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                        📍 LOCATION
                      </Typography>
                      <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>
                        {getBestLocationName([accident.mountain, accident.location, accident.state])}
                      </Typography>
                    </Grid>
                    <Grid size={{ xs: 6, sm: 3 }}>
                      <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                        🧗 ROUTE
                      </Typography>
                      <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>
                        {cleanLocationName(accident.route_name) || 'Unknown'}
                      </Typography>
                    </Grid>
                    <Grid size={{ xs: 6, sm: 3 }}>
                      <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                        ⚡ ACTIVITY
                      </Typography>
                      <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>
                        {accident.activity || accident.accident_type || 'Unknown'}
                      </Typography>
                    </Grid>
                    <Grid size={{ xs: 6, sm: 3 }}>
                      <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                        📰 SOURCE
                      </Typography>
                      <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>
                        {accident.source || 'Unknown'}
                      </Typography>
                    </Grid>
                  </Grid>
                  {/* Second row for additional details */}
                  {(accident.state || accident.elevation_meters || accident.age_range) && (
                    <Grid container spacing={1} sx={{ mt: 1, pt: 1, borderTop: '1px solid #e0e0e0' }}>
                      {accident.state && (
                        <Grid size={{ xs: 6, sm: 3 }}>
                          <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                            🏛️ STATE
                          </Typography>
                          <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>{accident.state}</Typography>
                        </Grid>
                      )}
                      {accident.elevation_meters && (
                        <Grid size={{ xs: 6, sm: 3 }}>
                          <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                            ⛰️ ELEVATION
                          </Typography>
                          <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>
                            {Math.round(accident.elevation_meters * 3.28084).toLocaleString()} ft
                          </Typography>
                        </Grid>
                      )}
                      {accident.age_range && (
                        <Grid size={{ xs: 6, sm: 3 }}>
                          <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                            👤 AGE
                          </Typography>
                          <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>{accident.age_range}</Typography>
                        </Grid>
                      )}
                      {accident.accident_type && accident.activity && accident.accident_type !== accident.activity && (
                        <Grid size={{ xs: 6, sm: 3 }}>
                          <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, fontSize: '0.65rem', color: '#666666' }}>
                            ⚠️ TYPE
                          </Typography>
                          <Typography variant="body2" sx={{ fontWeight: 500, color: '#212121' }}>{accident.accident_type}</Typography>
                        </Grid>
                      )}
                    </Grid>
                  )}
                </Paper>

                {/* Description */}
                {accident.description && (
                  <Paper sx={{ p: 1.5, bgcolor: '#fafafa', mb: 2, borderRadius: 1 }}>
                    <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, mb: 0.5, color: '#666666' }}>
                      📝 DESCRIPTION
                    </Typography>
                    <Typography variant="body2" sx={{ lineHeight: 1.6, color: '#212121' }}>
                      {accident.description.length > 500 ? `${accident.description.substring(0, 500)}...` : accident.description}
                    </Typography>
                  </Paper>
                )}

                {/* Tags if available */}
                {accident.tags && (
                  <Box sx={{ mb: 2 }}>
                    <Typography variant="caption" sx={{ display: 'block', fontWeight: 600, mb: 0.5, color: '#666666' }}>
                      🏷️ TAGS
                    </Typography>
                    <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
                      {accident.tags.split(',').map((tag, i) => (
                        <Chip key={i} label={tag.trim()} size="small" variant="outlined" sx={{ fontSize: '0.7rem', color: '#212121', borderColor: '#bdbdbd' }} />
                      ))}
                    </Box>
                  </Box>
                )}

                {/* Weather Conditions */}
                {accident.weather && (
                  <Paper sx={{ p: 1.5, bgcolor: '#e3f2fd', border: '1px solid #90caf9', borderRadius: 1 }}>
                    <Typography variant="caption" fontWeight={600} sx={{ display: 'block', mb: 1, color: '#1565c0' }}>
                      🌤️ WEATHER CONDITIONS ON ACCIDENT DATE
                    </Typography>
                    <Grid container spacing={2}>
                      <Grid size={3}>
                        <Typography variant="caption" sx={{ color: '#666666' }}>Temperature</Typography>
                        <Typography variant="body2" fontWeight={600} sx={{ color: '#212121' }}>{accident.weather.temp || 'N/A'}</Typography>
                      </Grid>
                      <Grid size={3}>
                        <Typography variant="caption" sx={{ color: '#666666' }}>Wind</Typography>
                        <Typography variant="body2" fontWeight={600} sx={{ color: '#212121' }}>
                          {accident.weather.wind_speed ? `${accident.weather.wind_speed} m/s` : 'N/A'}
                        </Typography>
                      </Grid>
                      <Grid size={3}>
                        <Typography variant="caption" sx={{ color: '#666666' }}>Precipitation</Typography>
                        <Typography variant="body2" fontWeight={600} sx={{ color: '#212121' }}>
                          {accident.weather.precipitation !== undefined && accident.weather.precipitation !== null ? `${accident.weather.precipitation} mm` : 'N/A'}
                        </Typography>
                      </Grid>
                      <Grid size={3}>
                        <Typography variant="caption" sx={{ color: '#666666' }}>Conditions</Typography>
                        <Typography variant="body2" fontWeight={600} sx={{ color: '#212121' }}>{accident.weather.conditions || 'Unknown'}</Typography>
                      </Grid>
                    </Grid>
                  </Paper>
                )}
              </CardContent>
            </Card>
          </Grid>
        ))}
      </Grid>

      {hasMore && (
        <Box sx={{ display: 'flex', justifyContent: 'center', mt: 3 }}>
          <Chip
            label={`See More (${data.accidents.length - showCount} remaining)`}
            onClick={() => setShowCount(prev => prev + 10)}
            clickable
            color="primary"
            sx={{ fontWeight: 600 }}
          />
        </Box>
      )}
    </Box>
  );
}

// The parts of the one confidence word (owner ruling 2026-12-22): the score shows only the word, the lowest of
// these, and the breakdown says where it comes from.
function ConfidenceBreakdown({ components }) {
  const rows = [
    {
      key: 'data',
      title: 'Accident evidence',
      level: components.data?.level,
      detail: components.data?.evidence ? formatEvidence(components.data.evidence) : null,
    },
    {
      key: 'weather',
      title: 'Weather',
      level: components.weather?.level ?? null,
      note: components.weather?.calibrated === false ? 'Not yet calibrated' : null,
      detail: describeWeather(components.weather ?? null),
    },
  ];
  if (components.days_ahead) {
    rows.push({
      key: 'days',
      title: 'Days ahead',
      level: components.days_ahead.level,
      detail: formatDaysAhead(components.days_ahead.lead_day),
    });
  }
  return (
    <Card data-testid="confidence-breakdown">
      <CardContent>
        <Typography variant="h6" gutterBottom fontWeight={600}>
          How sure is this score?
        </Typography>
        <Typography variant="body2" color="text.secondary" paragraph>
          The confidence shown with the score is the lowest of these.
        </Typography>
        <List>
          {rows.map((row) => (
            <ListItem key={row.key} data-testid={`confidence-${row.key}`}>
              <ListItemText
                primary={
                  <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <Typography variant="body1" fontWeight={600}>{row.title}</Typography>
                    {row.level ? (
                      <Chip label={CONFIDENCE_LABEL[row.level] ?? row.level} size="small" variant="outlined" />
                    ) : row.note ? (
                      <Chip label={row.note} size="small" variant="outlined" />
                    ) : null}
                  </Box>
                }
                secondary={row.detail}
              />
            </ListItem>
          ))}
        </List>
      </CardContent>
    </Card>
  );
}

function StoredScoreBreakdown({ data }) {
  return (
    <Grid container spacing={3}>
      <Grid size={12}>
        <Card elevation={3}>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              📊 Risk Score: {isRiskScore(data.risk_score) ? formatScoreWithRange(data.risk_score, data.score_range) : '—'}
            </Typography>
            {CONFIDENCE_LABEL[data.confidence] && (
              <Typography variant="body2" color="text.secondary">{CONFIDENCE_LABEL[data.confidence]}</Typography>
            )}
            <Typography variant="body2" color="text.secondary" paragraph sx={{ mt: 1 }}>
              The score is this route's percentile among routes of its type for the month. Each factor
              below multiplies the reported-incident rate relative to a typical route of the same type
              and month.
            </Typography>
          </CardContent>
        </Card>
      </Grid>
      {data.confidence_components && (
        <Grid size={12}>
          <ConfidenceBreakdown components={data.confidence_components} />
        </Grid>
      )}
      <Grid size={12}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              What drives this score
            </Typography>
            <List>
              {data.terms.map((term, idx) => (
                <React.Fragment key={term.name ?? idx}>
                  <ListItem>
                    <ListItemText
                      primary={
                        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <Typography variant="body1" fontWeight={600}>{term.label}</Typography>
                          <Chip
                            label={Number.isFinite(term.multiplier) ? `×${term.multiplier.toFixed(2)}` : '—'}
                            size="small"
                            variant="outlined"
                          />
                        </Box>
                      }
                    />
                  </ListItem>
                  {idx < data.terms.length - 1 && <Divider />}
                </React.Fragment>
              ))}
            </List>
          </CardContent>
        </Card>
      </Grid>
    </Grid>
  );
}

function RiskBreakdownTab({ data, loading, routeData }) {
  if (loading) {
    return <LoadingState message="Analyzing risk factors..." />;
  }

  // Handle error responses from API
  if (data?.error) {
    return (
      <Alert severity="warning">
        <Typography variant="body2" fontWeight={600} sx={{ color: 'text.primary' }}>Unable to load risk breakdown</Typography>
        <Typography variant="body2" sx={{ color: 'text.primary' }}>{data.error}</Typography>
      </Alert>
    );
  }

  if (isInsufficientData(data)) {
    return (
      <Alert severity="info">
        <Typography variant="body2" fontWeight={600} sx={{ color: 'text.primary' }}>
          Risk Score: {INSUFFICIENT_DATA_LABEL}
        </Typography>
        <Typography variant="body2" sx={{ color: 'text.primary' }}>{INSUFFICIENT_DATA_MESSAGE}</Typography>
      </Alert>
    );
  }

  if (Array.isArray(data?.terms)) {
    return <StoredScoreBreakdown data={data} />;
  }

  if (!data || !data.factors) {
    return (
      <Alert severity="info">
        <Typography variant="body2" fontWeight={600} sx={{ color: 'text.primary' }}>Risk breakdown not available</Typography>
        <Typography variant="body2" sx={{ color: 'text.primary' }}>
          Risk breakdown data could not be calculated. This may occur if there is insufficient accident data
          near this route or if the safety score has not been pre-computed yet.
        </Typography>
      </Alert>
    );
  }

  const effectiveRiskScore = [data.risk_score, routeData.risk_score].find(isRiskScore) ?? null;
  const scorePointsFor = (contribution) =>
    effectiveRiskScore === null ? null : Number(((effectiveRiskScore * contribution) / 100).toFixed(1));
  const extremeWeather = data.extreme_weather || null;
  const triggeredFactors = (extremeWeather?.triggered_factors || []).map((factor) =>
    factor.replace(/_/g, ' ')
  );

  // Prepare data for pie chart showing factor contributions
  const factorData = data.factors?.map(factor => ({
    name: factor.name,
    value: factor.contribution,
    scorePoints: scorePointsFor(factor.contribution),
    description: factor.description,
  })) || [];

  const COLORS = ['#f44336', '#ff9800', '#ffc107', '#4caf50', '#2196f3'];

  return (
    <Grid container spacing={3}>
      <Grid size={12}>
        <Card elevation={3}>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              📊 Risk Score: {formatRiskScore(effectiveRiskScore)}
            </Typography>
            <Typography variant="body2" color="text.secondary" paragraph>
              This risk score is calculated using statistical analysis of historical accident data,
              weather patterns, and route characteristics. Below is a breakdown of factors that
              contributed to this score.
            </Typography>
            {extremeWeather?.available ? (
              <Alert
                severity={extremeWeather.is_extreme ? 'error' : 'info'}
                sx={{ mt: 2 }}
              >
                <Typography variant="body2" fontWeight={700}>
                  {extremeWeather.is_extreme ? 'Extreme weather amplification active' : 'No extreme weather amplification detected'}
                </Typography>
                <Typography variant="body2">
                  Weather component multiplier: x{Number(extremeWeather.multiplier || 1).toFixed(2)}
                  {triggeredFactors.length > 0 ? ` | Triggered factors: ${triggeredFactors.join(', ')}` : ''}
                </Typography>
              </Alert>
            ) : (
              <Alert severity="info" sx={{ mt: 2 }}>
                <Typography variant="body2" fontWeight={700}>
                  Extreme-weather signal unavailable
                </Typography>
                <Typography variant="body2">
                  Risk still includes weather similarity, but extreme/volatility amplification is excluded for this calculation.
                </Typography>
              </Alert>
            )}
          </CardContent>
        </Card>
      </Grid>

      <Grid size={{ xs: 12, md: 6 }}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              Factor Contributions
            </Typography>
            <ResponsiveContainer width="100%" height={300}>
              <PieChart>
                <Pie
                  data={factorData}
                  cx="50%"
                  cy="50%"
                  labelLine={false}
                  label={({ name, percent }) => `${name}: ${(percent * 100).toFixed(0)}%`}
                  outerRadius={100}
                  fill="#8884d8"
                  dataKey="value"
                >
                  {factorData.map((entry, index) => (
                    <Cell key={`cell-${index}`} fill={COLORS[index % COLORS.length]} />
                  ))}
                </Pie>
                <Tooltip
                  formatter={(value, _name, item) => [
                    `${value}% (~${item?.payload?.scorePoints ?? 'N/A'} pts)`,
                    'Contribution',
                  ]}
                />
              </PieChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      </Grid>

      <Grid size={{ xs: 12, md: 6 }}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              Factor Details
            </Typography>
            <List>
              {data.factors?.map((factor, idx) => (
                <React.Fragment key={idx}>
                  <ListItem>
                    <ListItemText
                      primary={
                        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <Typography variant="body1" fontWeight={600}>
                            {factor.name}
                          </Typography>
                          <Box sx={{ display: 'flex', gap: 1 }}>
                            <Chip
                              label={`+${factor.contribution}%`}
                              size="small"
                              color={factor.contribution > 20 ? 'error' : factor.contribution > 10 ? 'warning' : 'default'}
                            />
                            <Chip
                              label={effectiveRiskScore === null ? 'N/A pts' : `+${scorePointsFor(factor.contribution).toFixed(1)} pts`}
                              size="small"
                              variant="outlined"
                            />
                          </Box>
                        </Box>
                      }
                      secondary={factor.description}
                    />
                  </ListItem>
                  {idx < data.factors.length - 1 && <Divider />}
                </React.Fragment>
              ))}
            </List>
          </CardContent>
        </Card>
      </Grid>

      <Grid size={12}>
        <Alert severity="warning">
          <Typography variant="body2" fontWeight={600}>
            Statistical Analysis, Not Prediction
          </Typography>
          <Typography variant="body2">
            This risk score is derived from statistical patterns in historical data. It is NOT a
            machine learning prediction or forecast. Always use your own judgment, assess current
            conditions on-site, and make decisions based on your experience level.
          </Typography>
        </Alert>
      </Grid>
    </Grid>
  );
}

function MonthlyProfileCard({ profile }) {
  return (
    <Card>
      <CardContent>
        <Typography variant="h6" gutterBottom fontWeight={600}>
          📈 Risk by Month
        </Typography>
        <Typography variant="body2" color="text.secondary" paragraph>
          This route's stored score for each month of the year, with its likely range and confidence.
        </Typography>
        <Grid container spacing={1}>
          {profile.map((cell) => {
            const range = formatScoreRange(cell.score_range);
            return (
              <Grid size={{ xs: 6, sm: 4, md: 2 }} key={cell.month}>
                <Paper sx={{ p: 1.25, textAlign: 'center' }} data-testid={`profile-month-${cell.month}`}>
                  <Typography variant="subtitle2" fontWeight={600}>{cell.month_label}</Typography>
                  <Chip
                    label={storedScoreChipLabel(cell)}
                    size="small"
                    sx={{ ...riskChipStyle(cell), fontWeight: 600, my: 0.5 }}
                  />
                  {range && (
                    <Typography variant="caption" display="block" color="text.secondary">{range}</Typography>
                  )}
                  {CONFIDENCE_LABEL[cell.confidence] && (
                    <Typography variant="caption" display="block" color="text.secondary">
                      {CONFIDENCE_LABEL[cell.confidence]}
                    </Typography>
                  )}
                </Paper>
              </Grid>
            );
          })}
        </Grid>
      </CardContent>
    </Card>
  );
}

function RiskTrendsTab({ data, loading, routeData: _routeData, selectedDate }) {
  if (loading) {
    return <LoadingState message="Loading risk trends..." />;
  }

  const monthlyProfile = Array.isArray(data?.monthly_profile) ? data.monthly_profile : null;
  // Insufficient-data days carry no score, so they don't count toward the trend minimum.
  const daysOfData = (data?.historical_predictions ?? []).filter((p) => isRiskScore(p.risk_score)).length;
  const MIN_DAYS_REQUIRED = 30;
  const hasRiskData = Boolean(data?.historical_predictions && daysOfData >= MIN_DAYS_REQUIRED);
  const weatherVolatility = data?.weather_volatility;
  const hasVolatilityData = Boolean(
    weatherVolatility?.available &&
    Array.isArray(weatherVolatility?.months) &&
    weatherVolatility.months.length > 0
  );

  if (!monthlyProfile && !hasRiskData && !hasVolatilityData) {
    return (
      <DataOnTheWay
        title="📈 Risk Scores Coming Soon!"
        message={daysOfData > 0
          ? `We're collecting historical data for this route. Currently tracking ${daysOfData} day${daysOfData === 1 ? '' : 's'} - need at least ${MIN_DAYS_REQUIRED} days for trend analysis. Check back soon!`
          : (weatherVolatility?.message || "We're building up historical trends for this route. Our prediction models improve as we collect more data over time. Check back in a few weeks!")
        }
      />
    );
  }

  const monthlyVolatilityData = weatherVolatility?.months || [];
  const currentValues = weatherVolatility?.current_values || {};
  const parsedSelectedDate = parseDateForDisplay(selectedDate);
  const selectedMonthNumber = parsedSelectedDate ? parsedSelectedDate.getMonth() + 1 : null;

  const factorCharts = [
    {
      title: 'Temperature Volatility by Month',
      stdKey: 'temperature_std',
      meanKey: 'temperature_mean',
      current: currentValues.temperature,
      unit: '°F',
      color: '#ef6c00',
      transformMean: celsiusToFahrenheitPrecise,
      transformStd: (value) => Number(value) * 1.8,
      transformCurrent: celsiusToFahrenheitPrecise,
    },
    {
      title: 'Precipitation Volatility by Month',
      stdKey: 'precipitation_std',
      meanKey: 'precipitation_mean',
      current: currentValues.precipitation,
      unit: 'mm',
      color: '#1565c0',
      transformMean: (value) => Number(value),
      transformStd: (value) => Number(value),
      transformCurrent: (value) => Number(value),
    },
    {
      title: 'Wind Volatility by Month',
      stdKey: 'wind_speed_std',
      meanKey: 'wind_speed_mean',
      current: currentValues.wind_speed,
      unit: 'm/s',
      color: '#2e7d32',
      transformMean: (value) => Number(value),
      transformStd: (value) => Number(value),
      transformCurrent: (value) => Number(value),
    },
  ].map((factor) => {
    const transformedCurrentRaw = typeof factor.current === 'number'
      ? factor.transformCurrent(factor.current)
      : null;
    const transformedCurrent = Number.isFinite(transformedCurrentRaw) ? transformedCurrentRaw : null;

    const chartData = monthlyVolatilityData.map((monthData) => {
      const stdSource = Number(monthData[factor.stdKey]);
      const meanSource = Number(monthData[factor.meanKey]);

      const meanRaw = Number.isFinite(meanSource) ? factor.transformMean(meanSource) : null;
      const stdRaw = Number.isFinite(stdSource) ? factor.transformStd(stdSource) : null;
      const mean = Number.isFinite(meanRaw) ? meanRaw : null;
      const std = Number.isFinite(stdRaw) ? stdRaw : null;

      const oneSigmaLower = (mean !== null && std !== null) ? mean - std : null;
      const oneSigmaUpper = (mean !== null && std !== null) ? mean + std : null;
      const twoSigmaLower = (mean !== null && std !== null) ? mean - (2 * std) : null;
      const twoSigmaUpper = (mean !== null && std !== null) ? mean + (2 * std) : null;

      return {
        ...monthData,
        mean,
        std,
        one_sigma_lower: oneSigmaLower,
        one_sigma_upper: oneSigmaUpper,
        two_sigma_lower: twoSigmaLower,
        two_sigma_upper: twoSigmaUpper,
        inner_band_base: oneSigmaLower,
        inner_band_range: (oneSigmaLower !== null && oneSigmaUpper !== null) ? oneSigmaUpper - oneSigmaLower : null,
        outer_low_band_base: twoSigmaLower,
        outer_low_band_range: (twoSigmaLower !== null && oneSigmaLower !== null) ? oneSigmaLower - twoSigmaLower : null,
        outer_high_band_base: oneSigmaUpper,
        outer_high_band_range: (oneSigmaUpper !== null && twoSigmaUpper !== null) ? twoSigmaUpper - oneSigmaUpper : null,
      };
    });

    const selectedMonthPoint = selectedMonthNumber !== null
      ? chartData.find((monthData) => monthData.month === selectedMonthNumber)
      : null;
    const minBandValue = chartData.reduce((minValue, monthData) => (
      monthData.two_sigma_lower !== null && monthData.two_sigma_lower < minValue ? monthData.two_sigma_lower : minValue
    ), Number.POSITIVE_INFINITY);
    const maxBandValue = chartData.reduce((maxValue, monthData) => (
      monthData.two_sigma_upper !== null && monthData.two_sigma_upper > maxValue ? monthData.two_sigma_upper : maxValue
    ), Number.NEGATIVE_INFINITY);

    const minWithCurrent = transformedCurrent !== null
      ? Math.min(minBandValue, transformedCurrent)
      : minBandValue;
    const maxWithCurrent = transformedCurrent !== null
      ? Math.max(maxBandValue, transformedCurrent)
      : maxBandValue;

    const safeMin = Number.isFinite(minWithCurrent) ? minWithCurrent : 0;
    const safeMax = Number.isFinite(maxWithCurrent) ? maxWithCurrent : 1;
    const spread = Math.max(safeMax - safeMin, 1);
    const padding = spread * 0.12;

    return {
      ...factor,
      chartData,
      markerValue: transformedCurrent,
      markerMonthLabel: selectedMonthPoint?.month_label ?? null,
      yDomainMin: safeMin - padding,
      yDomainMax: safeMax + padding,
    };
  });

  return (
    <Grid container spacing={3}>
      {monthlyProfile && (
        <Grid size={12}>
          <MonthlyProfileCard profile={monthlyProfile} />
        </Grid>
      )}

      {!monthlyProfile && !hasRiskData && (
        <Grid size={12}>
          <DataOnTheWay
            title="📈 Risk Scores Coming Soon!"
            message={daysOfData > 0
              ? `We're collecting historical risk scores for this route. Currently tracking ${daysOfData} day${daysOfData === 1 ? '' : 's'} - need at least ${MIN_DAYS_REQUIRED} days for trend analysis.`
              : "Risk score trends are still being collected for this route. Weather volatility analytics are available below."}
          />
        </Grid>
      )}

      {hasRiskData && (
        <>
          <Grid size={12}>
            <Card>
              <CardContent>
                <Typography variant="h6" gutterBottom fontWeight={600}>
                  📈 Risk Score History
                </Typography>
                <Typography variant="body2" color="text.secondary" paragraph>
                  Historical risk scores based on actual weather conditions. Data is collected daily and stored for up to 1 year.
                </Typography>
                <ResponsiveContainer width="100%" height={350}>
                  <AreaChart data={data.historical_predictions}>
                    <defs>
                      <linearGradient id="colorRisk" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="#2196f3" stopOpacity={0.8} />
                        <stop offset="95%" stopColor="#2196f3" stopOpacity={0.1} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" />
                    <XAxis
                      dataKey="date"
                      tickFormatter={(date) => formatDateForDisplay(date, 'M/d', String(date))}
                    />
                    <YAxis domain={[0, 100]} />
                    <Tooltip
                      labelFormatter={(date) => formatDateForDisplay(date, 'MMM d, yyyy', String(date))}
                      formatter={formatRiskTooltip}
                    />
                    <Area
                      type="monotone"
                      dataKey="risk_score"
                      stroke="#2196f3"
                      strokeWidth={2}
                      fillOpacity={1}
                      fill="url(#colorRisk)"
                      name="Risk Score"
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </CardContent>
            </Card>
          </Grid>

          <Grid size={{ xs: 12, md: 6 }}>
            <Card>
              <CardContent>
                <Typography variant="h6" gutterBottom fontWeight={600}>
                  📊 Summary Statistics
                </Typography>
                <Grid container spacing={2} sx={{ mt: 1 }}>
                  <Grid size={6}>
                    <Typography variant="body2" color="text.secondary">Average Risk</Typography>
                    <Typography variant="h5" fontWeight={600}>
                      {formatRiskScore(data.summary?.avg_risk)}
                    </Typography>
                  </Grid>
                  <Grid size={6}>
                    <Typography variant="body2" color="text.secondary">Peak Risk</Typography>
                    <Typography variant="h5" fontWeight={600}>
                      {formatRiskScore(data.summary?.max_risk)}
                    </Typography>
                  </Grid>
                  <Grid size={6}>
                    <Typography variant="body2" color="text.secondary">Minimum Risk</Typography>
                    <Typography variant="h5" fontWeight={600}>
                      {formatRiskScore(data.summary?.min_risk)}
                    </Typography>
                  </Grid>
                  <Grid size={6}>
                    <Typography variant="body2" color="text.secondary">Days Scored</Typography>
                    <Typography variant="h5" fontWeight={600}>
                      {daysOfData}
                    </Typography>
                  </Grid>
                </Grid>
              </CardContent>
            </Card>
          </Grid>

          <Grid size={{ xs: 12, md: 6 }}>
            <Card>
              <CardContent>
                <Typography variant="h6" gutterBottom fontWeight={600}>
                  📉 Trend Analysis
                </Typography>
                <Typography variant="body2" color="text.secondary" paragraph>
                  {data.trend?.direction === 'increasing' &&
                    '⚠️ Risk is trending upward (latest 7 scored days vs earliest 7 scored days).'}
                  {data.trend?.direction === 'decreasing' &&
                    '✅ Risk is trending downward (latest 7 scored days vs earliest 7 scored days).'}
                  {data.trend?.direction === 'stable' &&
                    '➡️ Risk is relatively stable (latest 7 scored days vs earliest 7 scored days).'}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  {data.trend?.description || 'Trend analysis not available.'}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
        </>
      )}

      {hasVolatilityData ? (
        <>
          <Grid size={12}>
            <Card>
              <CardContent>
                <Typography variant="h6" gutterBottom fontWeight={600}>
                  🌦️ Weather Volatility by Month
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Month-level volatility is grouped across years (e.g., all January observations combined). The solid line is the monthly mean; shaded bands show ±1σ (lighter) and ±2σ (darker) around that mean; the red marker/line shows selected-day conditions for {formatDateForDisplay(selectedDate, 'MMM d, yyyy', selectedDate)}.
                </Typography>
              </CardContent>
            </Card>
          </Grid>
          {factorCharts.map((factor) => (
            <Grid key={factor.stdKey} size={{ xs: 12, md: 4 }}>
              <Card>
                <CardContent>
                  <Typography variant="subtitle1" fontWeight={600} gutterBottom>
                    {factor.title}
                  </Typography>
                  <ResponsiveContainer width="100%" height={260}>
                    <ComposedChart data={factor.chartData}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis dataKey="month_label" />
                      <YAxis domain={[factor.yDomainMin, factor.yDomainMax]} />
                      <Tooltip
                        content={({ active, payload, label }) => {
                          if (!active || !payload || payload.length === 0) return null;
                          const point = payload[0].payload;

                          const formatMetric = (value) => (
                            Number.isFinite(value) ? `${Number(value).toFixed(2)} ${factor.unit}` : 'N/A'
                          );

                          return (
                            <Paper sx={{ p: 1.25, border: '1px solid', borderColor: 'divider' }}>
                              <Typography variant="caption" fontWeight={700} display="block">
                                {label}
                              </Typography>
                              <Typography variant="caption" display="block">
                                Mean: {formatMetric(point.mean)}
                              </Typography>
                              <Typography variant="caption" display="block">
                                Std Dev: {formatMetric(point.std)}
                              </Typography>
                              <Typography variant="caption" display="block">
                                Selected day: {formatMetric(factor.markerValue)}
                              </Typography>
                            </Paper>
                          );
                        }}
                      />
                      <Area
                        type="monotone"
                        dataKey="outer_low_band_base"
                        stackId="outerLowBand"
                        stroke="none"
                        fill="transparent"
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Area
                        type="monotone"
                        dataKey="outer_low_band_range"
                        stackId="outerLowBand"
                        stroke="none"
                        fill={factor.color}
                        fillOpacity={0.26}
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Area
                        type="monotone"
                        dataKey="inner_band_base"
                        stackId="innerBand"
                        stroke="none"
                        fill="transparent"
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Area
                        type="monotone"
                        dataKey="inner_band_range"
                        stackId="innerBand"
                        stroke="none"
                        fill={factor.color}
                        fillOpacity={0.14}
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Area
                        type="monotone"
                        dataKey="outer_high_band_base"
                        stackId="outerHighBand"
                        stroke="none"
                        fill="transparent"
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Area
                        type="monotone"
                        dataKey="outer_high_band_range"
                        stackId="outerHighBand"
                        stroke="none"
                        fill={factor.color}
                        fillOpacity={0.26}
                        isAnimationActive={false}
                        connectNulls
                      />
                      <Line
                        type="monotone"
                        dataKey="mean"
                        name="mean"
                        stroke={factor.color}
                        strokeWidth={3}
                        dot={{ r: 2, fill: factor.color, stroke: factor.color }}
                        activeDot={{ r: 5 }}
                        connectNulls
                      />
                      {typeof factor.markerValue === 'number' && (
                        <ReferenceLine
                          y={factor.markerValue}
                          stroke="#d32f2f"
                          strokeDasharray="5 5"
                          label={{
                            value: `Current ${factor.markerValue.toFixed(2)} ${factor.unit}`,
                            fill: '#d32f2f',
                            position: 'insideTopRight',
                          }}
                        />
                      )}
                      {typeof factor.markerValue === 'number' && factor.markerMonthLabel && (
                        <ReferenceDot
                          x={factor.markerMonthLabel}
                          y={factor.markerValue}
                          r={6}
                          fill="#d32f2f"
                          stroke="#ffffff"
                          strokeWidth={2}
                        />
                      )}
                    </ComposedChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>
            </Grid>
          ))}
        </>
      ) : (
        <Grid size={12}>
          <Alert severity="info">
            <Typography variant="body2" fontWeight={600}>
              Historical weather data unavailable right now.
            </Typography>
            <Typography variant="body2">
              {weatherVolatility?.message || 'Weather volatility analytics could not be loaded for this route and date.'}
            </Typography>
          </Alert>
        </Grid>
      )}
    </Grid>
  );
}

function TimeOfDayTab({ data, loading, routeData: _routeData, selectedDate }) {
  if (loading) {
    return <LoadingState message="Analyzing hourly conditions..." />;
  }

  // Handle error responses from API
  if (data?.error) {
    return (
      <Alert severity="warning">
        <Typography variant="body2" fontWeight={600} sx={{ color: 'text.primary' }}>Unable to load hourly analysis</Typography>
        <Typography variant="body2" sx={{ color: 'text.primary' }}>{data.error}</Typography>
      </Alert>
    );
  }

  if (!data || !data.hourly_data) {
    return (
      <Alert severity="info">
        <Typography variant="body2" fontWeight={600} sx={{ color: 'text.primary' }}>Time-of-day analysis not available</Typography>
        <Typography variant="body2" sx={{ color: 'text.primary' }}>
          Hourly weather data could not be fetched. This feature requires the Open-Meteo API
          to return forecast data for the selected date ({selectedDate}).
          Try selecting a date within the next 3 days.
        </Typography>
      </Alert>
    );
  }

  // Stored-score API: no hourly number yet (risk: null with a note). Older responses carry
  // risk_score per hour. Either way a missing hour is an em-dash, never 0.
  const riskNote = data.risk_note ?? data.hourly_data.find((h) => h?.risk_note)?.risk_note ?? null;
  const hasHourlyScores = data.hourly_data.some((h) => isRiskScore(h?.risk_score));

  return (
    <Grid container spacing={3}>
      <Grid size={12}>
        <Card elevation={3}>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              ⏰ Hourly Risk Score Analysis for {formatDateForDisplay(selectedDate, 'MMM d, yyyy', selectedDate)}
            </Typography>
            <Typography variant="body2" color="text.secondary" paragraph>
              Find the optimal climbing window by analyzing how conditions vary throughout the day.
            </Typography>
          </CardContent>
        </Card>
      </Grid>

      {isInsufficientData(data) && (
        <Grid size={12}>
          <Alert severity="info">{INSUFFICIENT_DATA_MESSAGE}</Alert>
        </Grid>
      )}

      {riskNote && (
        <Grid size={12}>
          <Alert severity="info">{riskNote}</Alert>
        </Grid>
      )}

      {/* Best Climbing Window */}
      {data.best_window && (
        <Grid size={12}>
          <Card elevation={4} sx={{ bgcolor: 'success.50', borderLeft: 4, borderColor: 'success.main' }}>
            <CardContent>
              <Typography variant="h6" gutterBottom fontWeight={600} color="success.dark">
                ✅ Best Climbing Window
              </Typography>
              <Grid container spacing={2} sx={{ mt: 1 }}>
                <Grid size={{ xs: 12, md: 3 }}>
                  <Typography variant="body2" color="text.secondary">Time Window</Typography>
                  <Typography variant="h5" fontWeight={600}>
                    {String(data.best_window.start_hour).padStart(2, '0')}:00 - {String(data.best_window.end_hour).padStart(2, '0')}:00
                  </Typography>
                </Grid>
                <Grid size={{ xs: 12, md: 3 }}>
                  <Typography variant="body2" color="text.secondary">Duration</Typography>
                  <Typography variant="h5" fontWeight={600}>
                    {data.best_window.duration_hours} hours
                  </Typography>
                </Grid>
                <Grid size={{ xs: 12, md: 3 }}>
                  <Typography variant="body2" color="text.secondary">Avg Risk</Typography>
                  <Typography variant="h5" fontWeight={600}>
                    {formatRiskScore(data.best_window.avg_risk)}
                  </Typography>
                </Grid>
                <Grid size={{ xs: 12, md: 3 }}>
                  <Typography variant="body2" color="text.secondary">Conditions</Typography>
                  <Typography variant="body1" fontWeight={500}>
                    {data.best_window.conditions}
                  </Typography>
                </Grid>
              </Grid>
            </CardContent>
          </Card>
        </Grid>
      )}

      {/* Hourly Risk Chart */}
      {hasHourlyScores && (
        <Grid size={12}>
          <Card>
            <CardContent>
              <Typography variant="h6" gutterBottom fontWeight={600}>
                📊 Hourly Risk Score Trend
              </Typography>
              <ResponsiveContainer width="100%" height={300}>
                <LineChart data={data.hourly_data}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis
                    dataKey="hour"
                    tickFormatter={(hour) => `${String(hour).padStart(2, '0')}:00`}
                  />
                  <YAxis domain={[0, 100]} />
                  <Tooltip
                    labelFormatter={(hour) => `${String(hour).padStart(2, '0')}:00`}
                    formatter={formatRiskTooltip}
                  />
                  <Legend />
                  <Line
                    type="monotone"
                    dataKey="risk_score"
                    stroke="#1976d2"
                    strokeWidth={2}
                    name="Risk Score"
                    dot={{ r: 4 }}
                  />
                </LineChart>
              </ResponsiveContainer>
            </CardContent>
          </Card>
        </Grid>
      )}

      {/* Hourly Conditions */}
      <Grid size={12}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              🌡️ Hourly Conditions Detail
            </Typography>
            <Box sx={{ maxHeight: 400, overflow: 'auto' }}>
              <Grid container spacing={1}>
                {data.hourly_data.map((hour, idx) => (
                  <Grid size={{ xs: 12, sm: 6, md: 4 }} key={idx}>
                    <Paper
                      sx={{
                        p: 1.5,
                        bgcolor: hour.is_climbable ? '#e8f5e9' : '#f5f5f5',
                        border: 1,
                        borderColor: hour.is_climbable ? '#4caf50' : '#bdbdbd',
                      }}
                    >
                      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 0.5 }}>
                        <Typography variant="subtitle2" fontWeight={600} sx={{ color: '#212121' }}>
                          {String(hour.hour).padStart(2, '0')}:00
                        </Typography>
                        <Chip
                          label={
                            isInsufficientData(hour)
                              ? INSUFFICIENT_DATA_LABEL
                              : isRiskScore(hour.risk_score) ? hour.risk_score.toFixed(1) : '—'
                          }
                          title={hour.risk_note ?? undefined}
                          size="small"
                          sx={{
                            ...riskChipStyle(hour),
                            fontWeight: 600,
                          }}
                        />
                      </Box>
                      <Typography variant="caption" display="block" sx={{ color: '#424242' }}>
                        {hour.conditions_summary}
                      </Typography>
                      <Typography variant="caption" display="block" sx={{ mt: 0.5, color: '#212121' }}>
                        🌡️ {celsiusToFahrenheit(hour.temperature) !== null ? `${celsiusToFahrenheit(hour.temperature)}°F` : 'N/A'} | 💨 {hour.wind_speed} m/s | 🌧️ {hour.precipitation !== null && hour.precipitation !== undefined ? hour.precipitation : 0} mm
                      </Typography>
                    </Paper>
                  </Grid>
                ))}
              </Grid>
            </Box>
          </CardContent>
        </Card>
      </Grid>

      {/* All Climbing Windows */}
      {data.climbing_windows && data.climbing_windows.length > 0 && (
        <Grid size={12}>
          <Card>
            <CardContent>
              <Typography variant="h6" gutterBottom fontWeight={600}>
                🪟 All Suitable Climbing Windows
              </Typography>
              <List>
                {data.climbing_windows.map((window, idx) => (
                  <React.Fragment key={idx}>
                    <ListItem>
                      <ListItemText
                        primary={
                          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                            <Typography variant="body1" fontWeight={600}>
                              {String(window.start_hour).padStart(2, '0')}:00 - {String(window.end_hour).padStart(2, '0')}:00
                            </Typography>
                            <Chip
                              label={formatRiskScore(window.avg_risk)}
                              size="small"
                              sx={{
                                ...riskChipStyle({ risk_score: window.avg_risk }),
                                fontWeight: 600,
                              }}
                            />
                          </Box>
                        }
                        secondary={`${window.duration_hours} hours • ${window.conditions}`}
                      />
                    </ListItem>
                    {idx < data.climbing_windows.length - 1 && <Divider />}
                  </React.Fragment>
                ))}
              </List>
            </CardContent>
          </Card>
        </Grid>
      )}
    </Grid>
  );
}

const ASCENT_BAR_FILL = '#1976d2';
const ACCIDENT_BAR_FILL = '#616161';

function AscentsTab({ data, loading, routeData }) {
  if (loading) {
    return <LoadingState message="Loading ascent analytics..." />;
  }

  // Handle error responses
  if (data?.error) {
    return (
      <Alert severity="warning">
        <Typography variant="body2" fontWeight={600}>
          Unable to load ascent data
        </Typography>
        <Typography variant="body2">{data.error}</Typography>
      </Alert>
    );
  }

  // Handle boulder routes (excluded from analytics)
  if (data?.excluded_reason) {
    return (
      <Alert severity="warning">
        <Typography variant="body2" fontWeight={600}>
          Analytics Not Available
        </Typography>
        <Typography variant="body2">
          {data.excluded_reason}. Boulder problems have different risk characteristics
          than roped climbing routes.
        </Typography>
      </Alert>
    );
  }

  const noAscents = !data || data.has_data === false || data.total_ascents === 0;
  const hasAccidents = Number.isInteger(data?.total_accidents) && data.total_accidents > 0;

  if (noAscents && !hasAccidents) {
    return (
      <DataOnTheWay
        title="Ascent Data on its way!"
        message={data?.message || "We're collecting Mountain Project logged ascents for this route."}
      />
    );
  }

  const dataSpans = formatDataSpans(
    data.accident_years, data.ascent_years, data.undated_accidents, data.undated_ascents,
  );

  if (noAscents) {
    return (
      <Card elevation={3}>
        <CardContent>
          <Typography variant="h6" gutterBottom fontWeight={600}>
            🧗 Ascent Analytics for {formatRouteNameWithType(routeData.name, routeData.type)}
          </Typography>
          <Typography variant="body1" fontWeight={600}>
            {formatAccidentsWithoutAscents(data.total_accidents)}
          </Typography>
          <Typography variant="body2" color="text.secondary" paragraph>
            {LOGGED_ASCENTS_NOTE}
          </Typography>
          {dataSpans && (
            <Typography variant="body2" color="text.secondary">
              {dataSpans}
            </Typography>
          )}
        </CardContent>
      </Card>
    );
  }

  const undatedAscents = formatUndated(data.undated_ascents);
  const undatedAccidents = formatUndated(data.undated_accidents);

  return (
    <Grid container spacing={3}>
      {/* Summary Cards */}
      <Grid size={12}>
        <Card elevation={3}>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              🧗 Ascent Analytics for {formatRouteNameWithType(routeData.name, routeData.type)}
            </Typography>
            <Typography variant="body1" fontWeight={600}>
              {formatAccidentAscentCounts(data.total_accidents, data.total_ascents)}
            </Typography>
            <Typography variant="body2" color="text.secondary" paragraph>
              {LOGGED_ASCENTS_NOTE}
            </Typography>
            {dataSpans && (
              <Typography variant="body2" color="text.secondary" paragraph>
                {dataSpans}
              </Typography>
            )}
            <Grid container spacing={3} sx={{ mt: 1 }}>
              <Grid size={{ xs: 12, sm: 4 }}>
                <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                  <Typography variant="body2" color="text.secondary">Logged Ascents</Typography>
                  <Typography variant="h4" fontWeight={700}>
                    {formatCount(data.total_ascents)}
                  </Typography>
                </Paper>
              </Grid>
              <Grid size={{ xs: 12, sm: 4 }}>
                <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                  <Typography variant="body2" color="text.secondary">Accidents</Typography>
                  <Typography variant="h4" fontWeight={700}>
                    {formatCount(data.total_accidents)}
                  </Typography>
                </Paper>
              </Grid>
              <Grid size={{ xs: 12, sm: 4 }}>
                <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                  <Typography variant="body2" color="text.secondary">Most Logged Ascents</Typography>
                  <Typography variant="h4" fontWeight={700}>
                    {data.peak_month || 'N/A'}
                  </Typography>
                </Paper>
              </Grid>
            </Grid>
          </CardContent>
        </Card>
      </Grid>

      {/* Seasonality Line + Scatter */}
      <Grid size={12}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              🌤️ Logged Ascents by Season (12 months)
            </Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              Shows when this route gets logged the most. Dots show monthly logged ascents; line connects the seasonal trend.
            </Typography>
            <ResponsiveContainer width="100%" height={260}>
              <ComposedChart data={data.monthly_stats}>
                <CartesianGrid strokeDasharray="3 3" />
                <XAxis dataKey="month" />
                <YAxis />
                <Tooltip />
                <Line type="monotone" dataKey="ascent_count" stroke="#1976d2" strokeWidth={3} dot={false} />
                <Scatter dataKey="ascent_count" fill="#ff9800" name="Logged ascents" />
              </ComposedChart>
            </ResponsiveContainer>
          </CardContent>
        </Card>
      </Grid>

      {/* Separate charts on their own axes, in neutral colours: a shared chart with red
          accident bars on an independently scaled axis read as a rate or a danger level. */}
      {[
        { key: 'ascent_count', title: 'Logged ascents by month', axis: 'Logged ascents', fill: ASCENT_BAR_FILL, undated: undatedAscents },
        { key: 'accident_count', title: 'Accidents by month', axis: 'Accidents', fill: ACCIDENT_BAR_FILL, undated: undatedAccidents },
      ].map((chart) => (
        <Grid size={{ xs: 12, md: 6 }} key={chart.key}>
          <Card>
            <CardContent>
              <Typography variant="h6" gutterBottom fontWeight={600}>
                {chart.title}{chart.undated && ` ${chart.undated}`}
              </Typography>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={data.monthly_stats}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="month" />
                  <YAxis
                    allowDecimals={false}
                    label={{ value: chart.axis, angle: -90, position: 'insideLeft' }}
                  />
                  <Tooltip />
                  <Bar dataKey={chart.key} fill={chart.fill} name={chart.axis} radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </CardContent>
          </Card>
        </Grid>
      ))}

      <Grid size={12}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom fontWeight={600}>
              Counts by Month
            </Typography>
            {(undatedAccidents || undatedAscents) && (
              <Typography variant="body2" color="text.secondary">
                Not in any month: {[
                  undatedAccidents && `accidents ${undatedAccidents}`,
                  undatedAscents && `logged ascents ${undatedAscents}`,
                ].filter(Boolean).join(', ')}.
              </Typography>
            )}
            <Box sx={{ maxHeight: 400, overflow: 'auto' }}>
              <List dense>
                {data.monthly_stats?.map((month, idx) => (
                  <React.Fragment key={idx}>
                    <ListItem>
                      <ListItemText
                        primary={
                          <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 1 }}>
                            <Typography variant="body1" fontWeight={600}>
                              {month.month}
                            </Typography>
                            <Chip
                              label={formatAccidentAscentCounts(month.accident_count, month.ascent_count)}
                              size="small"
                              variant="outlined"
                            />
                          </Box>
                        }
                      />
                    </ListItem>
                    {idx < 11 && <Divider />}
                  </React.Fragment>
                ))}
              </List>
            </Box>
          </CardContent>
        </Card>
      </Grid>

    </Grid>
  );
}
