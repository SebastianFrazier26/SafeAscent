import { describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { render, screen } from '../test/utils';
import HowScoresWork from './HowScoresWork';
import { BAND_COMPARISON, LEGEND_SWATCHES, getRiskDescription } from '../utils/riskUtils';

// Owner ruling 2026-12-22: comparisons, never instructions. Time-neutral until daily scores ship.
const ADVICE = /caution|reconsider|advise|postpon|recommend|avoid|should|dangerous conditions|\bsafe\b/i;

describe('neutral risk wording', () => {
  it('describes every band as a comparison with similar routes', () => {
    for (const score of [10, 30, 60, 90]) {
      const text = getRiskDescription(score);
      expect(text).not.toMatch(ADVICE);
      expect(text).toMatch(/for this type - relative to reported incidents on similar routes$/);
    }
    for (const { label, caption } of LEGEND_SWATCHES) expect(`${label} ${caption}`).not.toMatch(ADVICE);
    expect(Object.values(BAND_COMPARISON)).toEqual([
      'Lower than typical for this type',
      'Around typical for this type',
      'Above typical for this type',
      'Among the highest for this type',
    ]);
  });
});

describe('HowScoresWork', () => {
  it('opens a time-neutral dialog that says the score is not safety advice', async () => {
    render(<HowScoresWork />);
    await userEvent.click(screen.getByRole('button', { name: 'How scores work' }));
    const dialog = screen.getByRole('dialog', { name: 'How scores work' });
    expect(dialog).toHaveTextContent(/relative, not absolute/);
    expect(dialog).toHaveTextContent(/not safety advice/);
    expect(dialog).toHaveTextContent(/Climbing is dangerous/);
    expect(dialog.textContent).not.toMatch(/\b(day|days|daily|month|months|monthly)\b/i);
    await userEvent.click(screen.getByRole('button', { name: 'Close' }));
  });
});
