export type ApprovalStatus =
  | 'pending'
  | 'approved'
  | 'denied'
  | 'expired'
  | 'cancelled'
  | 'consumed';

export type RiskLevel = 'low' | 'medium' | 'high' | 'critical';

export interface ApprovalRequestInfo {
  approval_id: string;
  task_id: string;
  tool_name: string;
  capability: string;
  risk_level: RiskLevel | string;
  arguments: Record<string, any>;
  action_hash: string;
  reason: string;
  created_at: number;
  expires_at: number;
  status: ApprovalStatus;
  resolved_at?: number | null;
  consumed_at?: number | null;
  resolution_reason?: string | null;
  // Tool-defined, plain-language warning to show the human (joined from the
  // tool registry by the /approvals serializer; not part of the hashed artifact).
  approval_warning?: string | null;
  // Phase 3b: for a run_ui_sequence approval, one human-facing line per action,
  // rendered server-side from the SIGNED discovery references (not planner text).
  sequence_preview?: string[] | null;
}

export interface ApprovalDecisionPayload {
  reason?: string;
  approved_by?: string;
}

export interface TaskResumePayload {
  approval_id: string;
}

export interface TaskCancelPayload {
  reason?: string;
}
