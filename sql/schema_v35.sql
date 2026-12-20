-- schema_v35: who may see which site (access control) + encrypted credentials vault.
-- Run once in the Supabase SQL editor. Safe to re-run (idempotent).
-- The agent uses the service-role key, which bypasses RLS, so agent access is unchanged.
-- ----------------------------------------------------------------------------------

-- 1. Members -------------------------------------------------------------------------
create table if not exists site_members (
  user_id    uuid not null references auth.users(id) on delete cascade,
  site_id    text not null references sites(id) on delete cascade,
  role       text not null default 'admin' check (role in ('owner','admin')),
  created_at timestamptz not null default now(),
  created_by uuid,
  primary key (user_id, site_id)
);
create index if not exists site_members_site_idx on site_members(site_id);

-- Helper functions. SECURITY DEFINER so they can read site_members without recursing into its own RLS.
create or replace function is_site_member(sid text) returns boolean
  language sql stable security definer set search_path = public as
  $$ select exists (select 1 from site_members m where m.user_id = auth.uid() and m.site_id = sid) $$;
create or replace function is_site_owner(sid text) returns boolean
  language sql stable security definer set search_path = public as
  $$ select exists (select 1 from site_members m where m.user_id = auth.uid() and m.site_id = sid and m.role = 'owner') $$;
create or replace function is_any_member() returns boolean
  language sql stable security definer set search_path = public as
  $$ select exists (select 1 from site_members m where m.user_id = auth.uid()) $$;
revoke all on function is_site_member(text), is_site_owner(text), is_any_member() from public, anon;
grant execute on function is_site_member(text), is_site_owner(text), is_any_member() to authenticated;

alter table site_members enable row level security;
drop policy if exists "members read" on site_members;
create policy "members read" on site_members for select to authenticated
  using (user_id = auth.uid() or is_site_owner(site_id));
drop policy if exists "owner manages members" on site_members;
drop policy if exists "owner adds members" on site_members;
create policy "owner adds members" on site_members for insert to authenticated with check (is_site_owner(site_id));
drop policy if exists "owner changes members" on site_members;
create policy "owner changes members" on site_members for update to authenticated
  using (is_site_owner(site_id)) with check (is_site_owner(site_id));
drop policy if exists "owner removes members" on site_members;
create policy "owner removes members" on site_members for delete to authenticated using (is_site_owner(site_id));
revoke all on site_members from anon;
grant select, insert, update, delete on site_members to authenticated;
grant all on site_members to service_role;

-- A site must always keep at least one owner (checked on demote/remove).
create or replace function site_keep_one_owner() returns trigger language plpgsql as $$
begin
  if (tg_op = 'DELETE' and old.role = 'owner') or (tg_op = 'UPDATE' and old.role = 'owner' and new.role <> 'owner') then
    -- allow when the whole site is being deleted (cascade) or no owner would be left? block otherwise
    if exists (select 1 from sites s where s.id = old.site_id)
       and not exists (select 1 from site_members m where m.site_id = old.site_id and m.role = 'owner' and m.user_id <> old.user_id) then
      raise exception 'A site needs at least one owner. Make someone else the owner first.';
    end if;
  end if;
  return coalesce(new, old);
end $$;
drop trigger if exists site_keep_one_owner_t on site_members;
create trigger site_keep_one_owner_t before update or delete on site_members for each row execute function site_keep_one_owner();

-- Owner adds a person by e-mail (they must have signed in once). Returns plain-English text.
create or replace function add_site_member(p_site text, p_email text, p_role text default 'admin') returns text
  language plpgsql security definer set search_path = public, auth as $$
declare uid uuid;
begin
  if not is_site_owner(p_site) then raise exception 'Only the site owner can add people.'; end if;
  if p_role not in ('owner','admin') then raise exception 'Role must be owner or admin.'; end if;
  select id into uid from auth.users where lower(email) = lower(trim(p_email));
  if uid is null then return 'No account with that e-mail yet. Ask them to sign in once, then try again.'; end if;
  insert into site_members(user_id, site_id, role, created_by) values (uid, p_site, p_role, auth.uid())
    on conflict (user_id, site_id) do update set role = excluded.role;
  return 'Added.';
end $$;
revoke all on function add_site_member(text, text, text) from public, anon;
grant execute on function add_site_member(text, text, text) to authenticated;

