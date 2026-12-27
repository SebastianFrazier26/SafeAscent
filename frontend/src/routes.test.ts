import { describe, expect, it } from 'vitest';
import { localHref, pageForPath, safeHref } from './routes';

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

describe('safeHref', () => {
  it.each(['https://open-meteo.com/', 'http://x.test/', 'mailto:someone@example.test', '/privacy'])('allows %s', (href) => {
    expect(safeHref(href)).toBe(href);
  });

  it.each(['javascript:alert(1)', 'JavaScript:alert(1)', 'data:text/html,<b>x</b>', '//evil.test/x', '/\\evil.test/x', '/\t/evil.test/x', '/terms\n', 'ftp://x.test/', 'privacy', ''])(
    'refuses %s',
    (href) => {
      expect(safeHref(href)).toBeNull();
    },
  );
});
