export type PageKey = 'terms' | 'privacy' | 'data-licensing' | 'how-scores-work';

export const PAGE_PATHS: Record<PageKey, string> = {
  terms: '/terms',
  privacy: '/privacy',
  'data-licensing': '/data-licensing',
  'how-scores-work': '/how-scores-work',
};

const BY_PATH = new Map(Object.entries(PAGE_PATHS).map(([key, path]) => [path, key as PageKey]));

// Any other path keeps the map, as before: nginx answers every path with index.html.
export function pageForPath(pathname: string): PageKey | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;
  return BY_PATH.get(path) ?? null;
}

const SITE_ORIGIN = 'https://safeascent.us';

// The drafts link to the production URLs; same-site pages open on whatever host serves the app.
export function localHref(href: string): string {
  if (!href.startsWith(`${SITE_ORIGIN}/`)) return href;
  const path = href.slice(SITE_ORIGIN.length);
  return pageForPath(path) ? path : href;
}

// Draft text is trusted today, but a javascript: or data: URL must never become a live link.
// A "/" path counts only if it stays on this site once parsed: browsers read "//host", "/\host"
// and a path with a tab or newline inside as another site. Control characters are refused outright.
const PROBE_ORIGIN = 'https://x.invalid';

export function safeHref(href: string): string | null {
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(href)) return null;
  try {
    if (href.startsWith('/')) return new URL(href, PROBE_ORIGIN).origin === PROBE_ORIGIN ? href : null;
    return ['https:', 'http:', 'mailto:'].includes(new URL(href).protocol) ? href : null;
  } catch {
    return null;
  }
}
