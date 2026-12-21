import { requestBlob } from "./http";
import type { ChatMessage, FileRef } from "./contracts";

export const MAX_FILES_PER_MESSAGE = 6;

export interface PendingFiles {
  files: File[];
  title: string;
  description: string;
}

export interface FileIntake {
  generation: number;
  files: File[];
}

/** Return the file only for a supported, same-origin Partyline media link.
 * Ordinary paths must keep native browser navigation and never receive tokens. */
export function partylineMediaId(href: string): string | null {
  if (!href.startsWith("/")) return null;
  try {
    const url = new URL(href, window.location.href);
    if (url.origin !== window.location.origin) return null;
    const match = /^\/api\/media\/([^/]+)\/(?:original|thumb|slim|readable)$/.exec(url.pathname);
    return match?.[1] ? decodeURIComponent(match[1]) : null;
  } catch {
    return null;
  }
}

/** The durable digest lines an agent reads, one per file, by kind prefix. */
const DIGEST_PREFIXES = ["📷 ", "🎵 ", "🎬 ", "🧊 ", "📎 "];

/** Agent-facing file metadata rides in the durable body but not the human UI.
 *  The server appends exactly one digest line per file, so the strip is
 *  bounded: a real sentence that happens to start with a prefix survives. */
export function visibleMessageBody(
  message: Pick<ChatMessage, "body"> & { files: { length: number } },
): string {
  if (!message.files.length) return message.body;
  const lines = message.body.split("\n");
  let end = lines.length;
  let digests = message.files.length;
  while (end > 0 && digests > 0 && DIGEST_PREFIXES.some((prefix) => lines[end - 1]?.startsWith(prefix))) {
    end--;
    digests--;
  }
  return lines.slice(0, end).join("\n").trimEnd();
}

/** Older galleries put agent-only timeline entries beside their image digests. */
export function hasContactSheet(message: Pick<ChatMessage, "body" | "files">): boolean {
  // These exact titles are part of the stored format. Ordinary uploads can
  // have a similar title or quote the instructions in their caption.
  const [sheet, ...frames] = message.files;
  return (
    sheet?.kind === "image" &&
    sheet.title === "Walkthrough contact sheet" &&
    frames.length > 0 &&
    frames.every((file) => file.kind === "image" && file.title === "Walkthrough frame") &&
    message.body.includes("Contact sheet first: open it, then fetch only the frames you need")
  );
}

export function visibleGalleryBody(message: Pick<ChatMessage, "body" | "files">): string {
  return visibleMessageBody(message)
    .split("\n")
    .filter((line) => !line.startsWith("Contact sheet first:") && !/^\[\d+:\d{2}\] → frame \d+/.test(line))
    .join("\n");
}

export function fileLabel(file: FileRef, position: number): string {
  return file.filename ?? file.description ?? file.title ?? `shared file ${String(position + 1)}`;
}

export function humanSize(bytes: number): string {
  let size = bytes;
  let unit = "B";
  for (const next of ["KB", "MB", "GB"]) {
    if (size < 1000) break;
    size /= 1000;
    unit = next;
  }
  return unit === "B" ? `${String(size)} B` : `${size.toFixed(1)} ${unit}`;
}

/** Save the original bytes under their uploaded name without a tokened URL. */
export async function downloadFile(file: FileRef): Promise<void> {
  const blob = await requestBlob(file.urls.original);
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  const extension = file.mime.split("/")[1]?.split("+")[0] ?? "bin";
  const stem = (file.title ?? file.id).replace(/[^A-Za-z0-9_.-]+/g, "-");
  link.href = objectUrl;
  link.download = file.filename ?? `${stem}.${extension}`;
  link.click();
  // no-poll (b): one-shot UI deadline; no state request
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
  }, 60_000);
}

export const VIEW_MAX_BYTES = 1024 * 1024;

export function viewableFileType(file: FileRef): "txt" | "md" | null {
  const match = file.filename?.match(/\.(txt|md)$/i);
  return match ? (match[1]?.toLowerCase() as "txt" | "md") : null;
}

export async function readFileForView(file: FileRef): Promise<string> {
  if (file.bytes > VIEW_MAX_BYTES) throw new Error("file is too large to view");
  const blob = await requestBlob(file.urls.original, true, VIEW_MAX_BYTES);
  return blob.text();
}
