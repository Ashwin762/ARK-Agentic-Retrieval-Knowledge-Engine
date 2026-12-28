import { ApprovalRequestInfo } from './approval';

export type MessageRole = 'user' | 'assistant';

/**
 * Live state for a message that's being handled by the real Agent
 * Runtime (a tool-shaped goal) instead of the old orchestrator chat
 * path. Rendered inline in MessageBubble -- no separate approvals
 * section anywhere else on the page.
 */
export interface AgentTaskUIState {
  taskId: string;
  statusLine: string;
  isTerminal: boolean;
  pendingApproval?: ApprovalRequestInfo | null;
  deniedByPolicy?: string | null;
}

export interface TraceEvent {
  stage: string;
  detail?: string;
  elapsed?: number;
}

export interface EvidenceItem {
  source_type: 'document' | 'web' | string;
  title?: string | null;
  url?: string | null;
  snippet?: string | null;
  chunk_index?: number | null;
  pages?: number[];
}

export interface VerificationMetrics {
  confidence?: number | null;
  faithfulness?: number | null;
  relevance?: number | null;
  completeness?: number | null;
  passed?: boolean | null;
}

export interface KnowledgeGapInfo {
  detected: boolean;
  message?: string | null;
}

export interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  category?: string | null;
  routingReason?: string | null;
  confidence?: number | null;
  evidence?: EvidenceItem[];
  verification?: VerificationMetrics | null;
  knowledgeGap?: KnowledgeGapInfo | null;
  generatedFiles?: string[];
  metadata?: Record<string, any>;
  trace?: TraceEvent[];
  timestamp: string;
  isStreaming?: boolean;
  isError?: boolean;
  agentTask?: AgentTaskUIState | null;
  runDone?: import('../utils/runSummary').RunDone | null;
  // Research with ARK: the sourced briefing
  research?: import('../services/api').ResearchResult | null;
  // demo automation: a typed or spoken automation, shown back for a click on Save
  automationDraft?: import('../services/settingsApi').AutomationDraft | null;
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
  evidence?: EvidenceItem[];
  verification?: VerificationMetrics | null;
  knowledge_gap?: KnowledgeGapInfo | null;
  metadata?: Record<string, any>;
  trace?: TraceEvent[];
  error?: string | null;
}
