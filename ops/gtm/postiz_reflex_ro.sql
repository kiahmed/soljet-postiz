-- Read-only access to Reflex's posts in Postiz for the GTM platform
-- (/mnt/c/soljet_dev/GTM-platfrom). Owner decision 2026-12-20.
--
-- Role gtm_reflex_ro sees ONLY the views in schema gtm_reflex: Reflex posts
-- (X "REFLEX" + LinkedIn "Reflex" integrations) and the media rows they use.
-- No table grants: the views run with their owner's rights (security_invoker
-- off), so the role cannot read any other product's posts, tokens or users.
-- Read-only session default, 3 connections, 30 s statement timeout.
-- security_barrier: the view's own filter runs before any predicate the role
-- supplies, so a leaky cast/function can't see other products' rows.
--
-- Images are public files: <path> in posts.image / media.path
-- (https://dev.arboryx.ai/uploads/...), no key needed.
-- The pruner hard-deletes posts older than 14 days (daily ~12:27 UTC): copy
-- before that.
--
-- Apply with ops/gtm/grant_postiz_reflex_ro.sh (sets the password, writes the
-- DSN to the consumer's .env). Idempotent. psql vars: li_id, x_id.

create schema if not exists gtm_reflex;

create or replace view gtm_reflex.posts with (security_barrier = true) as
select p.id, p."group", p."parentPostId" as parent_post_id, p.state,
       p."publishDate" as publish_date, p."createdAt" as created_at,
       p."updatedAt" as updated_at, p.content, p."releaseURL" as release_url,
       p.error,
       case when p.image ~ '^\s*\[' then p.image::jsonb else '[]'::jsonb end as image,
       i."providerIdentifier" as provider, i.name as channel, p."integrationId" as integration_id
from "Post" p
join "Integration" i on i.id = p."integrationId"
where p."integrationId" in (:'li_id', :'x_id')
  and p."deletedAt" is null;

create or replace view gtm_reflex.media with (security_barrier = true) as
select m.id, m.name, m.path, m.alt, m.type, m."fileSize" as file_size,
       m."createdAt" as created_at
from "Media" m
where m."deletedAt" is null
  and m.id in (select e->>'id' from gtm_reflex.posts p, jsonb_array_elements(p.image) e);

do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'gtm_reflex_ro') then
    create role gtm_reflex_ro nologin;
  end if;
end
$$;

alter role gtm_reflex_ro nosuperuser nocreatedb nocreaterole noinherit noreplication
  nobypassrls connection limit 3;
alter role gtm_reflex_ro set default_transaction_read_only = on;
alter role gtm_reflex_ro set statement_timeout = '30s';

revoke all on schema public from gtm_reflex_ro;
grant usage on schema gtm_reflex to gtm_reflex_ro;
revoke all on all tables in schema gtm_reflex from gtm_reflex_ro;
grant select on gtm_reflex.posts, gtm_reflex.media to gtm_reflex_ro;

-- No temp objects for non-superusers (blocks leaky pg_temp functions; Postiz
-- itself connects as the superuser and is unaffected).
select format('revoke temporary on database %I from public', current_database()) \gexec
