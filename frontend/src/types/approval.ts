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
  // R3.5: "click" when only an on-screen click may approve this request.
  required_channel?: string | null;
  // R3.5: the plan / rewind / drift / red-line card, formatted server-side
  // by app/card_view.py (display only; not part of the hashed approval).
  card_view?: CardView | null;
}

export type CardBadge = 'runs' | 'asks' | 'refused' | 'later' | 'restores';

export interface CardViewStep {
  n: number | null;
  action: string;
  before: string;
  after: string;
  note: string;
  badge: CardBadge | string;
  badge_text: string;
  red_line: boolean;
  // B1 cherry-pick: can be ticked, the steps it needs (direct), its intent rule
  selectable?: boolean;
  requires?: number[];
  rule?: number | null;
}

export interface CardRuleGroup {
  k: number;
  text: string;
  steps: number[];
}

export interface CardView {
  kind: 'plan' | 'rewind' | 'drift' | 'red_line' | string;
  title: string;
  subtitle: string;
  outcome?: string;
  why?: string;      // demo automation: why the card appeared
  counts: { label: string; n: number }[];
  affected: { label: string; items: string[] }[];
  steps: CardViewStep[];
  red_lines: string[];
  cannot_undo: string[];
  changes: string[];
  left_alone: string[];
  notes: string[];
  approve_label: string;
  cancel_label: string;
  click_only: boolean;
  // B1 cherry-pick (plan cards)
  selectable?: boolean;
  digest?: string;
  total?: number;
  rule_groups?: CardRuleGroup[];
  changes_title?: string;
  // B2 blast radius (plan cards): plain sentences only
  blast?: CardBlast | null;
  // B2 fixes: the highest real step risk, and why the card needs a click
  risk?: string;
  needs_click?: string;
  // B3: the rehearsal's Result panel; step_by_step = one-click approval is off
  result?: CardResult | null;
  step_by_step?: boolean;
  // B4: "Show me another way" (folder-organising cards), the ambiguity offer, and
  // the note after a branch request ("Only one valid way was found.")
  another_way?: boolean;
  another_way_offer?: string;
  branch_note?: string;
  // B4: kind "branches" -- two columns, the differences in plain words
  columns?: CardBranchColumn[];
  differences?: string[];
}

/** B4: one branch of a branch card: its own plan card view plus its result tree. */
export interface CardBranchColumn extends CardView {
  label: 'A' | 'B' | string;
  summary: string;
  tree: { folder: string; count: number; files: string[] }[];
  choose_label: string;
}

export interface CardResultNode {
  path: string;
  name: string;
  depth: number;
  kind: 'dir' | 'file' | string;
  files: number | null;
  listed: boolean;
  mark: '' | 'added' | 'moved' | 'renamed' | string;
  mark_text: string;
  from: string;
}

export interface CardResult {
  title: string;
  status: string;
  banner: string;
  mismatches: string[];
  lines: string[];
  summary: string;
  root: string;
  nodes: CardResultNode[];
  recycled: string[];
  more: number;
  step_by_step: boolean;
  click_only_reason: string;
}

/** B2: what else a plan touches. `not_checked` is never shown as clean. */
export interface CardBlast {
  title: string;
  size: string | null;
  lines: string[];
  not_checked: string[];
  clean: string;
  click_only_reason: string;
  note?: string;
}

/** B1: the steps left ticked on a plan card, sent with Approve. */
export interface PlanSelection {
  selected: number[];
  digest: string;
  // B4: "Choose A/B" on a branch card (digest = that branch's own card digest;
  // selected = the ticked steps inside it, or empty for all of them)
  branch?: 'A' | 'B';
  // B4: "Show me another way" / "show it" -- approves nothing
  anotherWay?: boolean;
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
