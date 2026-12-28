import React, { useMemo, useState } from 'react';
import { ApprovalRequestInfo, CardBlast, CardBranchColumn, CardResult, CardView, CardViewStep, PlanSelection } from '../types/approval';
import { Requires, tickMessage, toggle, untickMessage } from '../utils/planSelection';

// R3.5: the plan card, the rewind card, the drift pause and the red-line
// pause, rendered from approval.card_view (built once by app/card_view.py so
// this panel and the assistant overlay show the same thing). Nothing here
// shows raw JSON.
//
// B1 cherry-pick: on a plan card every step that can run has a checkbox,
// ticked by default. Unticking a step also unticks the steps that need it;
// ticking a step also ticks what it needs (utils/planSelection.ts, the same
// rules as app/plan_deps.py). Approve then sends the ticked step numbers and
// the card's digest; the server checks the selection again and approves each
// remaining step by its own hash. With everything ticked, Approve is the
// ordinary approval of the card.
//
// B4 branches: a folder-organising card has "Show me another way" (and, when
// the intent validator flagged genuine ambiguity, "There's another reasonable
// way: show it"). A branch card (kind "branches") shows the two ways in two
// columns -- rule lines, the resulting tree folded to folders with counts,
// counts and blast radius -- with the differences in plain words. Picking a
// way is always a click on its Choose button; the other way never runs.

const COLLAPSED = 6;

interface PlanCardProps {
  approval: ApprovalRequestInfo;
  view: CardView;
  isSubmitting: boolean;
  isExpired: boolean;
  error: string | null;
  onApprove: (selection?: PlanSelection) => void;
  onCancel: () => void;
}

interface StepRowProps {
  step: CardViewStep;
  tickable: boolean;
  ticked: boolean;
  onTick: (n: number, on: boolean) => void;
}

const StepRow: React.FC<StepRowProps> = ({ step, tickable, ticked, onTick }) => (
  <li className={`plan-step${step.red_line ? ' plan-step--red' : ''}${tickable && !ticked ? ' plan-step--off' : ''}`}>
    {tickable && (
      <input
        type="checkbox"
        className="plan-step-check"
        checked={ticked}
        disabled={!step.selectable}
        aria-label={`Step ${step.n}: ${step.action}`}
        data-step={step.n ?? ''}
        onChange={(e) => step.n != null && onTick(step.n, e.target.checked)}
      />
    )}
    <span className="plan-step-n">{step.n ?? ''}</span>
    <span className="plan-step-body">
      <span className="plan-step-action">{step.action}</span>
      {(step.before || step.after) && (
        <span className="plan-step-move">
          {step.before && <span className="plan-step-before">{step.before}</span>}
          {step.before && step.after && <span className="plan-step-arrow" aria-label="becomes"> → </span>}
          {step.after && <span className="plan-step-after">{step.after}</span>}
        </span>
      )}
      {step.note && <span className="plan-step-note">{step.note}</span>}
    </span>
    {step.red_line && <span className="plan-badge plan-badge--red">red line</span>}
    {tickable && !ticked && step.selectable ? (
      <span className="plan-badge plan-badge--skip">won't run</span>
    ) : (
      <span className={`plan-badge plan-badge--${step.badge}`}>{step.badge_text}</span>
    )}
  </li>
);

const ListSection: React.FC<{ title: string; items: string[]; tone?: string }> = ({ title, items, tone }) =>
  items.length === 0 ? null : (
    <div className={`plan-section${tone ? ` plan-section--${tone}` : ''}`}>
      <div className="plan-section-title">{title}</div>
      <ul>
        {items.map((t, i) => (
          <li key={i}>{t}</li>
        ))}
      </ul>
    </div>
  );