-- 2. Backfill so nobody is locked out on day one -------------------------------------
-- Today every signed-in user sees every site. Keep that for existing users: earliest account = owner, others = admin.
-- Afterwards the owner can remove people (delete from site_members) to tighten access.
-- Only on the very first run (site_members empty), so re-running this file never brings back someone the owner removed.
insert into site_members (user_id, site_id, role)
select u.id, s.id, case when u.id = (select id from auth.users order by created_at asc limit 1) then 'owner' else 'admin' end
from auth.users u cross join sites s
where not exists (select 1 from site_members)
on conflict (user_id, site_id) do nothing;

-- 3. RLS on every per-site table ------------------------------------------------------
-- Write tiers: RW = the dashboard writes it (members only); RO = only the agent writes it (members may read).
-- Every old policy on these tables is dropped first (older permissive "authenticated can do anything" policies would
-- otherwise still OR-combine with ours and defeat the restriction), then clean ones are created.
do $$
declare
  t text; col text; p record;
  rw text[] := array['backlink_log','competitor_keywords','competitor_pages','competitor_watch','content_briefs','content_ideas',
    'content_posts','keyword_opps','offpage_tasks','onpage_findings','publisher_tasks','rank_jobs','site_goals','tech_fixes',
    'tech_issues','tracked_keywords','brain_items','competitor_uploads','content_plan','site_settings_owner'];
  ro text[] := array['page_audits','page_changes','post_perf','rank_daily','reports','serp_results','serp_usage','weekly_plans',
    'llm_usage','agent_runs','publish_log','gsc_daily','change_log_followups','competitor_snapshots','task_status'];
begin
  foreach t in array rw || ro || array['proposals'] loop
    continue when to_regclass('public.' || t) is null;
    select column_name into col from information_schema.columns
      where table_schema = 'public' and table_name = t and column_name in ('site_id','site') order by (column_name = 'site_id') desc limit 1;
    if col is null then raise notice 'v35: % has no site_id/site column, skipped (see REPORT.md)', t; continue; end if;
    execute format('alter table %I enable row level security', t);
    for p in select policyname from pg_policies where schemaname = 'public' and tablename = t loop
      execute format('drop policy %I on %I', p.policyname, t);
    end loop;
    execute format('revoke all on %I from anon', t);
    -- rows with a NULL site (e.g. global usage rows) are visible to any member, never writable from the browser
    execute format('create policy "members read" on %I for select to authenticated using (case when %I is null then is_any_member() else is_site_member(%I::text) end)', t, col, col);
    if t = any(rw) then
      execute format('create policy "members insert" on %I for insert to authenticated with check (%I is not null and is_site_member(%I::text))', t, col, col);
      execute format('create policy "members update" on %I for update to authenticated using (%I is not null and is_site_member(%I::text)) with check (is_site_member(%I::text))', t, col, col, col);
      execute format('create policy "members delete" on %I for delete to authenticated using (%I is not null and is_site_member(%I::text))', t, col, col);
    end if;
  end loop;
end $$;

-- proposals: keep the v2 rule (the browser may only move a proposal pending/applied -> approved/rejected/rollback_requested), now per member
do $$ begin
  if to_regclass('public.proposals') is not null then
    drop policy if exists "members update" on proposals;
    drop policy if exists "auth decide proposals" on proposals;
    create policy "members decide proposals" on proposals for update to authenticated
      using (is_site_member(site_id::text) and status in ('pending','applied'))
      with check (is_site_member(site_id::text) and status in ('approved','rejected','rollback_requested'));
  end if;
end $$;

-- agent_scorecards has scope = site id or 'ALL' (no site_id column)
do $$
declare p record;
begin
  if to_regclass('public.agent_scorecards') is not null then
    alter table agent_scorecards enable row level security;
    for p in select policyname from pg_policies where schemaname='public' and tablename='agent_scorecards' loop
      execute format('drop policy %I on agent_scorecards', p.policyname);
    end loop;
    revoke all on agent_scorecards from anon;
    create policy "members read" on agent_scorecards for select to authenticated
      using (case when scope = 'ALL' then is_any_member() else is_site_member(scope::text) end);
  end if;
end $$;

-- Shared rule library (seo_rules, no site): any member reads; only an owner writes. Same for 'brain' if present.
do $$
declare t text; p record;
begin
  foreach t in array array['seo_rules'] loop
    continue when to_regclass('public.' || t) is null;
    execute format('alter table %I enable row level security', t);
    for p in select policyname from pg_policies where schemaname='public' and tablename=t loop execute format('drop policy %I on %I', p.policyname, t); end loop;
    execute format('revoke all on %I from anon', t);
    execute format('create policy "members read" on %I for select to authenticated using (is_any_member())', t);
    execute format('create policy "owners write" on %I for all to authenticated using (exists (select 1 from site_members m where m.user_id = auth.uid() and m.role = ''owner'')) with check (exists (select 1 from site_members m where m.user_id = auth.uid() and m.role = ''owner''))', t);
  end loop;
