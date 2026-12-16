import "server-only";

import { jsonAccepted } from "@/lib/jobs/http";
import { enqueueJob } from "@/lib/jobs/store";
import type { JobKind } from "@/lib/types/jobs";

export async function enqueueUserJob(
  userId: string,
  kind: Extract<JobKind, "ingest" | "recipe">,
  payload: Record<string, unknown>,
) {
  const jobId = await enqueueJob(kind, payload, userId);
  return jsonAccepted(jobId);
}
