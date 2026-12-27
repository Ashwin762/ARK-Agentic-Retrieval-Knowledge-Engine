// B1 cherry-pick: ticking and unticking plan-card steps. The same rules as
// app/plan_deps.py (toggle / closure / dependents / the two messages); the
// server re-checks every selection, so this only keeps the card honest while
// the user clicks. tests/test_cherry_pick_b1.py runs this file against the
// Python version on random graphs.

export type Requires = Record<number, number[]>;

export function closure(selected: Iterable<number>, req: Requires): Set<number> {
  const out = new Set<number>();
  const todo = Array.from(selected);
  while (todo.length) {
    const n = todo.pop() as number;
    if (out.has(n)) continue;
    out.add(n);
    for (const m of req[n] || []) todo.push(m);
  }
  return out;
}

export function dependents(n: number, req: Requires): Set<number> {
  const out = new Set<number>();
  let changed = true;
  while (changed) {
    changed = false;
    for (const key of Object.keys(req)) {
      const m = Number(key);
      if (out.has(m)) continue;
      const need = req[m] || [];
      if (need.includes(n) || need.some((x) => out.has(x))) {
        out.add(m);
        changed = true;
      }
    }
  }
  return out;
}

/** Tick or untick n. Returns the new selection and the OTHER steps that changed (sorted). */
export function toggle(selected: Iterable<number>, n: number, on: boolean, req: Requires): [Set<number>, number[]] {
  const sel = new Set(selected);
  let next: Set<number>;
  if (on) {
    next = new Set(sel);
    closure([n], req).forEach((x) => next.add(x));
  } else {
    const drop = dependents(n, req);
    drop.add(n);
    next = new Set(Array.from(sel).filter((x) => !drop.has(x)));
  }
  const changed: number[] = [];
  next.forEach((x) => { if (!sel.has(x) && x !== n) changed.push(x); });
  sel.forEach((x) => { if (!next.has(x) && x !== n) changed.push(x); });
  changed.sort((a, b) => a - b);
  return [next, changed];
}

function listed(nums: number[]): string {
  const s = nums.map(String);
  return s.length === 1 ? s[0] : `${s.slice(0, -1).join(', ')} and ${s[s.length - 1]}`;
}

export function untickMessage(changed: number[], n: number): string {
  if (!changed.length) return '';
  const one = changed.length === 1;
  return `Also unticked: ${one ? 'step' : 'steps'} ${listed(changed)} (${one ? 'it needs' : 'they need'} step ${n}).`;
}

export function tickMessage(changed: number[], n: number): string {
  if (!changed.length) return '';
  const one = changed.length === 1;
  return `Also ticked: step${one ? '' : 's'} ${listed(changed)} (step ${n} needs ${one ? 'it' : 'them'}).`;
}