end $$;

-- sites: members read and edit their own sites. Creating/deleting sites happens only through the dashboard server
-- (service role), so a browser can never insert a site for itself.
alter table sites enable row level security;
do $$ declare p record; begin
  for p in select policyname from pg_policies where schemaname='public' and tablename='sites' loop execute format('drop policy %I on sites', p.policyname); end loop;
end $$;
revoke all on sites from anon;
create policy "members read" on sites for select to authenticated using (is_site_member(id));
create policy "members update" on sites for update to authenticated using (is_site_member(id)) with check (is_site_member(id));

-- Sensitive columns of a site can be changed by its owner only (not by an admin), and never to point at another site's logins.
-- Why: wp_base / ftp settings decide WHERE the agent sends the saved password; reviewer_required is the doctor-approval gate.
-- The service role (auth.uid() is null) is not affected, so the dashboard server and the agent keep working.
create or replace function sites_guard_sensitive() returns trigger language plpgsql security definer set search_path = public as $$
declare c text; o jsonb := to_jsonb(old); n jsonb := to_jsonb(new);
begin
  if auth.uid() is null or is_site_owner(old.id) then
    if n->>'secrets_prefix' is distinct from o->>'secrets_prefix' and auth.uid() is not null
       and exists (select 1 from sites x where x.id <> old.id and (x.secrets_prefix = n->>'secrets_prefix' or upper(x.id) = upper(n->>'secrets_prefix'))) then
      raise exception 'That login prefix belongs to another site.';
    end if;
    return new;
  end if;
  foreach c in array array['id','domain','type','wp_base','secrets_prefix','gsc_property','ftp_protocol','ftp_port','ftp_root','blog_path','template_url','reviewer_required','reviewer_name'] loop
    if n->>c is distinct from o->>c then raise exception 'Only the site owner can change "%".', c; end if;
  end loop;
  return new;
end $$;
drop trigger if exists sites_guard_sensitive_t on sites;
create trigger sites_guard_sensitive_t before update on sites for each row execute function sites_guard_sensitive();

-- 4. Credentials vault ----------------------------------------------------------------
-- ciphertext = 'v1.' || base64url(nonce12 || AES-256-GCM(ciphertext+tag)); the GCM "additional data" is '<site_id>|<kind>',
-- so a row copied to another site or kind will not decrypt. Master key lives ONLY in env SEO_VAULT_KEY (never in the DB).
create table if not exists site_credentials (
  site_id      text not null references sites(id) on delete cascade,
  kind         text not null check (kind in ('wp_user','wp_app_password','ftp_host','ftp_user','ftp_password')),
  ciphertext   text not null,
  key_version  int  not null default 1,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  updated_by   uuid,
  last_test_at timestamptz,
  last_test_ok boolean,
  last_test_msg text,
  primary key (site_id, kind)
);
alter table site_credentials enable row level security;
do $$ declare p record; begin
  for p in select policyname from pg_policies where schemaname='public' and tablename='site_credentials' loop execute format('drop policy %I on site_credentials', p.policyname); end loop;
end $$;
-- No policy at all: browsers (anon or signed-in) can neither read nor write this table. Only the service role can.
revoke all on site_credentials from anon, authenticated;
grant all on site_credentials to service_role;

-- What the browser may see: which secrets are saved and whether the last test passed. Never the value.
create or replace function credential_status(p_site text)
  returns table(kind text, updated_at timestamptz, last_test_at timestamptz, last_test_ok boolean, last_test_msg text)
  language sql stable security definer set search_path = public as
  $$ select c.kind, c.updated_at, c.last_test_at, c.last_test_ok, c.last_test_msg
       from site_credentials c where c.site_id = p_site and is_site_member(p_site) $$;
revoke all on function credential_status(text) from public, anon;
grant execute on function credential_status(text) to authenticated;

create table if not exists vault_audit (
  id bigserial primary key, site_id text, kind text, action text not null, actor uuid, ok boolean, created_at timestamptz not null default now()
);
alter table vault_audit enable row level security;
revoke all on vault_audit from anon, authenticated;
grant all on vault_audit to service_role;
grant usage, select on sequence vault_audit_id_seq to service_role;   -- service role only; holds no secrets, only who/what/when
