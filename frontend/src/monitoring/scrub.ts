import type { Breadcrumb, Event } from '@sentry/react';

// Query strings carry search text and coordinates; nothing in them helps debug a crash.
export const stripQuery = (url: string): string => url.replace(/[?#].*$/, '');

const stripUrlFields = (data: Record<string, unknown> | undefined): void => {
  if (!data) return;
  for (const key of ['url', 'from', 'to']) {
    const value = data[key];
    if (typeof value === 'string') data[key] = stripQuery(value);
  }
};

// Errors and performance transactions carry the same request/user/breadcrumb fields.
export const scrubEvent = <T extends Event>(event: T): T => {
  delete event.user;
  if (event.request) {
    if (event.request.url) event.request.url = stripQuery(event.request.url);
    delete event.request.query_string;
    delete event.request.cookies;
    delete event.request.headers;
    delete event.request.data;
  }
  event.breadcrumbs = event.breadcrumbs?.map(scrubBreadcrumb);
  return event;
};

export const scrubBreadcrumb = (breadcrumb: Breadcrumb): Breadcrumb => {
  stripUrlFields(breadcrumb.data);
  // Console breadcrumbs can echo API payloads; keep the level and drop the text.
  if (breadcrumb.category === 'console') {
    return { ...breadcrumb, message: undefined, data: undefined };
  }
  return breadcrumb;
};
