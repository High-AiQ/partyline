import { z } from "zod";

export const MessageReplyPreviewSchema = z.object({
  id: z.number().int(),
  sender: z.string(),
  sender_type: z.enum(["human", "agent"]).nullish(),
  preview: z.string(),
  attachment_label: z.string().nullish(),
  unavailable: z.boolean().optional(),
});
export type MessageReplyPreview = z.infer<typeof MessageReplyPreviewSchema>;
