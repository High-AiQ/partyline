import { z } from "zod";
import { request } from "./http";

/** What is at risk on one line: the parts of the retirement preview a person needs to see. */
const PreviewGitSchema = z.object({
  unmerged_commits: z.array(z.string()).default([]),
  commits_truncated: z.boolean().default(false),
  tracked: z.object({ count: z.number() }).optional(),
  untracked: z.object({ count: z.number() }).optional(),
});

const PreviewLineSchema = z.object({
  id: z.string(),
  name: z.string(),
  git: PreviewGitSchema.nullable().default(null),
});

export const ErasePreviewSchema = z.object({ lines: z.array(PreviewLineSchema) });
export type ErasePreview = z.infer<typeof ErasePreviewSchema>;

export const EraseResultSchema = z.object({
  ok: z.literal(true),
  purged: z.array(z.string()),
  worktrees_kept: z.array(z.object({ id: z.string(), reason: z.string() })).default([]),
});
export type EraseResult = z.infer<typeof EraseResultSchema>;

/** The work a delete would destroy, from the same preview a captain reads before retiring a line. */
export function erasePreview(id: string, includeChildren: boolean): Promise<ErasePreview> {
  return request(
    `/api/conversations/${encodeURIComponent(id)}/retirement-preview?include_children=${String(includeChildren)}&include_archived=true`,
    { schema: ErasePreviewSchema, fallback: "could not check for unsaved work" },
  );
}

/** Delete a line, and its whole subtree when asked, for good. */
export function eraseConversation(id: string, includeChildren: boolean): Promise<EraseResult> {
  return request(
    `/api/conversations/${encodeURIComponent(id)}/erase${includeChildren ? "?include_children=true" : ""}`,
    { schema: EraseResultSchema, method: "DELETE", fallback: "could not delete line" },
  );
}
