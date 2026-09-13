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
