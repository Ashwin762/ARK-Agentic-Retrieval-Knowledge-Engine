// Settings window + first-run wizard API (api/settings_api.py, P2).
// Every write sends X-ARK-Settings: 1 (forces a CORS preflight, so only the
// ARK console origin can change settings). The Groq key is only ever sent to
// /llm-key and is never read back.
import { browserApiBase } from './apiBase';

const BASE = `${browserApiBase()}/api/v1/settings`;
const WRITE_HEADERS = { 'Content-Type': 'application/json', 'X-ARK-Settings': '1' };

export interface AssistantSettings {
  hotkey: string;
  wake_word_enabled: boolean;
  wakeword_model: string;
  wake_threshold: number;
  tts_engine: string;
  tts_voice: string;
  tts_rate: number;
  stt_provider: string;
}

export interface WatchedFolder {
  path: string;
  label: string;
}

export interface KnownApp {
  id: string;
  label: string;
  paths: string[];
}

export interface AppSettings {
  first_run_complete: boolean;
  assistant: AssistantSettings;
  voices: string[];
  watched_folders: WatchedFolder[];
  known_apps: KnownApp[];
  llm: { provider: 'groq' | 'ollama'; ollama_base_url: string; ollama_model: string; groq_key_set: boolean };
  google: { enabled: boolean; connected: boolean };
  rehearse_plans?: RehearseMode;
}

// B3: "Rehearse plans before showing them"
export type RehearseMode = 'automatic' | 'always' | 'never';

export async function setRehearseMode(mode: RehearseMode): Promise<{ rehearse_plans: RehearseMode }> {
  return checkDetail(await fetch(`${BASE}/rehearsal`, {
    method: 'PUT', headers: WRITE_HEADERS, body: JSON.stringify({ mode }),
  }));
}

export interface PolicyRow {
  tool: string;
  capability: string;
  risk: string;
  decision: string;
}

async function check(response: Response): Promise<any> {
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || body.error || `HTTP ${response.status}`);
  }
  return response.json();
}

export async function getAppSettings(): Promise<AppSettings> {
  return check(await fetch(`${BASE}/app`));
}

export async function saveAppSettings(changes: Record<string, unknown>): Promise<AppSettings> {
  return check(await fetch(`${BASE}/app`, { method: 'PUT', headers: WRITE_HEADERS, body: JSON.stringify(changes) }));
}

export async function saveGroqKey(key: string): Promise<{ groq_key_set: boolean }> {
  return check(await fetch(`${BASE}/llm-key`, { method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify({ key }) }));
}

export async function removeGroqKey(): Promise<{ groq_key_set: boolean }> {
  return check(await fetch(`${BASE}/llm-key`, { method: 'DELETE', headers: WRITE_HEADERS }));
}

export async function getPolicy(): Promise<{ editable: false; tools: PolicyRow[] }> {
  return check(await fetch(`${BASE}/policy`));
}

// ── Permissions (S1) ────────────────────────────────────────────────────
export type PermDecision = 'allow' | 'ask' | 'deny';
export type ScopeKind = 'folders' | 'apps' | 'sites';

export interface PermEntry {
  decision: PermDecision;
  max_risk?: 'low' | 'medium' | 'high';
  scope_required?: boolean;
  folders?: string[];
  apps?: string[];
  sites?: string[];
}

export interface PermRow {
  capability: string;
  label: string;
  group: string;
  scope_kind: ScopeKind | null;
  default: PermDecision;
  preset: PermEntry | null;
  user: PermEntry | null;
  effective: PermEntry | null;
  locked: 'F1' | 'F2' | null;
  lock_reason: string | null;
  tools: { tool: string; risk: string; experimental?: boolean }[];
}

export interface Grant {
  id: string;
  capability: string;
  scope_kind: ScopeKind;
  values: string[];
  minutes: number;
  until_quit: boolean;
  remaining_seconds: number;
}

export interface PermissionsView {
  profile: string;
  profiles: { id: string; label: string }[];
  capabilities: PermRow[];
  status: { tampered: boolean; message: string | null; source: string };
  rejected: string[];
  updated_at: string | null;
  floor: { rule: string; text: string }[];
  grants: Grant[];
  grant_minutes: number[];
}

export interface PolicyChange { capability: string; label?: string; from: string; to: string }

async function checkDetail(response: Response): Promise<any> {
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const d = body.detail;
    const text = d && typeof d === 'object' && Array.isArray(d.problems) ? d.problems.join(' ') : d || body.error;
    throw new Error(text || `HTTP ${response.status}`);
  }
  return response.json();
}

export async function getPermissions(): Promise<PermissionsView> {
  return checkDetail(await fetch(`${BASE}/permissions`));
}

// Step 1: the confirmation dialog gets a summary and a one-time token.
export async function confirmPermissions(profile: string, capabilities: Record<string, PermEntry>):
  Promise<{ confirm_token: string; changes: PolicyChange[]; loosening: boolean; expires_in: number }> {
  return checkDetail(await fetch(`${BASE}/permissions/confirm`, {
    method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify({ profile, capabilities }),
  }));
}

