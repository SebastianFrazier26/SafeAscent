import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NOTICE_STORAGE_KEY, NOTICE_VERSION, acceptNotice, hasAcceptedNotice, resetNoticeForTests } from './notice';

const throwingStorage = () => ({
  getItem: () => { throw new Error('SecurityError'); },
  setItem: () => { throw new Error('SecurityError'); },
  removeItem: () => { throw new Error('SecurityError'); },
});

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetNoticeForTests();
});
afterEach(() => vi.restoreAllMocks());

describe('first-visit notice storage', () => {
  it('remembers acceptance in localStorage under the current version', () => {
    expect(hasAcceptedNotice()).toBe(false);
    acceptNotice();
    expect(localStorage.getItem(NOTICE_STORAGE_KEY)).toBe(NOTICE_VERSION);
    resetNoticeForTests();
    expect(hasAcceptedNotice()).toBe(true);
  });

  it('asks again when the stored version is older', () => {
    localStorage.setItem(NOTICE_STORAGE_KEY, '2020-01-01');
    expect(hasAcceptedNotice()).toBe(false);
  });

  it('falls back to sessionStorage when localStorage throws', () => {
    vi.spyOn(window, 'localStorage', 'get').mockImplementation(() => throwingStorage() as unknown as Storage);
    acceptNotice();
    expect(sessionStorage.getItem(NOTICE_STORAGE_KEY)).toBe(NOTICE_VERSION);
    resetNoticeForTests();
    expect(hasAcceptedNotice()).toBe(true);
  });

  it('remembers for the page load when no storage works', () => {
    vi.spyOn(window, 'localStorage', 'get').mockImplementation(() => throwingStorage() as unknown as Storage);
    vi.spyOn(window, 'sessionStorage', 'get').mockImplementation(() => throwingStorage() as unknown as Storage);
    expect(hasAcceptedNotice()).toBe(false);
    acceptNotice();
    expect(hasAcceptedNotice()).toBe(true);
  });

  it('leaves no probe key behind', () => {
    hasAcceptedNotice();
    expect(Object.keys(localStorage)).toEqual([]);
  });
});
