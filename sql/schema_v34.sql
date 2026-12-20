-- schema_v34.sql  (status engineer)  idempotent: safe to run more than once
-- One row per thing that happened to a task. The CURRENT status of a task is its newest row (site_id, task).
--   state 'failed'  -> dashboard "Needs attention"      state 'waiting' -> "Waiting: <reason>" (skipped by design, runs by itself later)
--   state 'skipped' -> intentionally not done (e.g. site paused)    state 'ok' -> clears an earlier failed/waiting row
create table if not exists task_status (
  id            bigint generated always as identity primary key,
  site_id       text,
  task          text not null,                 -- module name, optionally ':item' (e.g. publisher, publisher:post:12)
  label         text,                          -- plain "what did not happen", written by seo_agent/failure_reasons.py
  state         text not null check (state in ('ok','waiting','failed','skipped')),
  reason_code   text,                          -- e.g. FTP_SECRET_MISSING, OUTSIDE_WINDOW (see failure_reasons.CODES)
  reason_plain  text,                          -- owner-friendly why
  fix_hint      text,                          -- owner-friendly what to do
  retry_action  text,                          -- /api/content-run command for the Retry button (null = no retry)
  detail        text,                          -- technical text for the web helper (tokens and passwords already removed)
  created_at    timestamptz not null default now()
);
-- re-running on an older copy of the table: add anything missing
alter table task_status add column if not exists label text;
alter table task_status add column if not exists detail text;
alter table task_status add column if not exists retry_action text;
create index if not exists task_status_site_task_idx on task_status (site_id, task, created_at desc);
create index if not exists task_status_state_idx on task_status (state, created_at desc);

alter table task_status enable row level security;
drop policy if exists "auth read task_status" on task_status;
create policy "auth read task_status" on task_status for select to authenticated using (true);
-- Writes come only from the agent (service key, bypasses RLS). The access engineer (schema_v35) narrows the read policy to site_members.

-- Optional housekeeping (run by hand or from a scheduled job): keep 60 days
-- delete from task_status where created_at < now() - interval '60 days';