// Step 2: save exactly what was confirmed.
export async function savePermissions(profile: string, capabilities: Record<string, PermEntry>, confirmToken: string):
  Promise<PermissionsView> {
  return checkDetail(await fetch(`${BASE}/permissions`, {
    method: 'PUT', headers: WRITE_HEADERS, body: JSON.stringify({ profile, capabilities, confirm_token: confirmToken }),
  }));
}

export async function createGrant(capability: string, values: string[], minutes: number): Promise<Grant> {
  return checkDetail(await fetch(`${BASE}/permissions/grants`, {
    method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify({ capability, values, minutes }),
  }));
}

export async function revokeGrant(id: string): Promise<{ revoked: string }> {
  return checkDetail(await fetch(`${BASE}/permissions/grants/${encodeURIComponent(id)}`, {
    method: 'DELETE', headers: WRITE_HEADERS,
  }));
}

// A click on Approve in this window. Goes through the window-only route
// (X-ARK-Settings + this window's Origin), recorded as an on-screen click.
export async function approveFromWindow(approvalId: string, reason?: string): Promise<any> {
  return checkDetail(await fetch(`${BASE}/approvals/${encodeURIComponent(approvalId)}/approve`, {
    method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify({ reason }),
  }));
}

// ── Ledger / Activity (R1) ──────────────────────────────────────────────
export interface LedgerDiff {
  kind: 'file' | 'window' | 'setting' | 'other';
  program?: string;
  setting?: string;
  before: Record<string, any>;
  after: Record<string, any>;
}

export interface LedgerRow {
  id: string;
  timestamp: number;
  source: 'audit' | 'journal';
  tool_name: string;
  capability: string;
  risk: string | null;
  decision: string | null;
  approval_channel: string | null;
  result: string | null;
  origin: string | null;
  tainted: boolean | null;
  task_id: string | null;
  undo_id: string | null;
  summary: string | null;
  reversible: boolean;
  undo_state: string;
  diff: LedgerDiff | null;
  rewind_id?: string | null;
}

export interface ChainStatus { intact: boolean; entries: number; checked: number; broken_at: number | null }

export interface LedgerView {
  rows: LedgerRow[];
  audit_chain: ChainStatus;
  audit_text: string;
  journal: { entries: number; bytes: number; oldest: number | null; retention_days: number;
             max_entries: number; max_bytes: number; chain: ChainStatus };
  journal_text: string;
}

export async function getLedger(filters: { since?: number; task_id?: string; origin?: string } = {}): Promise<LedgerView> {
  const q = new URLSearchParams();
  if (filters.since) q.set('since', String(filters.since));
  if (filters.task_id) q.set('task_id', filters.task_id);
  if (filters.origin) q.set('origin', filters.origin);
  return checkDetail(await fetch(`${BASE}/ledger?${q.toString()}`));
}

export async function setUndoRetention(days: number): Promise<any> {
  return checkDetail(await fetch(`${BASE}/ledger/retention`, {
    method: 'PUT', headers: WRITE_HEADERS, body: JSON.stringify({ days }),
  }));
}

// Starts the normal undo_action flow for one action; the reversal itself may
// still need an approval (click), like the original action.
export async function undoFromLedger(undoId: string): Promise<any> {
  return checkDetail(await fetch(`${BASE}/ledger/${encodeURIComponent(undoId)}/undo`, {
    method: 'POST', headers: WRITE_HEADERS,
  }));
}

// R2: start a rewind from the Activity page. The plan is built in code; the
// returned task waits for the run_rewind card, which only a click confirms.
export type RewindScope =
  | { scope: 'since'; since: number }
  | { scope: 'request'; task_id: string }
  | { scope: 'conversation'; conversation_id: string }
  | { scope: 'redo'; rewind_id: string };

export async function startRewind(body: RewindScope): Promise<any> {
  return checkDetail(await fetch(`${BASE}/rewind`, { method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify(body) }));
}

export async function getWakeEvents(since: number): Promise<{ events: { time: number; score: number }[] }> {
  return check(await fetch(`${BASE}/wake-events?since=${encodeURIComponent(String(since))}`));
}

export async function exportDiagnostics(includeLogs: boolean): Promise<Blob> {
  const response = await fetch(`${BASE}/diagnostics`, {
    method: 'POST',
    headers: WRITE_HEADERS,
    body: JSON.stringify({ include_logs: includeLogs }),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.blob();
}

export async function clearAllData(): Promise<{ cleared: string[]; restart_required: boolean }> {
  return check(await fetch(`${BASE}/clear-data`, { method: 'POST', headers: WRITE_HEADERS, body: JSON.stringify({ confirm: 'CLEAR' }) }));
}

// Native folder picker in the Electron window; null in a plain browser.
export async function pickFolder(): Promise<string | null> {
  const bridge = (window as any).ark;
  if (bridge && typeof bridge.pickFolder === 'function') {
    return bridge.pickFolder();
  }
  return null;
}
