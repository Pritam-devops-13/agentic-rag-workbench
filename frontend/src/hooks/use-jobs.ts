"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, authenticatedFetch } from "@/lib/api";
import { isActive } from "@/lib/jobs";
import type { Job } from "@/lib/types";

const FAST_MS = 1500; // something is running: every stage change is worth showing
const IDLE_MS = 10000; // nothing running: only notice jobs that started somewhere else
const MAX_BACKOFF_MS = 30000;

type Options = {
  /** Follow only jobs of this type, for example "ingest.document". */
  type: string;
  /** Called once per job, when it reaches COMPLETED, FAILED or CANCELLED. */
  onFinished?: (job: Job) => void;
};

/**
 * Follows the caller's background jobs by polling `GET /jobs?active=true`.
 *
 * The list is cheap to poll: the API answers 304 while nothing changed. A job that drops out of the active
 * list has finished, so its final state is fetched once. Polling pauses while the tab is hidden and slows
 * down when nothing is running. The screens depend only on the returned values, so a push transport (SSE)
 * can replace the polling later without touching them.
 */
export function useJobs({ type, onFinished }: Options) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const known = useRef(new Map<string, Job>());
  const finished = useRef(new Set<string>());
  const etag = useRef<string | null>(null);
  const kickRef = useRef<() => void>(() => {});
  const onFinishedRef = useRef(onFinished);
  useEffect(() => {
    onFinishedRef.current = onFinished;
  });

  const publish = useCallback(() => {
    const newestFirst = [...known.current.values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
    setJobs(newestFirst);
  }, []);

  const merge = useCallback((job: Job) => {
    const existing = known.current.get(job.job_id);
    if (existing && existing.version > job.version) return;
    known.current.set(job.job_id, job);
    // Replayed jobs may reuse an id; notify again when the new attempt finishes.
    if (isActive(job)) finished.current.delete(job.job_id);
    if (!isActive(job) && !finished.current.has(job.job_id)) {
      finished.current.add(job.job_id);
      onFinishedRef.current?.(job);
    }
  }, []);

  /** Follow a job the caller just created (the 202 body of an upload). */
  const track = useCallback(
    (job: Job) => {
      if (job.type !== type) return;
      merge(job);
      publish();
      etag.current = null; // the cached "nothing changed" no longer covers this job
      kickRef.current();
    },
    [type, merge, publish]
  );

  const dismiss = useCallback(
    (jobId: string) => {
      known.current.delete(jobId);
      publish();
    },
    [publish]
  );

  const clearFinished = useCallback(() => {
    for (const job of [...known.current.values()]) if (!isActive(job)) known.current.delete(job.job_id);
    publish();
  }, [publish]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let running = false;
    let stopped = false;
    let failures = 0;

    async function finalState(jobId: string): Promise<Job | null> {
      try {
        const response = await authenticatedFetch(`/jobs/${encodeURIComponent(jobId)}`, { signal });
        return (await response.json()) as Job;
      } catch (caught) {
        if (caught instanceof ApiError && caught.status === 404) return null;
        throw caught;
      }
    }

    /** One look at the server. Returns whether any followed job is still running. */
    async function pollOnce(): Promise<boolean> {
      const headers: Record<string, string> = {};
      if (etag.current) headers["If-None-Match"] = etag.current;
      let active: Job[] | null = null;
      try {
        const response = await authenticatedFetch("/jobs?active=true", { headers, signal });
        etag.current = response.headers.get("ETag");
        active = (await response.json()) as Job[];
      } catch (caught) {
        if (!(caught instanceof ApiError && caught.status === 304)) throw caught;
      }
      if (active) {
        const seen = new Set<string>();
        for (const job of active) {
          if (job.type !== type) continue;
          merge(job);
          seen.add(job.job_id);
        }
        // A job we were following that is no longer active has finished: ask for how it ended.
        for (const job of [...known.current.values()]) {
          if (!isActive(job) || seen.has(job.job_id)) continue;
          const latest = await finalState(job.job_id);
          if (latest) merge(latest);
          else known.current.delete(job.job_id);
        }
        publish();
      }
      return [...known.current.values()].some(isActive);
    }

    async function run() {
      running = true;
      timer = undefined;
      let delay = IDLE_MS;
      try {
        if (document.hidden) return; // the visibilitychange listener resumes polling
        delay = (await pollOnce()) ? FAST_MS : IDLE_MS;
        failures = 0;
      } catch (caught) {
        if (signal.aborted) return;
        if (caught instanceof ApiError && caught.status === 503) {
          stopped = true; // background jobs are off on this deployment: nothing to follow
          return;
        }
        failures += 1;
        delay = Math.min(MAX_BACKOFF_MS, FAST_MS * 2 ** failures);
      } finally {
        running = false;
      }
      if (!signal.aborted && !stopped) timer = setTimeout(() => void run(), delay);
    }

    const kick = () => {
      if (running || stopped || signal.aborted) return;
      clearTimeout(timer);
      void run();
    };
    kickRef.current = kick;
    const onVisibility = () => {
      if (!document.hidden) kick();
    };
    document.addEventListener("visibilitychange", onVisibility);
    queueMicrotask(kick);

    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      kickRef.current = () => {};
    };
  }, [type, merge, publish]);

  return { jobs, track, dismiss, clearFinished };
}
