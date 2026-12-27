// Bump when the notice or the terms change materially, so returning visitors are asked again.
export const NOTICE_VERSION = '2026-12-22';
export const NOTICE_STORAGE_KEY = 'safeascent.notice.accepted';

// Owner-approved wording (2026-12-23); change it only with a new owner approval and a
// NOTICE_VERSION bump. /terms and /privacy are placeholders until the legal pages land.
export const NOTICE_PARAGRAPHS = [
  'SafeAscent’s risk scores are statistical estimates that compare a climbing route with similar routes. They are not safety advice and do not tell you whether a route is safe to climb.',
  'Climbing is dangerous. The scores know nothing about current conditions on the route, your party or your experience. Check the route page, current conditions and local sources, and use your own judgement.',
];

type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

// Private browsing and locked-down browsers can throw on any storage access. Without
// localStorage the notice is asked once per session; without either, once per page load.
let acceptedThisPageLoad = false;

const tryStorage = (get: () => StorageLike): StorageLike | null => {
  try {
    const storage = get();
    const probe = `${NOTICE_STORAGE_KEY}.probe`;
    storage.setItem(probe, '1');
    storage.removeItem(probe);
    return storage;
  } catch {
    return null;
  }
};

const stores = (): StorageLike[] =>
  [tryStorage(() => window.localStorage), tryStorage(() => window.sessionStorage)].filter(
    (s): s is StorageLike => s !== null,
  );

export const hasAcceptedNotice = (): boolean => {
  if (acceptedThisPageLoad) return true;
  return stores().some((s) => {
    try {
      return s.getItem(NOTICE_STORAGE_KEY) === NOTICE_VERSION;
    } catch {
      return false;
    }
  });
};

export const acceptNotice = (): void => {
  acceptedThisPageLoad = true;
  const [first] = stores();
  try {
    first?.setItem(NOTICE_STORAGE_KEY, NOTICE_VERSION);
  } catch {
    // Already remembered for this page load.
  }
};

export const resetNoticeForTests = (): void => {
  acceptedThisPageLoad = false;
};
