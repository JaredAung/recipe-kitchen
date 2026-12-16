# Worker poller

A small Lambda runs every minute and scales the existing ECS worker service with the jobs queue. It reads the queue directly with `GetQueueAttributes` (waiting, in-flight and delayed messages), so there is no CloudWatch metric delay.

- **Scale out:** `ceil(backlog / jobs_per_worker)`, capped at `max_workers` (default 3). Each worker runs one job at a time, so the cap also bounds parallel Gemini and ElevenLabs calls.
- **Scale in:** only to 0, after the queue has been empty for `idle_minutes` (default 15). It never shrinks the fleet partway, because lowering the count would let ECS stop a task that is mid-job.
- **Safe to repeat:** setting a desired count is idempotent, so overlapping ticks cannot start extra tasks.

The queue, cluster and service already exist and are only read. Terraform creates the function, its role, the schedule, a log group and one SSM parameter (`/recipe-kitchen/worker/last-busy`) where the poller records when it last saw work.

## Apply order

Several workers are only safe once the race fixes are live, so go in this order:

1. **Database.** In the Supabase SQL editor, run `supabase/jobs-functions.sql`, then this index (the same statement is in `supabase/schemas/recipes.sql`, but do not re-run that whole file against a live database):

   ```sql
   create unique index if not exists recipes_extraction_job_id_key
     on public.recipes ((extraction_meta ->> 'job_id'))
     where extraction_meta ? 'job_id';
   ```

2. **Worker and frontend.** Merge and deploy. The frontend calls `enqueue_job_limited`, so step 1 must come first. The worker's atomic claim needs no schema change.
3. **Poller.** `cd infra && terraform init && terraform plan && terraform apply`. No secrets are involved. State is local and gitignored.

## Cut over from the CloudWatch alarms

The poller replaces the alarms, so remove them once it works. A leftover `scale-in` alarm can set the count to 0 while the poller is trying to keep workers up.

1. Put a test job on the queue. Check `/aws/lambda/recipe-kitchen-worker-poller` for "scaling workers", then that the job succeeds.
2. Delete the alarms, the step-scaling policies and the scalable target (its max capacity of 1 is now obsolete):

   ```bash
   aws cloudwatch delete-alarms --region us-east-1 \
     --alarm-names recipe-kitchen-worker-scale-in recipe-kitchen-worker-scale-out
   for p in scale-in scale-out; do
     aws application-autoscaling delete-scaling-policy --region us-east-1 --service-namespace ecs \
       --resource-id service/cheerful-cat-gzkoma/recipe-kitchen-worker \
       --scalable-dimension ecs:service:DesiredCount --policy-name recipe-kitchen-worker-$p
   done
   aws application-autoscaling deregister-scalable-target --region us-east-1 --service-namespace ecs \
     --resource-id service/cheerful-cat-gzkoma/recipe-kitchen-worker \
     --scalable-dimension ecs:service:DesiredCount
   ```

## Behavior to know

- Worst-case wait for a new job: about 1 minute for the next tick, then about 50 seconds for the task to start.
- A job being processed counts as work, so the idle timer never starts mid-job.
- **How duplicate work is prevented.** The worker claims a job with a conditional update, so when SQS delivers a message twice only one worker runs it. A `running` job touched in the last 5 minutes is treated as a duplicate; older than that, its worker is presumed dead (SQS only redelivers after the 900s visibility timeout) and it is taken over. Saving a recipe is idempotent per job id.
- A job that runs past 5 minutes has no heartbeat. That only matters if a duplicate of its message arrives much later than normal.
- Next step if you scale further: ECS task scale-in protection, so workers could shrink one at a time.
