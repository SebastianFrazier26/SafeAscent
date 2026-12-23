import { beforeAll, describe, expect, it, vi } from 'vitest';
import { within } from '@testing-library/react';
import { render, screen } from './test/utils';
import Root from './Root';
import FirstVisitNotice from './components/FirstVisitNotice';
import { pageForPath } from './routes';

vi.mock('./App', () => ({ default: () => <div>map app</div> }));

// The first lazy import compiles the page and its MUI imports, which can outlast findBy's 1 s.
beforeAll(async () => {
  await import('./pages/LegalPage');
});

describe('Root routing', () => {
  it('renders the map app on / and on unknown paths', () => {
    const { unmount } = render(<Root pathname="/" />);
    expect(screen.getByText('map app')).toBeInTheDocument();
    unmount();
    render(<Root pathname="/no-such-page" />);
    expect(screen.getByText('map app')).toBeInTheDocument();
  });

  it.each([
    ['/terms', 'SafeAscent Terms of Use'],
    ['/privacy', 'SafeAscent Privacy Policy'],
    ['/data-licensing', 'Data licensing and attribution'],
    ['/how-scores-work', 'How scores work'],
  ])('renders %s without the map or the first-visit notice', async (path, title) => {
    render(<Root pathname={path} />);
    expect(await screen.findByRole('heading', { level: 1, name: title })).toBeInTheDocument();
    expect(screen.queryByText('map app')).not.toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(document.title).toBe(`${title} | SafeAscent`);
  });

  it('shows the drafts as written, placeholders included', async () => {
    render(<Root pathname="/terms" />);
    await screen.findByRole('heading', { level: 1, name: 'SafeAscent Terms of Use' });
    expect(screen.getByText(/Draft — not legal advice; pending review/)).toBeInTheDocument();
    expect(screen.getByText(/\[EFFECTIVE DATE\]/)).toBeInTheDocument();
    const main = within(screen.getByRole('main'));
    expect(main.getByRole('link', { name: 'Privacy Policy' })).toHaveAttribute('href', '/privacy');
    expect(main.getByRole('link', { name: /Open-Meteo\.com/ })).toHaveAttribute('target', '_blank');
    expect(within(screen.getByRole('navigation', { name: 'Site pages' })).getByRole('link', { name: 'Terms of Use' })).toHaveAttribute(
      'aria-current',
      'page',
    );
  });

  it('renders the privacy tables and their [GAP] markers', async () => {
    render(<Root pathname="/privacy" />);
    await screen.findByRole('heading', { level: 1, name: 'SafeAscent Privacy Policy' });
    expect(screen.getAllByRole('table')).toHaveLength(3);
    expect(screen.getByText(/GAP — confirm the region of the web and API services/)).toBeInTheDocument();
  });

  it('resolves every link in the first-visit notice to a page', async () => {
    localStorage.clear();
    const { unmount } = render(<FirstVisitNotice />);
    const hrefs = ['Terms of Use (opens in a new tab)', 'Privacy Policy (opens in a new tab)'].map((name) => screen.getByRole('link', { name }).getAttribute('href')!);
    unmount();
    expect(hrefs).toEqual(['/terms', '/privacy']);
    for (const href of hrefs) {
      expect(pageForPath(href)).not.toBeNull();
      const { unmount: u } = render(<Root pathname={href} />);
      expect(await screen.findByRole('heading', { level: 1 })).toBeInTheDocument();
      u();
    }
  });
});
