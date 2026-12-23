import { describe, expect, it } from 'vitest';
import { localHref, pageForPath } from './routes';

describe('pageForPath', () => {
  it.each([
    ['/terms', 'terms'],
    ['/terms/', 'terms'],
    ['/privacy', 'privacy'],
    ['/data-licensing', 'data-licensing'],
    ['/how-scores-work', 'how-scores-work'],
  ])('%s -> %s', (path, page) => {
    expect(pageForPath(path)).toBe(page);
  });

  it.each(['/', '', '/Terms', '/terms/extra', '/unknown'])('%s keeps the map', (path) => {
    expect(pageForPath(path)).toBeNull();
  });
});

describe('localHref', () => {
  it('turns production links to our own pages into paths', () => {
    expect(localHref('https://safeascent.us/privacy')).toBe('/privacy');
    expect(localHref('https://safeascent.us/data-licensing')).toBe('/data-licensing');
  });

  it('leaves other links alone', () => {
    expect(localHref('https://safeascent.us/somewhere')).toBe('https://safeascent.us/somewhere');
    expect(localHref('https://open-meteo.com/')).toBe('https://open-meteo.com/');
    expect(localHref('https://safeascent.us.evil.test/terms')).toBe('https://safeascent.us.evil.test/terms');
  });
});
