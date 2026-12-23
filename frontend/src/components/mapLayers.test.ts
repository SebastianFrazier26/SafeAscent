import { describe, expect, it } from 'vitest';
import {
  CLUSTER_INTERACTIVE_LAYER_IDS,
  CLUSTER_VIEW_LAYERS,
  HATCH_IMAGE_ID,
  RISK_INTERACTIVE_LAYER_IDS,
  RISK_VIEW_LAYERS,
} from './mapLayers';
import { RISK_BAND_THRESHOLDS } from '../utils/riskUtils';

const ids = (layers: { id?: string }[]) => layers.map((l) => l.id);

describe('map layer specs', () => {
  it.each([
    ['cluster', CLUSTER_VIEW_LAYERS, CLUSTER_INTERACTIVE_LAYER_IDS],
    ['risk', RISK_VIEW_LAYERS, RISK_INTERACTIVE_LAYER_IDS],
  ])('%s view: unique ids, every clickable id is a layer of that view', (_view, layers, interactive) => {
    expect(new Set(ids(layers)).size).toBe(layers.length);
    for (const id of interactive) expect(ids(layers)).toContain(id);
  });

  it('draws every layer from the routes source', () => {
    for (const layer of [...CLUSTER_VIEW_LAYERS, ...RISK_VIEW_LAYERS]) expect(layer.source).toBe('routes');
  });

  it('hatches with the registered image in both views', () => {
    const hatch = [...CLUSTER_VIEW_LAYERS, ...RISK_VIEW_LAYERS].filter(
      (l) => l.type === 'symbol' && l.layout && 'icon-image' in l.layout,
    );
    expect(hatch.map((l) => (l.layout as Record<string, unknown>)['icon-image'])).toEqual([HATCH_IMAGE_ID, HATCH_IMAGE_ID]);
  });

  it('builds the band heatmap filters from the shared thresholds, overlapping by 2', () => {
    const [low, moderate, high] = RISK_BAND_THRESHOLDS;
    const filter = (id: string) => JSON.stringify(RISK_VIEW_LAYERS.find((l) => l.id === id)?.filter);
    expect(filter('risk-low')).toContain(`${low + 2}`);
    expect(filter('risk-moderate')).toContain(`${low - 2}`);
    expect(filter('risk-moderate')).toContain(`${moderate + 2}`);
    expect(filter('risk-elevated')).toContain(`${high + 2}`);
    expect(filter('risk-high')).toContain(`${high - 2}`);
  });
});
