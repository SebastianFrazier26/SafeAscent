# Legal pages: merge-day checklist (2026-12-23)

The Terms of Use, Privacy Policy and data licence pages (`feat/legal-pages`) carry the reviewed 1.0 text (owner answers 2026-12-23). One token is left on purpose: the effective date is the day the pages merge. Do these steps in the PR branch on that day, before merging.

## Before merge

1. Replace `[EFFECTIVE DATE: the merge day]` with the merge date (YYYY-MM-DD) in all 5 places:
   - `docs/legal/TERMS.md` lines 3 and 142
   - `docs/legal/PRIVACY.md` lines 3 and 100
   - `DATA_LICENSE.md` line 3

   Then re-copy the three files into the frontend (the byte-equality test in `frontend/src/legal/legal.test.ts` fails until you do):

   ```sh
   cp docs/legal/TERMS.md docs/legal/PRIVACY.md DATA_LICENSE.md frontend/src/legal/
   ```

2. In `frontend/src/Root.test.tsx`, change the token check (`/\[EFFECTIVE DATE: the merge day\]/`) to the real date. It fails on purpose once the token is gone.
3. Set `NOTICE_VERSION` in `frontend/src/utils/notice.ts` to the same date, so the first-visit notice is accepted against the published terms.
4. Confirm the contact address `safeascent@gmail.com` exists and the owner controls it. Every legal page names it.
5. Merge #72 (first-visit notice) first, or together with this PR. This branch is stacked on it.
6. Run `npm run lint`, `npm run typecheck`, `npm run test:run` and `npm run build` from `frontend/`.

## After deploy

7. On the live site, open browser developer tools and check that no cookie is set by the site, its host or Mapbox (Privacy Policy section 3 says so). If one is, the policy needs changing before anything else.

## Pending owner decision

- Privacy Policy section 6, "Processing" (`docs/legal/PRIVACY.md` line 72), describes automated tools and Google geocoding. Whether it must also say that report text was sent to an AI service for labelling in the past is pending an owner decision. If the owner rules that it must, the wording change goes through the legal drafts (`docs/legal/`), then steps 1 and 6 again.
