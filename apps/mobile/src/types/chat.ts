export type MessageRole = "user" | "companion";

export interface ChatMessageItem {
  id: string;
  role: MessageRole;
  text: string;
  createdAt: string;
  imageUrl?: string;
  audioUrl?: string;
  status: string;
  retryTurnId?: string;
}
