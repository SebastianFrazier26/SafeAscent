# 0017: map-hidden routes as data (owner session)

The map queries hid two routes by name in code until this change (bad coordinates). Migration
`0017_map_hidden_routes` adds `public.map_hidden_routes`; the API hides any route with a row there.
Order matters: deploy the new code only after step 3, or the two routes reappear on the map.

Prerequisites: `0014_multi_fatal_severity`, `0015_story_death_tags` and `0016_search_trgm_indexes` on the
target (0017 chains after 0016). Rehearse on a Neon branch first, then repeat on `production`.

1. Preview (as `analyst`, read-only). Expect the rows the old code hid; note the count.

   ```sql
   SELECT mp_route_id, name FROM mp_routes
   WHERE lower(name) IN ('itchy bitchy', 'rompin'' with the rattlers');
   ```

2. Migrate as `migrator`: `uv run alembic upgrade 0017_map_hidden_routes`, then the usual
   `grants_phase2.sql` / `verify_roles_phase2.sql` and `grants_phase3.sql` / `verify_roles_phase3.sql`
   (no new grants: `app` and `analyst` read the table through migrator's default privileges).

3. Apply the rows as the owner (the script sets `ROLE migrator`):
   `psql "$OWNER_URL" -f backend/db/owner/data_map_hidden_routes.sql`.
   The printed `hidden_routes` must equal step 1's count. The script is idempotent.

4. Deploy the backend.

To hide another route later: insert its id with a reason as `migrator`; to show one again, delete its row.
