-- Run once in the Supabase SQL editor (or `psql`). The `jobs` table is managed outside
-- the declarative schema in `schemas/`, so this file is deliberately not in that folder.
--
-- Apply this BEFORE deploying the frontend that calls `enqueue_job_limited`.

-- Insert a queued job unless the user already has `p_max_active` queued or running.
-- The per-user advisory lock makes the count and the insert one step, so two quick
-- requests cannot both pass the limit.
create or replace function public.enqueue_job_limited(
  p_kind text,
  p_payload jsonb,
  p_user_id uuid,
  p_max_active integer default 3
) returns uuid
language plpgsql
as $$
declare
  active integer;
  new_id uuid;
begin
  perform pg_advisory_xact_lock(hashtextextended(p_user_id::text, 0));

  select count(*) into active
  from public.jobs
  where status in ('queued', 'running')
    and input ->> 'user_id' = p_user_id::text;

  if active >= p_max_active then
    raise exception 'rate_limit' using errcode = 'P0001';
  end if;

  insert into public.jobs (kind, status, input)
  values (p_kind, 'queued', p_payload || jsonb_build_object('user_id', p_user_id))
  returning id into new_id;

  return new_id;
end;
$$;

-- Only the server (service role) may enqueue.
revoke all on function public.enqueue_job_limited(text, jsonb, uuid, integer)
  from public, anon, authenticated;
grant execute on function public.enqueue_job_limited(text, jsonb, uuid, integer)
  to service_role;
