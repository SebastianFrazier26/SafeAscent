import { describe, expect, it } from 'vitest';
import { render, screen } from '../test/utils';
import WeatherCredit from './WeatherCredit';
import { MAP_CUSTOM_ATTRIBUTION } from '../utils/credits';

const css = import.meta.glob('../index.css', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
const modal = import.meta.glob('./RouteAnalyticsModal.jsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

describe('data credits', () => {
  it('links Open-Meteo, says the data were adapted, and carries the Copernicus notice', () => {
    render(<WeatherCredit />);
    expect(screen.getByRole('link', { name: 'Weather data by Open-Meteo.com (opens in a new tab)' })).toHaveAttribute('href', 'https://open-meteo.com/');
    expect(screen.getByRole('link', { name: 'CC BY 4.0 (opens in a new tab)' })).toHaveAttribute('href', 'https://open-meteo.com/en/licence');
    const text = screen.getByTestId('weather-credit').textContent ?? '';
    expect(text).toMatch(/adapted/);
    expect(text).toMatch(/Contains modified Copernicus Climate Change Service information \d{4}/);
  });

  it('puts both credits in the map attribution', () => {
    expect(MAP_CUSTOM_ATTRIBUTION.join(' ')).toContain('href="https://open-meteo.com/"');
    expect(MAP_CUSTOM_ATTRIBUTION.join(' ')).toContain('Copernicus Climate Change Service');
  });

  it('never hides the Mapbox logo', () => {
    expect(css['../index.css']).not.toMatch(/mapboxgl-ctrl-logo/);
  });

  it('credits every analytics tab that shows weather-derived data', () => {
    const text = modal['./RouteAnalyticsModal.jsx'] ?? '';
    for (const tab of ['ForecastTab', 'AccidentsTab', 'RiskBreakdownTab', 'RiskTrendsTab', 'TimeOfDayTab']) {
      expect(text).toMatch(new RegExp(`<${tab}\\n[\\s\\S]*?/>\\n\\s*<WeatherCredit />`));
    }
  });
});
