import type { Expression } from 'mapbox-gl';
import type { LayerProps } from 'react-map-gl';
import {
  NO_RISK_HEX,
  NO_RISK_TEXT_HEX,
  RISK_BAND_THRESHOLDS,
  RISK_COLOR_HEX,
  RISK_TEXT_ON_HEX,
  MARKER_OUTLINE_HEX,
  hatchImage,
} from '../utils/riskUtils';
import { hexToRgba, mixHex } from '../utils/color';
import { clusterColorExpression } from '../utils/clusterColor';

// Layer specs live at module scope so every MapView render hands react-map-gl the same
// objects: it deep-diffs paint/layout on each render, and fresh literals made that diff
// (and any resulting setPaintProperty calls) run on every hover and state change.

const [RISK_LOW_MAX, RISK_MODERATE_MAX, RISK_HIGH_MAX] = RISK_BAND_THRESHOLDS;
// Heatmap layers overlap by this many points either side of each band edge so adjacent
// colours blend. It is a rendering overlap only; markers/clusters/legend use exact edges.
const HEATMAP_BLEND = 2;
// 'gray' is insufficient evidence only. An unavailable route (color_code null) falls through
// to the match default: an empty white ring, never gray and never a band colour.
const ROUTE_COLOR_MATCH_ARMS = [...Object.entries(RISK_COLOR_HEX).flat(), 'gray', NO_RISK_HEX];
const UNAVAILABLE_FILL = 'rgba(0, 0, 0, 0)';
// An unfilled cluster's count sits on the map itself, so it takes the route-label colour.
const CLUSTER_RING_TEXT_HEX = '#2c3e50';
const ROUTE_LABEL_HEX = '#2c3e50';
const LABEL_FONT = ['DIN Offc Pro Medium', 'Arial Unicode MS Bold'];
export const HEATMAP_MIN_ZOOM = 6;
const ROUTE_LABEL_MIN_ZOOM = 11;

export const HATCH_IMAGE_ID = 'risk-hatch';
// Drawn at 2x so its 24px image covers the 12px cluster-view marker at icon-size 1.
export const HATCH_PIXEL_RATIO = 2;
export const HATCH_IMAGE = hatchImage(24);
const HATCH_FILTER: Expression = ['==', ['get', 'hatch'], true];

const ROUTE_COLOR: Expression = ['match', ['get', 'color_code'], ...ROUTE_COLOR_MATCH_ARMS, UNAVAILABLE_FILL];

// Heatmap ramps come from the band palette so the heatmap cannot drift from the markers.
// Edges and peaks lean toward the neighbouring band's hue so overlapping layers blend.
const BLACK = '#000000';
const heatRamp = (stops: [number, string, number][]): Expression => [
  'interpolate', ['linear'], ['heatmap-density'],
  ...stops.flatMap(([density, hex, alpha]) => [density, hexToRgba(hex, alpha)]),
];
const HEATMAP_COLOR = {
  base: heatRamp([
    [0, BLACK, 0],
    [0.05, NO_RISK_HEX, 0.25],
    [0.3, NO_RISK_HEX, 0.35],
    [1, NO_RISK_HEX, 0.4],
  ]),
  low: heatRamp([
    [0, RISK_COLOR_HEX.green, 0],
    [0.05, RISK_COLOR_HEX.green, 0.4],
    [0.2, RISK_COLOR_HEX.green, 0.6],
    [0.5, RISK_COLOR_HEX.green, 0.7],
    [1, mixHex(RISK_COLOR_HEX.green, RISK_COLOR_HEX.yellow, 0.4), 0.75],
  ]),
  moderate: heatRamp([
    [0, RISK_COLOR_HEX.yellow, 0],
    [0.05, mixHex(RISK_COLOR_HEX.yellow, RISK_COLOR_HEX.green, 0.25), 0.4],
    [0.2, RISK_COLOR_HEX.yellow, 0.65],
    [0.5, RISK_COLOR_HEX.yellow, 0.8],
    [1, mixHex(RISK_COLOR_HEX.yellow, RISK_COLOR_HEX.orange, 0.5), 0.85],
  ]),
  elevated: heatRamp([
    [0, RISK_COLOR_HEX.orange, 0],
    [0.05, mixHex(RISK_COLOR_HEX.orange, RISK_COLOR_HEX.yellow, 0.3), 0.5],
    [0.2, RISK_COLOR_HEX.orange, 0.7],
    [0.5, RISK_COLOR_HEX.orange, 0.85],
    [1, mixHex(RISK_COLOR_HEX.orange, RISK_COLOR_HEX.red, 0.7), 0.9],
  ]),
  high: heatRamp([
    [0, RISK_COLOR_HEX.red, 0],
    [0.05, mixHex(RISK_COLOR_HEX.red, RISK_COLOR_HEX.orange, 0.3), 0.55],
    [0.2, RISK_COLOR_HEX.red, 0.75],
    [0.5, RISK_COLOR_HEX.red, 0.9],
    [1, mixHex(RISK_COLOR_HEX.red, BLACK, 0.25), 0.95],
  ]),
};

