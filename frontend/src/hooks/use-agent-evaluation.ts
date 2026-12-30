"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import { JOB_TYPE, jobVersion } from "@/lib/agent-evaluation";
import { isActive } from "@/lib/jobs";
import type { Job } from "@/lib/types";

const POLL_MS = 2000;
const messageOf = (caught: unknown, fallback: string) => (caught instanceof Error ? caught.message : fallback);

/** Starting an evaluation of one agent's version and following it until it ends.
 *
 *  Only the one job this screen started (or found already running when the agent was opened) is followed, with a
 *  single poll of that job; there is no list polling. When it ends, `onFinished` is called once so the screen can
 *  reload the agent and show the new score. The API decides who may evaluate; this carries the calls. */
export function useAgentEvaluation(agent: string | null, onFinished: () => void) {
  // What is followed is remembered with the agent it belongs to, so choosing another agent shows nothing of the last one's
  // job or error without any resetting.
  const [followed, setFollowed] = useState<{ agent: string; job: Job } | null>(null);
  const [failure, setFailure] = useState<{ agent: string; message: string } | null>(null);
  const [starting, setStarting] = useState(false);
  const job = followed && followed.agent === agent ? followed.job : null;
  const error = failure && failure.agent === agent ? failure.message : null;
  const setJob = useCallback((next: Job) => { if (agent) setFollowed({ agent, job: next }); }, [agent]);
  const setError = useCallback((message: string | null) => { setFailure(agent && message ? { agent, message } : null); }, [agent]);
  const finishedRef = useRef(onFinished);
  const reported = useRef<string | null>(null);
  useEffect(() => {
    finishedRef.current = onFinished;
  });

  // Pick up an evaluation of this agent that is already running (started before the page was opened).
  useEffect(() => {
    if (!agent) return;
    let cancelled = false;
    apiRequest<Job[]>(`/jobs?type=${JOB_TYPE}&active=true`)
      .then((jobs) => {
        const running = Array.isArray(jobs) ? jobs.find((item) => jobVersion(item, agent) !== null) : undefined;
        if (!cancelled && running) setJob(running);
      })
      .catch(() => undefined); // not being able to look is not a reason to show an error
    return () => {
      cancelled = true;
    };
  }, [agent, setJob]);

  // Each answer replaces `job` with a new object, which schedules the next look: polling stops when the job has ended.
  useEffect(() => {
    if (!job || !isActive(job)) return;
    const jobId = job.job_id;
    let cancelled = false;
    const timer = setTimeout(() => {
      apiRequest<Job>(`/jobs/${encodeURIComponent(jobId)}`)
        .then((latest) => {
          if (cancelled) return;
          setJob(latest);
          if (!isActive(latest) && reported.current !== latest.job_id) {
            reported.current = latest.job_id;
            finishedRef.current();
          }
        })
        .catch((caught) => {
          if (!cancelled) setError(messageOf(caught, "The evaluation could not be followed."));
        });
    }, POLL_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [job, setJob, setError]);

  const start = useCallback(
    async (version: number, questions: string[]): Promise<boolean> => {
      if (!agent) return false;
      setStarting(true);
      setError(null);
      try {
        const created = await apiRequest<Job>("/jobs", { method: "POST", body: JSON.stringify({ type: JOB_TYPE, params: { agent, version, questions } }) });
        reported.current = null;
        setJob(created);
        return true;
      } catch (caught) {
        setError(messageOf(caught, "The evaluation could not be started."));
        return false;
      } finally {
        setStarting(false);
      }
    },
    [agent, setJob, setError]
  );

  /** The newest questions this organization put to the agent, to start from. */
  const recentQuestions = useCallback(async (): Promise<string[]> => {
    if (!agent) return [];
    try {
      const found = await apiRequest<{ questions: string[] }>(`/agents/${encodeURIComponent(agent)}/recent-questions`);
      return found.questions;
    } catch (caught) {
      setError(messageOf(caught, "The recent questions could not be loaded."));
      return [];
    }
  }, [agent, setError]);

  return { job, starting, error, start, recentQuestions, dismissError: () => setError(null) };
}
