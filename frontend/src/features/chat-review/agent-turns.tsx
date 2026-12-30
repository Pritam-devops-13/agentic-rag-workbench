import { whenText, type AgentTurn, type WorkspaceChatDetail, workspaceChatMember } from "@/lib/chat-review";

/** What a workspace owner is shown of a chat: only the answers of the workspace's own agents, each with the question it
 *  answered. The server's notice about what is left out is shown with it. */
export function AgentTurns({ chat }: { chat: WorkspaceChatDetail }) {
  return (
    <div className="review-transcript">
      <header>
        <h2>Chat of {workspaceChatMember(chat)}</h2>
        {chat.notice && <p className="review-transcript__notice" role="note">{chat.notice}</p>}
      </header>
      <ol className="review-turns" aria-label="Answers of this workspace's agents">
        {chat.turns.map((turn: AgentTurn) => (
          <li key={turn.seq}>
            <article className="review-turn" aria-label={`Answer ${turn.seq} from ${turn.agent}`}>
              <p className="review-turn__meta"><strong>{turn.agent}</strong> <time dateTime={turn.created_at}>{whenText(turn.created_at)}</time></p>
              <div className="review-turn__part"><span className="review-turn__who">Question</span><p>{turn.question ?? "The question is not available."}</p></div>
              <div className="review-turn__part"><span className="review-turn__who">Answer</span><p>{turn.answer}</p></div>
            </article>
          </li>
        ))}
      </ol>
    </div>
  );
}
