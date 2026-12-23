import { beforeEach, describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { render, screen, waitFor } from '../test/utils';
import FirstVisitNotice from './FirstVisitNotice';
import { NOTICE_STORAGE_KEY, NOTICE_VERSION, resetNoticeForTests } from '../utils/notice';

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetNoticeForTests();
});

const dialog = () => screen.queryByRole('dialog', { name: 'Before you use SafeAscent' });

// The screen-reader-only new-tab hints are not part of the visible wording the owner approved.
const visibleOnly = (el: HTMLElement) => {
  const clone = el.cloneNode(true) as HTMLElement;
  clone.querySelectorAll('[data-new-tab-hint]').forEach((n) => n.remove());
  return clone;
};

describe('FirstVisitNotice', () => {
  it('shows on a first visit with the notice, the legal links and How scores work', () => {
    render(<FirstVisitNotice />);
    const d = dialog();
    expect(d).toBeInTheDocument();
    expect(d).toHaveAccessibleDescription(/not safety advice/);
    expect(d).toHaveTextContent(/Climbing is dangerous/);
    const terms = screen.getByRole('link', { name: 'Terms of Use (opens in a new tab)' });
    expect(terms).toHaveAttribute('href', '/terms');
    expect(terms).toHaveAttribute('target', '_blank');
    expect(terms).toHaveAttribute('rel', 'noopener noreferrer');
    const privacy = screen.getByRole('link', { name: 'Privacy Policy (opens in a new tab)' });
    expect(privacy).toHaveAttribute('href', '/privacy');
    expect(privacy).toHaveAttribute('target', '_blank');
    expect(privacy).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByRole('button', { name: 'How scores work' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'I understand' })).toHaveFocus();
  });

  it('shows the owner-approved wording (2026-12-23) word for word', () => {
    render(<FirstVisitNotice />);
    expect(dialog()?.querySelectorAll('[data-new-tab-hint]')).toHaveLength(2);
    expect(visibleOnly(dialog()!)).toHaveTextContent(
      'Before you use SafeAscent' +
        'SafeAscent’s risk scores are statistical estimates that compare a climbing route with similar routes. ' +
        'They are not safety advice and do not tell you whether a route is safe to climb.' +
        'Climbing is dangerous. The scores know nothing about current conditions on the route, your party or your experience. ' +
        'Check the route page, current conditions and local sources, and use your own judgement.' +
        'By continuing you agree to the Terms of Use and Privacy Policy.' +
        'How scores work' +
        'I understand',
      { normalizeWhitespace: true },
    );
  });

  it('does not close on Escape', async () => {
    render(<FirstVisitNotice />);
    await userEvent.keyboard('{Escape}');
    expect(dialog()).toBeInTheDocument();
    expect(localStorage.getItem(NOTICE_STORAGE_KEY)).toBeNull();
  });

  it('closes and remembers on "I understand"', async () => {
    render(<FirstVisitNotice />);
    await userEvent.click(screen.getByRole('button', { name: 'I understand' }));
    await waitFor(() => expect(dialog()).not.toBeInTheDocument());
    expect(localStorage.getItem(NOTICE_STORAGE_KEY)).toBe(NOTICE_VERSION);
  });

  it('never renders for a returning visitor', () => {
    localStorage.setItem(NOTICE_STORAGE_KEY, NOTICE_VERSION);
    render(<FirstVisitNotice />);
    expect(dialog()).not.toBeInTheDocument();
  });
});
