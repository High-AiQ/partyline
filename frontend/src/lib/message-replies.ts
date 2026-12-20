import { isLive } from "./attachments";
import type { Attachment, ChatMessage } from "./contracts";
import { fileLabel, visibleMessageBody } from "./files";

export function replySnippet(message: ChatMessage): string {
  const file = message.files[0];
  const text = visibleMessageBody(message).trim() || (file ? fileLabel(file, 0) : "Attachment");
  const chars = Array.from(text.replace(/\s+/g, " "));
  return chars.length > 150 ? chars.slice(0, 149).join("").trimEnd() + "…" : chars.join("");
}

export function wakesAuthor(target: ChatMessage, body: string, attachments: Attachment[]): boolean {
  if (target.sender_type !== "agent" || /(?:^|[^\w])@!?[a-z0-9]/i.test(body)) return false;
  const live = attachments.filter(isLive).map((a) => a.name.toLowerCase());
  const addresses = body.matchAll(/^[ \t]*([a-z0-9][\w.-]*)[ \t]*[:,](?=\s)/gim);
  for (const [, name] of addresses) {
    if (name && live.includes(name.toLowerCase())) return false;
  }
  return live.includes(target.sender.toLowerCase());
}
