import { Bot } from "lucide-react";
import Link from "next/link";

import { agentRequestHref, awaitsAgentWork, doneText, isFulfilled, subjectText, type AccessRequest } from "@/lib/access-requests";

/** What an administrator sees under an approved agent request: a link to the agents screen to carry it out, or, once it was
 *  carried out, which agent it came to and when. Nothing for any other request. */
export function AgentWork({ request }: { request: AccessRequest }) {
  if (awaitsAgentWork(request)) {
    const build = request.kind === "create_agent";
    return (
      <div className="request-work">
        <Link className="button button--primary" href={agentRequestHref(request)} aria-label={`${build ? "Build" : "Delete"} the agent ${subjectText(request)} for this request`}>
          <Bot size={16} aria-hidden="true" />
          <span>{build ? "Build this agent" : "Delete this agent"}</span>
        </Link>
      </div>
    );
  }
  if (request.status === "approved" && isFulfilled(request)) return <p className="request-work request-work--done">{doneText(request)}</p>;
  return null;
}
