-- schema_v32: owner-friendly content plan (plan engine). Run once in the Supabase SQL Editor. Safe to re-run.
create table if not exists content_plan (
  id bigint generated always as identity primary key,
  site_id text not null,
  week_start date,
  publish_date date,
  title text not null,
  primary_keyword text not null,
  post_type text,
  score numeric,
  why jsonb,
  confidence text,
  evidence jsonb,
  status text not null default 'suggested',
  reason text,
  idea_id bigint,
  created_at timestamptz not null default now()
);
-- columns the engine also keeps (added separately so an older/partial table is upgraded too)
alter table content_plan add column if not exists intent text;
alter table content_plan add column if not exists secondary_keywords jsonb default '[]'::jsonb;
alter table content_plan add column if not exists source_url text;
alter table content_plan add column if not exists volume int;
alter table content_plan add column if not exists difficulty int;
alter table content_plan add column if not exists est_traffic int;
alter table content_plan add column if not exists updated_at timestamptz default now();

alter table content_plan drop constraint if exists content_plan_status_check;
alter table content_plan add constraint content_plan_status_check
  check (status in ('suggested','approved','skipped','changed','drafting','in_review','scheduled','published','failed'));
alter table content_plan drop constraint if exists content_plan_confidence_check;
alter table content_plan add constraint content_plan_confidence_check check (confidence is null or confidence in ('High','Medium','Low'));

create index if not exists content_plan_site_week_idx on content_plan (site_id, week_start, publish_date);
create index if not exists content_plan_site_status_idx on content_plan (site_id, status);
-- the same topic cannot be open twice for one site (re-running the planner replaces 'suggested' rows first)
create unique index if not exists content_plan_open_topic_uq on content_plan (site_id, lower(primary_keyword))
  where status in ('suggested','approved','changed','drafting','in_review','scheduled');

alter table content_plan enable row level security;
drop policy if exists "auth read content_plan" on content_plan;
create policy "auth read content_plan" on content_plan for select to authenticated using (true);
-- owners may only decide on a suggestion: approve / skip / change; everything else is written by the agent (service key)
drop policy if exists "auth decide content_plan" on content_plan;
create policy "auth decide content_plan" on content_plan for update to authenticated
  using (status in ('suggested','changed')) with check (status in ('skipped','changed'));

-- Approve from the dashboard in one call: select approve_content_plan_item(<id>);  returns the content_ideas id. Same rule as planner.approve().
-- Creates an idea with status 'approved' only. The writer and the reviewer gate are unchanged.
create or replace function approve_content_plan_item(p_id bigint) returns bigint
language plpgsql security definer set search_path = public as $$
declare it content_plan%rowtype; iid bigint;
begin
  select * into it from content_plan where id = p_id for update;
  if not found then raise exception 'That plan item no longer exists.'; end if;
  if it.idea_id is not null then return it.idea_id; end if;
  if it.status not in ('suggested','changed') then raise exception 'This item is already %.', it.status; end if;
  select id into iid from content_ideas where site_id = it.site_id and lower(primary_keyword) = lower(it.primary_keyword) limit 1;
  if iid is null then
    insert into content_ideas (site_id, title, primary_keyword, secondary_keywords, post_type, intent, source_url, volume, kd, est_traffic, why, status, decided_at)
    values (it.site_id, left(it.title, 200), it.primary_keyword, coalesce(it.secondary_keywords, '[]'::jsonb), it.post_type, it.intent, it.source_url, it.volume, it.difficulty, it.est_traffic,
            left(coalesce(it.why->>'text', ''), 300), 'approved', now()) returning id into iid;
  else
    update content_ideas set status = 'approved', decided_at = now() where id = iid and status in ('suggested','rejected','skipped');
  end if;
  update content_plan set status = 'approved', idea_id = iid, reason = null, updated_at = now() where id = p_id;
  return iid;
end $$;
revoke all on function approve_content_plan_item(bigint) from public;
grant execute on function approve_content_plan_item(bigint) to authenticated;
