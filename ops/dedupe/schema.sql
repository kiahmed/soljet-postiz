-- Poster dedupe / gating state for the Matrix, Simmer and Reflex posters.
--
-- Replaces the Firestore collections matrix_poster_dedupe,
-- simmer_poster_dedupe and reflex_poster_dedupe (migrated by
-- ops/dedupe/migrate_from_firestore.py). Lives in news-reactor's Supabase
-- (the same project the Reflex poster already reads). Applied with the OWNER
-- DSN (REFLEX_SUPABASE_DB_URL); the posters themselves connect as the
-- least-privilege role below. Idempotent: safe to re-run.
--
--   posted    one row per published event — the idempotency guard
--   markers   last-time markers: 'gap:<state>' (Matrix per-state min-gap),
--             'last_post' (Reflex drought rule)
--   counters  published-post counts per ET period: 'day:YYYY-MM-DD',
--             'week:YYYY-Www' (Reflex daily/weekly caps)
--
-- Own schema, RLS on and no grants to anon/authenticated: never reachable
-- through PostgREST. The internet-facing Cloud Run posters connect as the
-- dedicated least-privilege role poster_dedupe_rw (bottom of this file) — NOT
-- the owner DSN, which only migrate_from_firestore.py / this file's apply use.

create schema if not exists poster_dedupe;

create table if not exists poster_dedupe.posted (
  product     text        not null check (product in ('matrix', 'simmer', 'reflex')),
  dedupe_key  text        not null,
  symbol      text,
  state       text,
  card_id     text,
  mode        text,
  meta        jsonb       not null default '{}'::jsonb,
  posted_at   timestamptz not null default now(),
  primary key (product, dedupe_key)
);
create index if not exists posted_product_posted_at_idx
  on poster_dedupe.posted (product, posted_at desc);

create table if not exists poster_dedupe.markers (
  product  text        not null check (product in ('matrix', 'simmer', 'reflex')),
  name     text        not null,
  at       timestamptz not null,
  primary key (product, name)
);

create table if not exists poster_dedupe.counters (
  product  text    not null check (product in ('matrix', 'simmer', 'reflex')),
  period   text    not null,
  count    integer not null default 0 check (count >= 0),
  primary key (product, period)
);

alter table poster_dedupe.posted   enable row level security;
alter table poster_dedupe.markers  enable row level security;
alter table poster_dedupe.counters enable row level security;

revoke all on schema poster_dedupe from public, anon, authenticated;
revoke all on all tables in schema poster_dedupe from public, anon, authenticated;

-- ── Runtime role for the posters (Matrix, Simmer, Reflex on Cloud Run) ────
-- Least privilege: LOGIN only, no superuser/createdb/createrole/bypassrls;
-- USAGE on this schema and SELECT/INSERT/UPDATE on the three tables — no
-- DELETE, no DDL, nothing outside poster_dedupe. RLS stays on, so it needs
-- explicit policies (a non-owner without BYPASSRLS sees no rows otherwise).
--
-- The password is NOT in git. After applying this file, set it once and put
-- the role's DSN in Secret Manager as `poster-dedupe-db-url-<product>`:
--   alter role poster_dedupe_rw password '<generated>';
--   (Supabase pooler username form: poster_dedupe_rw.<project-ref>)
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'poster_dedupe_rw') then
    create role poster_dedupe_rw login nosuperuser nocreatedb nocreaterole nobypassrls;
  end if;
end
$$;

grant usage on schema poster_dedupe to poster_dedupe_rw;
grant select, insert, update on poster_dedupe.posted, poster_dedupe.markers,
      poster_dedupe.counters to poster_dedupe_rw;

drop policy if exists poster_dedupe_rw_all on poster_dedupe.posted;
create policy poster_dedupe_rw_all on poster_dedupe.posted
  for all to poster_dedupe_rw using (true) with check (true);
drop policy if exists poster_dedupe_rw_all on poster_dedupe.markers;
create policy poster_dedupe_rw_all on poster_dedupe.markers
  for all to poster_dedupe_rw using (true) with check (true);
drop policy if exists poster_dedupe_rw_all on poster_dedupe.counters;
create policy poster_dedupe_rw_all on poster_dedupe.counters
  for all to poster_dedupe_rw using (true) with check (true);
