export type MessageRole = 'user' | 'assistant';

export interface SourceItem {
  title?: string;
  url?: string;
  snippet?: string;
  text?: string;
}

export interface TraceEvent {
  stage: string;
  detail?: string;
  elapsed?: number;
}

export interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  category?: string | null;
  confidence?: number | null;
  routingReason?: string | null;
  sources?: Array<string | SourceItem>;
  knowledgeGap?: boolean;
  gapMessage?: string;
  generatedFiles?: string[];
  trace?: TraceEvent[];
  timestamp: string;
  isStreaming?: boolean;
  isError?: boolean;
}

export interface HistoryTurn {
  role: string;
  content: string;
  category?: string | null;
}

export interface ChatApiRequest {
  message: string;
  conversation_history: HistoryTurn[];
}

export interface ChatApiResponse {
  success: boolean;
  message: string;
  category?: string | null;
  routing_reason?: string | null;
  confidence?: number | null;
  metadata?: {
    sources?: Array<string | SourceItem>;
    knowledge_gap?: boolean;
    gap_message?: string;
    sub_questions?: string[];
    transcript?: string;
    duration?: number;
    language?: string;
    generated_files?: string[];
    final_code?: string;
    attempts?: number;
  };
  trace?: TraceEvent[];
  error?: string | null;
}
