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

describe('FirstVisitNotice', () => {
  it('shows on a first visit with the notice, the legal links and How scores work', () => {
    render(<FirstVisitNotice />);
    const d = dialog();
    expect(d).toBeInTheDocument();
    expect(d).toHaveAccessibleDescription(/not safety advice/);
    expect(d).toHaveTextContent(/Climbing is dangerous/);
    expect(screen.getByRole('link', { name: 'Terms of Use' })).toHaveAttribute('href', '/terms');
    expect(screen.getByRole('link', { name: 'Privacy Policy' })).toHaveAttribute('href', '/privacy');
    expect(screen.getByRole('button', { name: 'How scores work' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'I understand' })).toHaveFocus();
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