const HEATMAP_RADIUS: Expression = [
  'interpolate', ['exponential', 1.5], ['zoom'],
  0, 25, 4, 40, 6, 55, 8, 70, 10, 55, 12, 40, 14, 25, 16, 12,
];
const BAND_HEATMAP_INTENSITY: Expression = ['interpolate', ['linear'], ['zoom'], 0, 1.0, 6, 1.2, 10, 1.4];
const BAND_HEATMAP_OPACITY: Expression = [
  'interpolate', ['linear'], ['zoom'],
  0, 0.8, 8, 0.85, 12, 0.75, 14, 0.6, 16, 0.3,
];

const bandHeatmap = (id: string, filter: Expression, color: Expression): LayerProps => ({
  id,
  type: 'heatmap',
  source: 'routes',
  filter,
  paint: {
    'heatmap-weight': 1,
    'heatmap-radius': HEATMAP_RADIUS,
    'heatmap-intensity': BAND_HEATMAP_INTENSITY,
    'heatmap-color': color,
    'heatmap-opacity': BAND_HEATMAP_OPACITY,
  },
});

const ROUTE_LABEL_PAINT = {
  'text-color': ROUTE_LABEL_HEX,
  'text-halo-color': '#ffffff',
  'text-halo-width': 2,
  'text-halo-blur': 1,
};

export const CLUSTER_SOURCE_OPTIONS = {
  cluster: true,
  clusterMaxZoom: 16,
  clusterRadius: 30,
  clusterProperties: {
    risk_score_sum: ['+', ['coalesce', ['get', 'risk_score'], 0]],
    // Unscored routes must not count toward the average, or they drag it greener.
    risk_score_count: ['+', ['case', ['==', ['typeof', ['get', 'risk_score']], 'number'], 1, 0]],
    insufficient_count: ['+', ['case', ['==', ['get', 'data_status'], 'insufficient_data'], 1, 0]],
  },
} as const;

export const CLUSTER_VIEW_LAYERS: LayerProps[] = [
  // Scored average when half are scored, else gray or the unavailable ring.
  {
    id: 'clusters',
    type: 'circle',
    source: 'routes',
    filter: ['has', 'point_count'],
    paint: {
      'circle-color': clusterColorExpression(RISK_COLOR_HEX, NO_RISK_HEX, UNAVAILABLE_FILL) as Expression,
      'circle-radius': ['step', ['get', 'point_count'], 15, 100, 22, 750, 30],
      'circle-stroke-width': 1.5,
      'circle-stroke-color': MARKER_OUTLINE_HEX,
    },
  },
  {
    id: 'cluster-count',
    type: 'symbol',
    source: 'routes',
    filter: ['has', 'point_count'],
    layout: {
      'text-field': ['get', 'point_count_abbreviated'],
      'text-font': LABEL_FONT,
      'text-size': 14,
    },
    paint: {
      'text-color': clusterColorExpression(RISK_TEXT_ON_HEX, NO_RISK_TEXT_HEX, CLUSTER_RING_TEXT_HEX) as Expression,
    },
  },
  {
    id: 'unclustered-point',
    type: 'circle',
    source: 'routes',
    filter: ['!', ['has', 'point_count']],
    paint: {
      'circle-color': ROUTE_COLOR,
      'circle-radius': 6,
      'circle-stroke-width': 1.5,
      'circle-stroke-color': MARKER_OUTLINE_HEX,
    },
  },
  {
    id: 'unclustered-hatch',
    type: 'symbol',
    source: 'routes',
    filter: ['all', ['!', ['has', 'point_count']], HATCH_FILTER],
    layout: {
      'icon-image': HATCH_IMAGE_ID,
      'icon-allow-overlap': true,
      'icon-ignore-placement': true,
    },
  },
  {
    id: 'route-labels',
    type: 'symbol',
    source: 'routes',
    filter: ['!', ['has', 'point_count']],
    minzoom: ROUTE_LABEL_MIN_ZOOM,
    layout: {
      'text-field': ['get', 'name'],
      'text-font': LABEL_FONT,
      'text-size': 11,
      'text-variable-anchor': ['top', 'bottom', 'left', 'right', 'top-left', 'top-right', 'bottom-left', 'bottom-right'],
      'text-radial-offset': 1.2,
      'text-justify': 'auto',
      'text-max-width': 10,
      'text-allow-overlap': false,
      'text-optional': true,
    },
    paint: ROUTE_LABEL_PAINT,
  },
];

