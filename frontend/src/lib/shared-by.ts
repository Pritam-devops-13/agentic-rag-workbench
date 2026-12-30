import type { Conversation } from "@/lib/types";

/** Who shared a conversation with the caller: the name, else the e-mail, else "A colleague". */
export function sharedByName(conversation: Pick<Conversation, "owner_name" | "owner_email">): string {
  return conversation.owner_name?.trim() || conversation.owner_email?.trim() || "A colleague";
}

/** What the caller was given on it ("Can edit" / "Can view"), or null when the server did not say. */
export function roleText(role: Conversation["my_role"]): string | null {
  return role === "editor" ? "Can edit" : role === "viewer" ? "Can view" : null;
}

/** Whether the server marked this as someone else's conversation shared with the caller. */
export function isSharedWithMe(conversation: Pick<Conversation, "owner_name" | "owner_email" | "my_role">): boolean {
  return Boolean(conversation.owner_name || conversation.owner_email || conversation.my_role);
}
