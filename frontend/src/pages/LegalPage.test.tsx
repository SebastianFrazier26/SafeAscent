import { describe, expect, it } from 'vitest';
import { render, screen } from '../test/utils';
import { MarkdownInline } from './LegalPage';
import { parseInline } from '../utils/markdown';

describe('MarkdownInline links', () => {
  it.each(['javascript:alert(1)', 'data:text/html,<script>alert(1)</script>'])('shows a %s link as plain text', (href) => {
    render(
      <p>
        <MarkdownInline nodes={parseInline(`see [click me](${href}) now`)} />
      </p>,
    );
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('see click me now')).toBeInTheDocument();
  });

  it('marks an external link as opening in a new tab for screen readers', () => {
    render(<MarkdownInline nodes={parseInline('[Open-Meteo](https://open-meteo.com/)')} />);
    const link = screen.getByRole('link', { name: 'Open-Meteo (opens in a new tab)' });
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('opens our own pages and mail links in place, with no new-tab text', () => {
    render(<MarkdownInline nodes={parseInline('[Terms](https://safeascent.us/terms) [mail](mailto:a@example.test)')} />);
    expect(screen.getByRole('link', { name: 'Terms' })).toHaveAttribute('href', '/terms');
    expect(screen.getByRole('link', { name: 'Terms' })).not.toHaveAttribute('target');
    expect(screen.getByRole('link', { name: 'mail' })).toHaveAttribute('href', 'mailto:a@example.test');
  });
});
