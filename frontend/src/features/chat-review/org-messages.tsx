import { personLabel, whenText, type OrgChatDetail } from "@/lib/chat-review";

/** An administrator's reading of one chat: every message, who said it, and when, with the server's notice. */
export function OrgMessages({ chat }: { chat: OrgChatDetail }) {
  const owner = personLabel(chat.member_name, chat.member_email, chat.member_id);
  return (
    <div className="review-transcript">
      <header>
        <h2>{chat.title}</h2>
        <p className="muted">Chat of {owner}</p>
        {chat.notice && <p className="review-transcript__notice" role="note">{chat.notice}</p>}
      </header>
      <ol className="review-turns" aria-label="Messages of this chat">
        {chat.messages.map((message) => {
          const speaker = message.role === "user" ? (chat.member_name?.trim() || "Member") : message.agent ? `Assistant (${message.agent})` : "Assistant";
          return (
            <li key={message.seq}>
              <article className={`review-turn review-turn--${message.role}`} aria-label={`${speaker}, message ${message.seq}`}>
                <p className="review-turn__meta"><strong>{speaker}</strong> <time dateTime={message.created_at}>{whenText(message.created_at)}</time></p>
                <p>{message.content}</p>
              </article>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