// B3: the rehearsal's Result panel -- the folder tree after the plan, folded
// to folders with file counts (click a folder to open it); new, moved and
// renamed items are marked, recycled ones are listed under the Recycle Bin.
const ResultPanel: React.FC<{ result: CardResult }> = ({ result }) => {
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const [binOpen, setBinOpen] = useState(false);
  const changesUnder = useMemo(() => {
    const out: Record<string, number> = {};
    for (const n of result.nodes) {
      if (!n.mark) continue;
      const parts = n.path.split('/');
      for (let k = 1; k < parts.length; k++) {
        const key = parts.slice(0, k).join('/');
        out[key] = (out[key] || 0) + 1;
      }
    }
    return out;
  }, [result.nodes]);
  const visible = result.nodes.filter((n) => {
    const parts = n.path.split('/');
    for (let k = 1; k < parts.length; k++) if (!open.has(parts.slice(0, k).join('/'))) return false;
    return true;
  });
  const toggle = (path: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  return (
    <div className={`plan-result${result.banner ? ' plan-result--mismatch' : ''}`} data-section="result">
      <div className="plan-section-title">
        {result.title}
        {result.summary ? <span className="plan-result-summary"> · {result.summary}</span> : null}
      </div>
      <div className="plan-result-status">{result.status}</div>
      {result.lines.map((t, i) => (
        <div key={i} className="plan-result-line">{t}</div>
      ))}
      {result.nodes.length > 0 && (
        <ul className="plan-tree" role="tree">
          {visible.map((n) => {
            const isDir = n.kind === 'dir';
            const isOpen = open.has(n.path);
            const inside = changesUnder[n.path] || 0;
            return (
              <li
                key={n.path}
                role="treeitem"
                aria-expanded={isDir ? isOpen : undefined}
                className={`plan-tree-node plan-tree-node--${isDir ? 'dir' : 'file'}${n.mark ? ` plan-tree-node--${n.mark}` : ''}`}
                style={{ paddingLeft: `${n.depth * 16 + 4}px` }}
                data-path={n.path}
              >
                {isDir ? (
                  <button type="button" className="plan-tree-toggle" onClick={() => toggle(n.path)}>
                    <span className="plan-tree-caret">{isOpen ? '▾' : '▸'}</span>
                    <span className="plan-tree-name">{n.name}</span>
                    <span className="plan-tree-count">
                      {n.listed ? ` ${n.files} file${n.files === 1 ? '' : 's'}` : ' (not opened)'}
                      {!isOpen && inside ? ` · ${inside} change${inside === 1 ? '' : 's'} inside` : ''}
                    </span>
                  </button>
                ) : (
                  <span className="plan-tree-name">{n.name}</span>
                )}
                {n.mark && <span className={`plan-tree-mark plan-tree-mark--${n.mark}`}>{n.mark_text}</span>}
                {n.from && <span className="plan-tree-from"> (was {n.from})</span>}
              </li>
            );
          })}
          {result.recycled.length > 0 && (
            <li className="plan-tree-node plan-tree-node--bin" role="treeitem" aria-expanded={binOpen}>
              <button type="button" className="plan-tree-toggle" onClick={() => setBinOpen((v) => !v)}>
                <span className="plan-tree-caret">{binOpen ? '▾' : '▸'}</span>
                <span className="plan-tree-name">Recycle Bin</span>
                <span className="plan-tree-count"> {result.recycled.length} item{result.recycled.length === 1 ? '' : 's'}</span>
              </button>
            </li>
          )}
          {binOpen &&
            result.recycled.map((p) => (
              <li key={`bin-${p}`} className="plan-tree-node plan-tree-node--recycled" style={{ paddingLeft: '20px' }}>
                <span className="plan-tree-name">{p}</span>
                <span className="plan-tree-mark plan-tree-mark--recycled">recycled</span>
              </li>
            ))}
          {result.more > 0 && <li className="plan-tree-more">and {result.more} more not shown</li>}
        </ul>
      )}
    </div>
  );
};

const BlastSection: React.FC<{ blast?: CardBlast | null }> = ({ blast }) =>
  !blast || !(blast.lines.length > 0 || blast.not_checked.length > 0 || blast.clean) ? null : (
    <div className={`plan-blast${blast.lines.length > 0 ? ' plan-blast--found' : ''}`} data-section="blast">
      <div className="plan-section-title">
        {blast.title}
        {blast.size ? <span className="plan-blast-size"> · {blast.size}</span> : null}
      </div>
      {blast.click_only_reason && <div className="plan-blast-why">{blast.click_only_reason}</div>}
      {blast.lines.length > 0 && (
        <ul className="plan-blast-lines">
          {blast.lines.map((t, i) => (
            <li key={i} className={t.endsWith(':') ? 'plan-blast-head' : undefined}>{t}</li>
          ))}
        </ul>
      )}
      {blast.not_checked.length > 0 && (
        <ul className="plan-blast-unchecked">
          {blast.not_checked.map((t, i) => (
            <li key={i}>{t}</li>
          ))}
        </ul>
      )}
      {blast.clean && <div className="plan-blast-clean">{blast.clean}</div>}
      {blast.note && <div className="plan-blast-note">{blast.note}</div>}
    </div>
  );

// B4: one branch -- its rules (checkboxes to cherry-pick inside it), the folder
// as it will be (folders with counts; click to see the names), counts, blast
// radius and the rehearsal status, and its own Choose button.
const BranchColumn: React.FC<{
  col: CardBranchColumn;
  pending: boolean;
  isSubmitting: boolean;
  onChoose: (selection: PlanSelection) => void;
}> = ({ col, pending, isSubmitting, onChoose }) => {
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const req: Requires = useMemo(() => {
    const out: Requires = {};
    for (const s of col.steps) if (s.n != null && s.selectable) out[s.n] = s.requires || [];
    return out;
  }, [col.steps]);
  const all = useMemo(() => col.steps.filter((s) => s.selectable && s.n != null).map((s) => s.n as number), [col.steps]);
  const [ticked, setTicked] = useState<Set<number>>(() => new Set(all));
  const tickable = pending && !!col.selectable;
  const groups = tickable ? col.rule_groups || [] : [];
  const tickRule = (members: number[], on: boolean) => {
    let next = new Set(ticked);
    for (const n of members) next = toggle(next, n, on, req)[0];
    setTicked(next);
  };
  const count = all.filter((n) => ticked.has(n)).length;
  const partial = tickable && count < all.length;
  const ruleNotes = groups.length ? [] : col.notes.filter((t) => /^\d+\. /.test(t));
  return (
    <div className="plan-branch" data-branch={col.label}>
      <div className="plan-branch-head">
        <span className="plan-branch-label">Way {col.label}</span>
        {col.summary && <span className="plan-branch-summary">{col.summary}</span>}
      </div>
      {groups.length > 0 && (
        <div className="plan-rules">
          {groups.map((g) => {
            const on = g.steps.filter((n) => ticked.has(n)).length;
            return (
              <label key={g.k} className="plan-rule">
                <input
                  type="checkbox"
                  className="plan-rule-check"
                  data-rule={g.k}
                  checked={on === g.steps.length}
                  ref={(el) => {
                    if (el) el.indeterminate = on > 0 && on < g.steps.length;
                  }}
                  onChange={(e) => tickRule(g.steps, e.target.checked)}
                />
                <span>{g.text}</span>
              </label>
            );
          })}
        </div>
      )}
      {ruleNotes.length > 0 && (
        <ul className="plan-branch-rules">
          {ruleNotes.map((t, i) => (
            <li key={i}>{t}</li>
          ))}
        </ul>
      )}
      <ul className="plan-tree plan-branch-tree" role="tree" data-section="branch-tree">
        {col.tree.map((n) => {
          const isOpen = open.has(n.folder);
          return (
            <React.Fragment key={n.folder}>
              <li className="plan-tree-node plan-tree-node--dir" role="treeitem" aria-expanded={isOpen}>
                <button
                  type="button"
                  className="plan-tree-toggle"
                  onClick={() =>
                    setOpen((prev) => {
                      const next = new Set(prev);
                      if (next.has(n.folder)) next.delete(n.folder);
                      else next.add(n.folder);
                      return next;
                    })
                  }
                >
                  <span className="plan-tree-caret">{isOpen ? '▾' : '▸'}</span>
                  <span className="plan-tree-name">{n.folder}</span>
                  <span className="plan-tree-count"> {n.count} file{n.count === 1 ? '' : 's'}</span>
                </button>
              </li>
              {isOpen &&
                n.files.map((f) => (
                  <li key={`${n.folder}/${f}`} className="plan-tree-node plan-tree-node--file" style={{ paddingLeft: '24px' }}>
                    <span className="plan-tree-name">{f}</span>
                  </li>
                ))}
            </React.Fragment>
          );
        })}
      </ul>
      {col.counts.length > 0 && (
        <div className="plan-counts">
          {col.counts.map((c) => (
            <span key={c.label} className="plan-count">
              <strong>{c.n}</strong> {c.label}
            </span>
          ))}
        </div>
      )}
      <BlastSection blast={col.blast} />
      {col.result && (
        <div className={`plan-branch-rehearsal${col.result.banner ? ' plan-result--mismatch' : ''}`}>
          {col.result.banner || col.result.status}
        </div>
      )}
      {col.needs_click && <div className="plan-needs-click">{col.needs_click}</div>}
      {pending && (
        <button
          type="button"
          className="btn-approve plan-choose"
          data-choose={col.label}
          disabled={isSubmitting || (tickable && count === 0)}
          onClick={() =>
            onChoose({
              branch: col.label as 'A' | 'B',
              digest: col.digest || '',
              selected: partial ? all.filter((n) => ticked.has(n)) : [],
            })
          }
        >
          {isSubmitting ? 'Working…' : partial ? `${col.choose_label} (${count} of ${all.length})` : col.choose_label}
        </button>
      )}
    </div>
  );
};

const BranchesCard: React.FC<PlanCardProps> = ({ approval, view, isSubmitting, isExpired, error, onApprove, onCancel }) => {
  const pending = approval.status === 'pending' && !isExpired;
  const risk = String(view.risk || approval.risk_level).toLowerCase();
  return (
    <div className={`plan-card plan-card--branches approval-card-${approval.status}`} data-card-kind="branches">
      <div className="plan-card-head">
        <div>
          <h4 className="plan-card-title">{view.title}</h4>
          {view.subtitle && <p className="plan-card-subtitle">{view.subtitle}</p>}
        </div>
        <div className="plan-card-tags">
          <span className={`risk-badge risk-${risk}`}>{risk.toUpperCase()} RISK</span>
          <span className="plan-tag-click">Click only</span>
          {approval.status !== 'pending' && <span className="plan-tag-status">{approval.status.toUpperCase()}</span>}
          {isExpired && <span className="plan-tag-status">EXPIRED</span>}
        </div>
      </div>
      {view.needs_click && (
        <div className="plan-needs-click" data-section="needs-click">
          {view.needs_click}
        </div>
      )}
      {(view.differences || []).length > 0 && (
        <div className="plan-differences" data-section="differences">
          <div className="plan-section-title">How they differ</div>
          <ul>
            {(view.differences || []).map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="plan-branches">
        {(view.columns || []).map((col) => (
          <BranchColumn key={col.label} col={col} pending={pending} isSubmitting={isSubmitting} onChoose={onApprove} />
        ))}
      </div>
      {view.notes.length > 0 && (
        <div className="plan-notes">
          {view.notes.map((t, i) => (
            <p key={i}>{t}</p>
          ))}
        </div>
      )}
      {error && <div className="approval-error-msg">⚠️ {error}</div>}
      {pending && (
        <div className="plan-actions">
          <button type="button" className="btn-deny plan-cancel" onClick={onCancel} disabled={isSubmitting}>
            {view.cancel_label}
          </button>
        </div>
      )}
    </div>
  );
};

export const PlanCard: React.FC<PlanCardProps> = (props) =>
  props.view.kind === 'branches' ? <BranchesCard {...props} /> : <OnePlanCard {...props} />;

const OnePlanCard: React.FC<PlanCardProps> = ({ approval, view, isSubmitting, isExpired, error, onApprove, onCancel }) => {
  // Demo review: a plan card leads with its outcome and warnings; its steps are folded
  // away until asked for (a short plan of 3 or fewer steps shows them straight away).
  const isPlan = view.kind === 'plan';
  const foldAll = isPlan && view.steps.length > 3;
  const [expanded, setExpanded] = useState(isPlan ? !foldAll : view.steps.length <= COLLAPSED);
  const pending = approval.status === 'pending' && !isExpired;
  // B2 fixes: the badge shows the highest real step risk (view.risk), not the rating of the
  // click-only approval tool; why it needs a click is said in words (view.needs_click)
  const risk = String(view.risk || approval.risk_level).toLowerCase();

  const tickable = view.kind === 'plan' && !!view.selectable && pending;
  const req: Requires = useMemo(() => {
    const out: Requires = {};
    for (const s of view.steps) if (s.n != null && s.selectable) out[s.n] = s.requires || [];
    return out;
  }, [view.steps]);
  const all = useMemo(() => view.steps.filter((s) => s.selectable && s.n != null).map((s) => s.n as number), [view.steps]);
  const [ticked, setTicked] = useState<Set<number>>(() => new Set(all));
  const [notice, setNotice] = useState('');

  const tick = (n: number, on: boolean) => {
    const [next, changed] = toggle(ticked, n, on, req);
    setTicked(next);
    setNotice(on ? tickMessage(changed, n) : untickMessage(changed, n));
  };

  const tickRule = (members: number[], on: boolean) => {
    let next = new Set(ticked);
    const others: number[] = [];
    for (const n of members) {
      const [after, changed] = toggle(next, n, on, req);
      next = after;
      changed.filter((x) => !members.includes(x)).forEach((x) => others.push(x));
    }
    setTicked(next);
    const extra = Array.from(new Set(others)).sort((a, b) => a - b);
    setNotice(extra.length ? (on ? tickMessage(extra, members[0]) : untickMessage(extra, members[0])) : '');
  };

  const count = all.filter((n) => ticked.has(n)).length;
  const partial = tickable && count < all.length;
  const approveLabel = partial ? `Approve ${count} of ${all.length}` : view.approve_label;
  const approve = () => {
    if (partial) onApprove({ selected: all.filter((n) => ticked.has(n)), digest: view.digest || '' });
    else onApprove();
  };

  const shown = expanded ? view.steps : foldAll ? [] : view.steps.slice(0, COLLAPSED);
  const headline = isPlan && view.outcome ? view.outcome : view.title;
  const subline = isPlan && view.outcome
    ? [view.title.replace(/^ARK wants to make /, ''), view.subtitle].filter(Boolean).join(' ')
    : view.subtitle;
  const groups = tickable ? view.rule_groups || [] : [];

  return (
    <div className={`plan-card plan-card--${view.kind} approval-card-${approval.status}`} data-card-kind={view.kind}>
      {view.why && <div className="plan-card-why" data-section="why">{view.why}</div>}
      <div className="plan-card-head">
        <div>
          <h4 className="plan-card-title" data-section="outcome">{headline}</h4>
          {subline && <p className="plan-card-subtitle">{subline}</p>}
        </div>
        <div className="plan-card-tags">
          <span className={`risk-badge risk-${risk}`}>{risk.toUpperCase()} RISK</span>
          {view.click_only && <span className="plan-tag-click">Click only</span>}
          {approval.status !== 'pending' && <span className="plan-tag-status">{approval.status.toUpperCase()}</span>}
          {isExpired && <span className="plan-tag-status">EXPIRED</span>}
        </div>
      </div>
      {view.needs_click && (
        <div className="plan-needs-click" data-section="needs-click">
          {view.needs_click}
        </div>
      )}

      {view.branch_note && (
        <div className="plan-branch-note" data-section="branch-note">
          {view.branch_note}
        </div>
      )}
      {pending && view.another_way_offer && (
        <div className="plan-another-offer" data-section="another-way-offer">
          <span>{view.another_way_offer.replace(/: show it$/, '')}</span>{' '}
          <button
            type="button"
            className="plan-link"
            disabled={isSubmitting}
            onClick={() => onApprove({ selected: [], digest: view.digest || '', anotherWay: true })}
          >
            show it
          </button>
        </div>
      )}

      {view.red_lines.length > 0 && (
        <div className="plan-redlines" role="alert">
          <div className="plan-redlines-title">⚠ From untrusted content</div>
          <ul>
            {view.red_lines.map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ul>
        </div>
      )}

      {view.result && view.result.banner && (
        <div className="plan-rehearsal-banner" role="alert" data-section="rehearsal-banner">
          <div className="plan-rehearsal-banner-title">⚠ {view.result.banner}</div>
          {view.result.mismatches.length > 0 && (
            <ul>
              {view.result.mismatches.map((t, i) => (
                <li key={i}>{t}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {view.changes.length > 0 && (
        <div className="plan-changes" role="alert">
          <div className="plan-section-title">{view.changes_title || 'What changed since you approved'}</div>
          <ul>
            {view.changes.map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ul>
        </div>
      )}

      <BlastSection blast={view.blast} />

      {view.counts.length > 0 && (
        <div className="plan-counts">
          {view.counts.map((c) => (
            <span key={c.label} className="plan-count">
              <strong>{c.n}</strong> {c.label}
            </span>
          ))}
        </div>
      )}

      {view.affected.length > 0 && (
        <div className="plan-affected">
          {view.affected.map((g) => (
            <div key={g.label} className="plan-affected-row">
              <span className="plan-affected-label">{g.label}</span>
              <span className="plan-affected-items">{g.items.join(' · ')}</span>
            </div>
          ))}
        </div>
      )}

      {groups.length > 0 && (
        <div className="plan-rules">
          <div className="plan-section-title">Rules (untick a rule to skip all its files)</div>
          {groups.map((g) => {
            const on = g.steps.filter((n) => ticked.has(n)).length;
            return (
              <label key={g.k} className="plan-rule">
                <input
                  type="checkbox"
                  className="plan-rule-check"
                  data-rule={g.k}
                  checked={on === g.steps.length}
                  ref={(el) => {
                    if (el) el.indeterminate = on > 0 && on < g.steps.length;
                  }}
                  onChange={(e) => tickRule(g.steps, e.target.checked)}
                />
                <span>{g.text}</span>
              </label>
            );
          })}
        </div>
      )}

      {shown.length > 0 && (
      <ol className={`plan-steps${tickable ? ' plan-steps--tickable' : ''}`}>
        {shown.map((s, i) => (
          <StepRow
            key={`${s.n}-${i}`}
            step={s}
            tickable={tickable}
            ticked={s.n != null && ticked.has(s.n)}
            onTick={tick}
          />
        ))}
      </ol>
      )}
      {(foldAll || view.steps.length > COLLAPSED) && (
        <button type="button" className="plan-toggle" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
          {expanded ? (foldAll ? 'Hide the steps' : 'Show fewer steps') : `Show all ${view.steps.length} steps`}
        </button>
      )}
      {notice && (
        <div className="plan-notice" role="status" aria-live="polite">
          {notice}
        </div>
      )}

      {view.result && <ResultPanel result={view.result} />}

      <ListSection title="Can't be undone" items={view.cannot_undo} tone="warn" />
      <ListSection title="Left alone (changed since)" items={view.left_alone} />
      {view.notes.length > 0 && (
        <div className="plan-notes">
          {view.notes.map((t, i) => (
            <p key={i}>{t}</p>
          ))}
        </div>
      )}

      {error && <div className="approval-error-msg">⚠️ {error}</div>}
      {pending && (
        <div className="plan-actions">
          <button
            type="button"
            className="btn-approve plan-approve"
            onClick={approve}
            disabled={isSubmitting || (tickable && count === 0)}
          >
            {isSubmitting ? 'Working…' : approveLabel}
          </button>
          <button type="button" className="btn-deny plan-cancel" onClick={onCancel} disabled={isSubmitting}>
            {view.cancel_label}
          </button>
          {view.another_way && (
            <button
              type="button"
              className="plan-another-way"
              disabled={isSubmitting}
              onClick={() => onApprove({ selected: [], digest: view.digest || '', anotherWay: true })}
            >
              Show me another way
            </button>
          )}
        </div>
      )}
    </div>
  );
};
