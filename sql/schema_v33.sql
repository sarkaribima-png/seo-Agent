-- v33 owner: how many posts per week. Safe to re-run.
create table if not exists site_settings_owner (
  site_id text primary key references sites(id) on delete cascade,
  max_posts_per_week int not null default 3 check (max_posts_per_week between 1 and 14),
  posts_per_day_cap int not null default 1 check (posts_per_day_cap between 1 and 5),
  review_capacity_per_week int,
  updated_at timestamptz not null default now()
);
alter table site_settings_owner add column if not exists posts_per_day_cap int not null default 1;
alter table site_settings_owner add column if not exists review_capacity_per_week int;
alter table site_settings_owner add column if not exists updated_at timestamptz not null default now();
alter table site_settings_owner enable row level security;
drop policy if exists "auth read owner settings" on site_settings_owner;
create policy "auth read owner settings" on site_settings_owner for select to authenticated using (true);
drop policy if exists "auth insert owner settings" on site_settings_owner;
create policy "auth insert owner settings" on site_settings_owner for insert to authenticated with check (max_posts_per_week between 1 and 14);
drop policy if exists "auth update owner settings" on site_settings_owner;
create policy "auth update owner settings" on site_settings_owner for update to authenticated using (true) with check (max_posts_per_week between 1 and 14);

-- Owner screens (Today / Plan) read and update content_plan (created by schema_v32). Allow signed-in owner to do that
-- only if v32 has not already set its own policies.
do $$ begin
  if to_regclass('public.content_plan') is not null then
    execute 'alter table content_plan enable row level security';
    if not exists (select 1 from pg_policies where tablename='content_plan' and cmd='SELECT') then
      execute 'create policy "auth read plan" on content_plan for select to authenticated using (true)'; end if;
    if not exists (select 1 from pg_policies where tablename='content_plan' and cmd in ('UPDATE','ALL')) then
      execute 'create policy "auth decide plan" on content_plan for update to authenticated using (status in (''suggested'',''approved'')) with check (status in (''approved'',''skipped'',''changed'',''suggested''))'; end if;
    if not exists (select 1 from pg_policies where tablename='content_plan' and cmd in ('INSERT','ALL')) then
      execute 'create policy "auth add plan" on content_plan for insert to authenticated with check (status = ''suggested'')'; end if;
  end if;
end $$;
