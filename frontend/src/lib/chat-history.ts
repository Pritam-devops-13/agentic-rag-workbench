import type { ChatMessage } from "@/lib/types";

/** The earlier turns to send with a new question: only a question together with the answer it got. A question whose answer
 *  failed has nothing to be remembered by, and an answer with nothing in it is not a turn at all (the server refuses one). */
export function historyFor(messages: ChatMessage[], limit = 12): Array<{ role: "user" | "assistant"; content: string }> {
  const turns: Array<{ role: "user" | "assistant"; content: string }> = [];
  for (let i = 0; i < messages.length; i++) {
    const question = messages[i];
    const answer = messages[i + 1];
    if (question.role !== "user" || question.pending || !question.content.trim()) continue;
    if (!answer || answer.role !== "assistant" || answer.pending || !answer.content.trim()) continue;
    turns.push({ role: "user", content: question.content }, { role: "assistant", content: answer.content });
    i += 1;
  }
  return turns.slice(-limit);
}
