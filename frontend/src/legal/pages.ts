import terms from './TERMS.md?raw';
import privacy from './PRIVACY.md?raw';
import dataLicense from './DATA_LICENSE.md?raw';
import { inlineText, parseMarkdown, type Block } from '../utils/markdown';
import { HOW_SCORES_WORK_PARAGRAPHS } from '../utils/howScoresWork';
import type { PageKey } from '../routes';

// Byte copies of docs/legal/TERMS.md, docs/legal/PRIVACY.md and the root DATA_LICENSE.md:
// Railway builds the frontend image from frontend/ alone, so files outside it cannot be
// imported. legal.test.ts fails when a copy drifts from its source.
export const LEGAL_SOURCES = { terms, privacy, 'data-licensing': dataLicense } as const;

const howScoresWork: Block[] = [
  { kind: 'heading', level: 1, children: [{ kind: 'text', text: 'How scores work' }] },
  ...HOW_SCORES_WORK_PARAGRAPHS.map((text): Block => ({ kind: 'paragraph', children: [{ kind: 'text', text }] })),
];

export function pageBlocks(page: PageKey): Block[] {
  return page === 'how-scores-work' ? howScoresWork : parseMarkdown(LEGAL_SOURCES[page]);
}

export function pageTitle(blocks: Block[]): string {
  const h1 = blocks.find((b) => b.kind === 'heading' && b.level === 1);
  return h1 && h1.kind === 'heading' ? inlineText(h1.children) : 'SafeAscent';
}
