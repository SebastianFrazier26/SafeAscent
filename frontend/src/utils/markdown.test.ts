import { describe, expect, it } from 'vitest';
import { inlineText, parseInline, parseMarkdown } from './markdown';

describe('parseInline', () => {
  it('parses bold, italic, code and links, nested', () => {
    expect(parseInline('a **b [c](https://x.test/) d** *e* `f`')).toEqual([
      { kind: 'text', text: 'a ' },
      {
        kind: 'strong',
        children: [
          { kind: 'text', text: 'b ' },
          { kind: 'link', href: 'https://x.test/', children: [{ kind: 'text', text: 'c' }] },
          { kind: 'text', text: ' d' },
        ],
      },
      { kind: 'text', text: ' ' },
      { kind: 'em', children: [{ kind: 'text', text: 'e' }] },
      { kind: 'text', text: ' ' },
      { kind: 'code', text: 'f' },
    ]);
  });

  it('keeps bracketed placeholders that are not links as literal text', () => {
    expect(inlineText(parseInline('**[GAP — confirm]** and [EFFECTIVE DATE]'))).toBe('[GAP — confirm] and [EFFECTIVE DATE]');
    expect(parseInline('[EFFECTIVE DATE]')).toEqual([{ kind: 'text', text: '[EFFECTIVE DATE]' }]);
  });

  it('keeps balanced parentheses in a link URL', () => {
    expect(parseInline('[a](https://e.test/x_(y)) z')).toEqual([
      { kind: 'link', href: 'https://e.test/x_(y)', children: [{ kind: 'text', text: 'a' }] },
      { kind: 'text', text: ' z' },
    ]);
  });

  it('shows a link whose URL never closes as literal text', () => {
    expect(parseInline('[a](https://e.test/x_(y)')).toEqual([{ kind: 'text', text: '[a](https://e.test/x_(y)' }]);
  });

  it('parses bold nested inside italic', () => {
    expect(parseInline('*a **b** c*')).toEqual([
      {
        kind: 'em',
        children: [
          { kind: 'text', text: 'a ' },
          { kind: 'strong', children: [{ kind: 'text', text: 'b' }] },
          { kind: 'text', text: ' c' },
        ],
      },
    ]);
  });

  it('leaves unmatched markers and a spaced asterisk as text', () => {
    expect(parseInline('a * b **c')).toEqual([{ kind: 'text', text: 'a * b **c' }]);
  });
});

describe('parseMarkdown', () => {
  it('parses headings, joined paragraphs, lists, tables and quotes', () => {
    const md = [
      '> **Draft** note.',
      '',
      '# Title',
      '',
      'line one',
      'line two',
      '- item one',
      '- item two',
      '',
      '| A | B |',
      '|---|---|',
      '| 1 | **2** |',
      '',
      '### Small',
    ].join('\n');
    const blocks = parseMarkdown(md);
    expect(blocks.map((b) => b.kind)).toEqual(['quote', 'heading', 'paragraph', 'list', 'table', 'heading']);
    expect(blocks[0]).toEqual({
      kind: 'quote',
      blocks: [{ kind: 'paragraph', children: [{ kind: 'strong', children: [{ kind: 'text', text: 'Draft' }] }, { kind: 'text', text: ' note.' }] }],
    });
    expect(blocks[2]).toEqual({ kind: 'paragraph', children: [{ kind: 'text', text: 'line one line two' }] });
    expect(blocks[3]).toMatchObject({ kind: 'list', items: [[{ text: 'item one' }], [{ text: 'item two' }]] });
    expect(blocks[4]).toMatchObject({
      kind: 'table',
      header: [[{ text: 'A' }], [{ text: 'B' }]],
      rows: [[[{ text: '1' }], [{ kind: 'strong' }]]],
    });
    expect(blocks[5]).toMatchObject({ kind: 'heading', level: 3 });
  });

  it('treats a pipe line without a separator row as a paragraph', () => {
    expect(parseMarkdown('| not a table |')).toEqual([{ kind: 'paragraph', children: [{ kind: 'text', text: '| not a table |' }] }]);
  });
});
