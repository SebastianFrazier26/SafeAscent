/**
 * Map legend: one swatch per risk band, the low-confidence hatch, the no-evidence gray and
 * the unavailable ring, all from the shared palette in riskUtils.
 */
import { useId, useState } from 'react';
import { Box, ButtonBase, Collapse, Divider, Paper, Typography } from '@mui/material';
import { ExpandLess, ExpandMore } from '@mui/icons-material';
import { LEGEND_PANEL_BG, LEGEND_SWATCHES, legendSwatchBorder } from '../utils/riskUtils';
import RiskSwatch from './RiskSwatch';
import HowScoresWork from './HowScoresWork';

// Positioned by its parent (MapView's bottom-left stack), not absolutely, so the loading
// indicator can sit beside it instead of underneath. Starts collapsed on phones, where the
// open legend covered most of the map.
export default function RiskLegend({ defaultExpanded = true }) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const bodyId = useId();
  return (
    <Paper
      elevation={3}
      component="section"
      aria-label="Relative risk legend"
      sx={{
        p: expanded ? 2 : 1,
        maxWidth: { xs: 'calc(100vw - 32px)', sm: 280 },
        maxHeight: '100%',
        overflowY: 'auto',
        bgcolor: LEGEND_PANEL_BG,
        // MUI's dark-mode elevation overlay would lighten the panel away from the colour
        // the swatch-border contrast is computed against.
        backgroundImage: 'none',
        borderRadius: 2,
      }}
    >
      <ButtonBase
        onClick={() => setExpanded((v) => !v)}
        aria-expanded={expanded}
        aria-controls={bodyId}
        sx={{ width: '100%', justifyContent: 'space-between', gap: 1, borderRadius: 1, px: 0.5 }}
      >
        <Typography variant="subtitle2" component="span" fontWeight={600}>
          Relative Risk Legend
        </Typography>
        {expanded ? <ExpandLess fontSize="small" /> : <ExpandMore fontSize="small" />}
      </ButtonBase>

      <Collapse in={expanded} id={bodyId}>
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1, mt: 1.5 }}>
          {LEGEND_SWATCHES.map(({ label, caption, fill, hatch }) => (
            <Box key={label} sx={{ display: 'flex', alignItems: 'center', gap: 1.5 }}>
              <RiskSwatch
                testId={`legend-swatch-${label}`}
                fill={fill}
                hatch={hatch}
                size={24}
                borderColor={legendSwatchBorder(fill, LEGEND_PANEL_BG)}
              />
              <Box>
                <Typography variant="body2" fontWeight={500}>
                  {label}
                </Typography>
                <Typography variant="caption" color="text.secondary">
                  {caption}
                </Typography>
              </Box>
            </Box>
          ))}
        </Box>

        <Divider sx={{ my: 1.5 }} />

        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
          💡 <strong>Heatmap:</strong> Regional risk coverage across entire map
        </Typography>
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
          📍 <strong>Markers:</strong> Individual routes • Clusters show the average when at least half their routes have a score; otherwise gray if most of the rest lack evidence, or an empty ring if most are unavailable • Hatched: low confidence
        </Typography>
        <HowScoresWork />
      </Collapse>
    </Paper>
  );
}
