import React, { useEffect, useState } from 'react';
import { ApprovalRequestInfo, PlanSelection } from '../types/approval';
import { approveRequest, approveSelection, cancelTask, denyRequest, listApprovals, resumeTask } from '../services/api';
import { ApprovalCard } from './ApprovalCard';

// One approval queue for every ARK window (P1.5). The console used to show
// only the approvals for tasks it submitted itself; this panel lists every
// pending approval on the shared backend -- including ones raised by the
// tray assistant's voice commands -- that isn't already shown inline in the
// chat. Approve/Deny are the same human clicks as the inline card: approve
// then resume the task, or deny then cancel it. Nothing is ever approved
// without a click here.

interface PendingApprovalsPanelProps {
  excludeIds: string[];
  /** Tasks this chat already shows: their approvals appear inline (and a card the
   * chat just answered or replaced may still be "pending" until the next poll). */
  excludeTaskIds?: string[];
  pollMs?: number;
}

export const PendingApprovalsPanel: React.FC<PendingApprovalsPanelProps> = ({ excludeIds, excludeTaskIds = [], pollMs = 3000 }) => {
  const [pending, setPending] = useState<ApprovalRequestInfo[]>([]);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const items = await listApprovals('pending');
        if (!cancelled) setPending(items);
      } catch {
        /* backend restarting: keep the last list, try again next tick */
      }
    };
    load();
    const timer = setInterval(load, pollMs);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [pollMs]);

  const visible = pending.filter((a) => !excludeIds.includes(a.approval_id) && !excludeTaskIds.includes(a.task_id));
  if (visible.length === 0) return null;

  const drop = (approvalId: string) => setPending((prev) => prev.filter((a) => a.approval_id !== approvalId));

  const handleApprove = async (approvalId: string, reason?: string, selection?: PlanSelection) => {
    if (selection) {
      // B1: some steps unticked. The server narrows the plan; if nothing the
      // user saw changed it is approved and we resume on the NEW card's id,
      // otherwise the new card shows up on the next poll.
      const out = await approveSelection(approvalId, selection, reason);
      drop(approvalId);
      if (out.approved) await resumeTask(out.task_id, out.approval_id);
      else setPending((prev) => [...prev.filter((a) => a.approval_id !== out.approval_id), out.approval]);
      return;
    }
    const resp = await approveRequest(approvalId, reason);
    drop(approvalId);
    await resumeTask(resp.task_id, approvalId);
  };

  const handleDeny = async (approvalId: string, reason?: string) => {
    const resp = await denyRequest(approvalId, reason);
    drop(approvalId);
    await cancelTask(resp.task_id, reason || 'Denied in the ARK window');
  };

  return (
    <section className="pending-approvals-panel" aria-label="Pending approvals">
      <h2 className="pending-approvals-title">Waiting for your approval</h2>
      <p className="pending-approvals-hint">From the tray assistant or another ARK window.</p>
      {visible.map((approval) => (
        <ApprovalCard key={approval.approval_id} approval={approval} onApprove={handleApprove} onDeny={handleDeny} />
      ))}
    </section>
  );
};
