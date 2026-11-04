-- Reflex poster access to news-reactor's public.best_signal_posts, through the
-- SAME least-privilege role as its dedupe store (poster_dedupe_rw) — so the
-- poster needs one URL, not the owner DSN.
--
-- Reflex writes a finished post there; the poster reads it at publish time and
-- flips `posted` — the ONLY column it may change (src/lib/sources/reflex_posts.py:
-- `select ... for update skip locked` + `update ... set posted = true`).
-- Hence: SELECT on the table, UPDATE on that one column, no DELETE/INSERT/DDL.
-- RLS is on for this table, so the role also needs explicit policies.
--
-- Apply with the owner DSN, after schema.sql (which creates the role).
-- Idempotent. A no-op in a database without the table (EdgeLane's).
do $$
begin
  if to_regclass('public.best_signal_posts') is null then
    raise notice 'public.best_signal_posts not found - skipping reflex grants';
    return;
  end if;
  grant usage on schema public to poster_dedupe_rw;
  grant select on public.best_signal_posts to poster_dedupe_rw;
  grant update (posted) on public.best_signal_posts to poster_dedupe_rw;
  drop policy if exists poster_dedupe_rw_read on public.best_signal_posts;
  create policy poster_dedupe_rw_read on public.best_signal_posts
    for select to poster_dedupe_rw using (true);
  drop policy if exists poster_dedupe_rw_flip on public.best_signal_posts;
  create policy poster_dedupe_rw_flip on public.best_signal_posts
    for update to poster_dedupe_rw using (true) with check (true);
end
$$;