// One heatmap per band, higher bands drawn later so they sit on top. The gray base covers
// every route, so an area with no gray has no climbing data rather than low risk.
export const RISK_VIEW_LAYERS: LayerProps[] = [
  {
    id: 'climbing-coverage-base',
    type: 'heatmap',
    source: 'routes',
    paint: {
      'heatmap-weight': 1,
      'heatmap-radius': HEATMAP_RADIUS,
      'heatmap-intensity': 1.0,
      'heatmap-color': HEATMAP_COLOR.base,
      'heatmap-opacity': 0.7,
    },
  },
  bandHeatmap(
    'risk-low',
    ['all', ['has', 'risk_score'], ['<', ['get', 'risk_score'], RISK_LOW_MAX + HEATMAP_BLEND]],
    HEATMAP_COLOR.low,
  ),
  bandHeatmap(
    'risk-moderate',
    ['all', ['>=', ['get', 'risk_score'], RISK_LOW_MAX - HEATMAP_BLEND], ['<', ['get', 'risk_score'], RISK_MODERATE_MAX + HEATMAP_BLEND]],
    HEATMAP_COLOR.moderate,
  ),
  bandHeatmap(
    'risk-elevated',
    ['all', ['>=', ['get', 'risk_score'], RISK_MODERATE_MAX - HEATMAP_BLEND], ['<', ['get', 'risk_score'], RISK_HIGH_MAX + HEATMAP_BLEND]],
    HEATMAP_COLOR.elevated,
  ),
  bandHeatmap('risk-high', ['>=', ['get', 'risk_score'], RISK_HIGH_MAX - HEATMAP_BLEND], HEATMAP_COLOR.high),
  // Individual dots only past HEATMAP_MIN_ZOOM: ~160K of them would swamp a wide view.
  {
    id: 'individual-routes',
    type: 'circle',
    source: 'routes',
    minzoom: HEATMAP_MIN_ZOOM,
    paint: {
      'circle-color': ROUTE_COLOR,
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 0, 1, 6, 2, 8, 3, 12, 5, 16, 7],
      'circle-stroke-width': 1,
      'circle-stroke-color': MARKER_OUTLINE_HEX,
    },
  },
  {
    id: 'individual-hatch',
    type: 'symbol',
    source: 'routes',
    minzoom: HEATMAP_MIN_ZOOM,
    filter: HATCH_FILTER,
    layout: {
      'icon-image': HATCH_IMAGE_ID,
      'icon-allow-overlap': true,
      'icon-ignore-placement': true,
      // Tracks the circle radius above (radius / 6, the cluster-view radius).
      'icon-size': ['interpolate', ['linear'], ['zoom'], 0, 1 / 6, 6, 2 / 6, 8, 3 / 6, 12, 5 / 6, 16, 7 / 6],
    },
  },
  {
    id: 'route-labels',
    type: 'symbol',
    source: 'routes',
    minzoom: ROUTE_LABEL_MIN_ZOOM,
    layout: {
      'text-field': ['get', 'name'],
      'text-font': LABEL_FONT,
      'text-size': 10,
      'text-variable-anchor': ['top', 'bottom', 'left', 'right'],
      'text-radial-offset': 1.0,
      'text-justify': 'auto',
      'text-max-width': 10,
      'text-allow-overlap': false,
      'text-optional': true,
    },
    paint: ROUTE_LABEL_PAINT,
  },
];

export const CLUSTER_INTERACTIVE_LAYER_IDS = ['unclustered-point', 'clusters'];
export const RISK_INTERACTIVE_LAYER_IDS = ['individual-routes'];
