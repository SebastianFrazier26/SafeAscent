import { describe, expect, it } from 'vitest';
import type { ErrorEvent } from '@sentry/react';
import { scrubBreadcrumb, scrubEvent, stripQuery } from './scrub';

describe('stripQuery', () => {
  it.each([
    ['https://x.test/api/v1/mp-routes?search=moby&limit=8', 'https://x.test/api/v1/mp-routes'],
    ['https://x.test/page#frag', 'https://x.test/page'],
    ['/plain/path', '/plain/path'],
  ])('%s -> %s', (input, output) => expect(stripQuery(input)).toBe(output));
});

describe('scrubEvent', () => {
  it('drops user, cookies, headers, body and the query string', () => {
    const event = {
      type: undefined,
      user: { ip_address: '203.0.113.9', id: 'u' },
      request: {
        url: 'https://safeascent.test/?lat=40.1&lon=-105.2',
        query_string: 'lat=40.1&lon=-105.2',
        cookies: { a: 'b' },
        headers: { 'User-Agent': 'x' },
        data: { q: 1 },
      },
      breadcrumbs: [{ category: 'fetch', data: { url: 'https://api.test/accidents?lat=1&lon=2' } }],
    } as unknown as ErrorEvent;
    const out = scrubEvent(event);
    expect(out.user).toBeUndefined();
    expect(out.request).toEqual({ url: 'https://safeascent.test/' });
    expect(out.breadcrumbs?.[0].data?.url).toBe('https://api.test/accidents');
  });
});

describe('scrubBreadcrumb', () => {
  it('strips navigation from/to queries', () => {
    const b = scrubBreadcrumb({ category: 'navigation', data: { from: '/?a=1', to: '/b?c=2' } });
    expect(b.data).toEqual({ from: '/', to: '/b' });
  });

  it('keeps a console breadcrumb level but not its text', () => {
    const b = scrubBreadcrumb({ category: 'console', level: 'error', message: 'payload {...}', data: { arguments: [1] } });
    expect(b).toEqual({ category: 'console', level: 'error', message: undefined, data: undefined });
  });
});

describe('scrubEvent on a transaction', () => {
  it('scrubs a performance transaction the same way', () => {
    const tx = {
      type: 'transaction',
      transaction: '/',
      user: { ip_address: '203.0.113.9' },
      request: { url: 'https://safeascent.test/?search=moby', headers: { Referer: 'x' } },
    } as unknown as ErrorEvent;
    const out = scrubEvent(tx);
    expect(out.user).toBeUndefined();
    expect(out.request).toEqual({ url: 'https://safeascent.test/' });
  });
});
