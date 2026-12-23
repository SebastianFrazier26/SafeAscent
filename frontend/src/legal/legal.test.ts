import { describe, expect, it } from 'vitest';
import termsDoc from '../../../docs/legal/TERMS.md?raw';
import privacyDoc from '../../../docs/legal/PRIVACY.md?raw';
import dataLicenseDoc from '../../../DATA_LICENSE.md?raw';
import { LEGAL_SOURCES, pageBlocks, pageTitle } from './pages';
import { pageForPath, type PageKey } from '../routes';
import type { Block, Inline } from '../utils/markdown';

const links = (nodes: Inline[]): string[] =>
  nodes.flatMap((n) => (n.kind === 'link' ? [n.href, ...links(n.children)] : n.kind === 'strong' || n.kind === 'em' ? links(n.children) : []));

const blockLinks = (blocks: Block[]): string[] =>
  blocks.flatMap((b) => {
    switch (b.kind) {
      case 'heading':
      case 'paragraph':
        return links(b.children);
      case 'list':
        return b.items.flatMap(links);
      case 'table':
        return [...b.header, ...b.rows.flat()].flatMap(links);
      case 'quote':
        return blockLinks(b.blocks);
    }
  });

describe('legal page sources', () => {
  it('are byte copies of the drafts in docs/legal and DATA_LICENSE.md', () => {
    expect(LEGAL_SOURCES.terms).toBe(termsDoc);
    expect(LEGAL_SOURCES.privacy).toBe(privacyDoc);
    expect(LEGAL_SOURCES['data-licensing']).toBe(dataLicenseDoc);
  });

  it.each([
    ['terms', 'SafeAscent Terms of Use'],
    ['privacy', 'SafeAscent Privacy Policy'],
    ['data-licensing', 'Data licensing and attribution'],
    ['how-scores-work', 'How scores work'],
  ] as [PageKey, string][])('%s is titled %s', (page, title) => {
    expect(pageTitle(pageBlocks(page))).toBe(title);
  });

  it('link every safeascent.us page they mention to a page that exists', () => {
    const own = (['terms', 'privacy', 'data-licensing'] as const)
      .flatMap((p) => blockLinks(pageBlocks(p)))
      .filter((href) => href.startsWith('https://safeascent.us/'));
    expect(own.length).toBeGreaterThan(0);
    for (const href of own) expect(pageForPath(new URL(href).pathname), href).not.toBeNull();
  });
});
