// Verification-only harness, invoked only when ARK_SCREENSHOT_MODE=1 (see
// main.js). Drives the real, running app through bar/console/approval/
// listening states and saves real screenshots via webContents.capturePage
// -- not mocked renders. Never runs in a normal launch.
const fs = require('fs');
const path = require('path');

const OUT_DIR = process.env.ARK_SCREENSHOT_DIR || 'C:\\ark_demo_backup\\screens\\siri\\phase3';

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForCondition(win, jsCondition, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const result = await win.webContents.executeJavaScript(jsCondition).catch(() => false);
    if (result) return true;
    await wait(300);
  }
  return false;
}

// B2 fixes: screenshots never show the Windows account name. The demo
// folders come from scripts/screenshot_workspace.py (C:\\ARK-shots\\...), and
// a capture is refused if the page's text still contains the account name
// or a C:\\Users\\ path.
// A capture clipped to one card checks that card's text (`selector`); a
// whole-page capture checks the whole page.
async function assertNoAccountName(win, selector) {
  const os = require('os');
  const user = (os.userInfo().username || process.env.USERNAME || '').toLowerCase();
  const js = selector
    ? `(document.querySelector(${JSON.stringify(selector)}) || document.body).innerText`
    : 'document.body.innerText';
  const text = String(await win.webContents.executeJavaScript(js).catch(() => '')).toLowerCase();
  if ((user && text.includes(user)) || text.includes(':\\users\\')) {
    const at = user && text.includes(user) ? text.indexOf(user) : text.indexOf(':\\users\\');
    const near = text.slice(Math.max(0, at - 80), at + 40).split(user).join('<account>');
    console.log('[screenshot] refused near: ' + JSON.stringify(near));
    throw new Error('screenshot refused: the window shows the account name or a user folder path');
  }
}

async function savePage(win, filename) {
  await assertNoAccountName(win);
  const image = await win.webContents.capturePage();
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const outPath = path.join(OUT_DIR, filename);
  fs.writeFileSync(outPath, image.toPNG());
  console.log(`[screenshot] saved ${outPath}`);
}

// R3.5: ARK_SCREENSHOT_SET=cards captures the formatted approval cards
// (plan, rewind, drift pause, red-line pause) that a test backend left
// pending, each clipped to the card's own rectangle in the real window.
async function saveRect(win, filename, rect, selector) {
  await assertNoAccountName(win, selector);
  const image = await win.webContents.capturePage(rect);
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const outPath = path.join(OUT_DIR, filename);
  fs.writeFileSync(outPath, image.toPNG());
  console.log(`[screenshot] saved ${outPath}`);
}

async function cardRect(win, kind) {
  return win.webContents.executeJavaScript(`
    (function() {
      const el = document.querySelector('.plan-card[data-card-kind="${kind}"]');
      if (!el) return null;
      el.scrollIntoView({ block: 'start' });
      const r = el.getBoundingClientRect();
      const top = Math.max(0, Math.floor(r.top) - 6);
      const h = Math.min(window.innerHeight - top, Math.ceil(r.height) + 12);
      return { x: Math.max(0, Math.floor(r.left) - 6), y: top, width: Math.ceil(r.width) + 12, height: h };
    })();
  `);
}

async function runCards(win, { setConsoleMode }) {
  setConsoleMode();
  win.setContentSize(1180, 1040);
  win.show();
  win.focus();
  const ok = await waitForCondition(win, `document.querySelectorAll('.plan-card').length >= 3`, 60000);
  if (!ok) {
    console.log('[screenshot] WARNING: fewer than 3 cards appeared');
    await savePage(win, 'cards_debug.png');
    const info = await win.webContents.executeJavaScript(
      `JSON.stringify({ url: location.href, cards: document.querySelectorAll('.approval-card, .plan-card').length, text: document.body.innerText.slice(0, 600) })`
    ).catch((e) => String(e));
    console.log('[screenshot] page:', info);
  }
  await wait(1200);
  const kinds = [['plan', 'plan_card.png'], ['rewind', 'rewind_card.png'],
    ['drift', 'drift_pause_card.png'], ['red_line', 'red_line_pause_card.png']];
  for (const [kind, file] of kinds) {
    const rect = await cardRect(win, kind);
    if (!rect) { console.log(`[screenshot] no ${kind} card`); continue; }
    await wait(500);
    await saveRect(win, file, await cardRect(win, kind));
    if (kind === 'plan') {
      await win.webContents.executeJavaScript(`
        (function() {
          const el = document.querySelector('.plan-card[data-card-kind="plan"] .plan-toggle');
          if (el) el.click();
        })();
      `);
      await wait(600);
      await saveRect(win, 'plan_card_expanded.png', await cardRect(win, kind));
    }
  }
  console.log('[screenshot] SCREENSHOTS_DONE');
}

// Branch B1: ARK_SCREENSHOT_SET=b1 captures a tickable plan card (all ticked,
// one step unticked with its dependents, the narrowed card that waits because
// a prediction changed) and an intent card's rule checkboxes -- real clicks on
// the real checkboxes, each clipped to the card's rectangle in this window.
async function tagB1Cards(win) {
  return win.webContents.executeJavaScript(`
    (function() {
      const cards = Array.from(document.querySelectorAll('.plan-card[data-card-kind="plan"]'))
        .filter((c) => c.className.includes('approval-card-pending'));
      cards.forEach((c) => c.removeAttribute('data-b1'));
      const rules = cards.find((c) => c.querySelector('.plan-rule-check'));
      const plain = cards.find((c) => !c.querySelector('.plan-rule-check') && c.querySelector('.plan-step-check'));
      if (rules) rules.setAttribute('data-b1', 'rules');
      if (plain) plain.setAttribute('data-b1', 'plain');
      return { rules: !!rules, plain: !!plain };
    })();
  `);
}

async function b1Rect(win, tag) {
  return win.webContents.executeJavaScript(`
    (function() {
      const el = document.querySelector('.plan-card[data-b1="${tag}"]');
      if (!el) return null;
      el.scrollIntoView({ block: 'start' });
      const r = el.getBoundingClientRect();
      const top = Math.max(0, Math.floor(r.top) - 6);
      const h = Math.min(window.innerHeight - top, Math.ceil(r.height) + 12);
      return { x: Math.max(0, Math.floor(r.left) - 6), y: top, width: Math.ceil(r.width) + 12, height: h };
    })();
  `);
}

async function b1Click(win, tag, selector) {
  const ok = await win.webContents.executeJavaScript(`
    (function() {
      const el = document.querySelector('.plan-card[data-b1="${tag}"] ${selector}');
      if (!el) return false;
      el.click();
      return true;
    })();
  `);
  if (!ok) console.log(`[screenshot] b1: nothing to click for ${tag} ${selector}`);
  await wait(500);
  return ok;
}

async function b1Shot(win, tag, file) {
  const rect = await b1Rect(win, tag);
  if (!rect) { console.log(`[screenshot] b1: no ${tag} card for ${file}`); return; }
  await wait(400);
  await saveRect(win, file, await b1Rect(win, tag), `.plan-card[data-b1="${tag}"]`);
}

async function runB1(win, { setConsoleMode }) {
  setConsoleMode();
  win.setContentSize(1180, 1040);
  win.show();
  win.focus();
  const ok = await waitForCondition(win,
    `document.querySelectorAll('.plan-card[data-card-kind="plan"] .plan-step-check').length >= 2 && !!document.querySelector('.plan-rule-check')`, 60000);
  if (!ok) {
    console.log('[screenshot] WARNING: the B1 cards did not appear');
    await savePage(win, 'b1_debug.png');
    return;
  }
  await wait(1200);
  console.log('[screenshot] b1 cards:', JSON.stringify(await tagB1Cards(win)));
  // the intent card: all rules ticked, then the "Photos" rule unticked
  await b1Click(win, 'rules', '.plan-toggle');
  await b1Shot(win, 'rules', 'b1_rules_all_ticked.png');
  await b1Click(win, 'rules', '.plan-rule-check[data-rule="2"]');
  await b1Shot(win, 'rules', 'b1_rule_unticked.png');
  // the plain card: all ticked; step 1 unticked (its dependents follow); then only step 2 unticked
  await b1Click(win, 'plain', '.plan-toggle');
  await b1Shot(win, 'plain', 'b1_plan_all_ticked.png');
  await b1Click(win, 'plain', '.plan-step-check[data-step="1"]');
  await b1Shot(win, 'plain', 'b1_untick_cascade.png');
  for (const n of [2, 3, 5, 6, 7]) await b1Click(win, 'plain', `.plan-step-check[data-step="${n}"]`);
  await b1Click(win, 'plain', '.plan-step-check[data-step="2"]');
  await b1Shot(win, 'plain', 'b1_one_step_unticked.png');
  await b1Click(win, 'plain', '.plan-approve');
  const narrowed = await waitForCondition(win,
    `!!document.querySelector('.plan-card.approval-card-pending .plan-changes')`, 20000);
  if (!narrowed) console.log('[screenshot] b1: the narrowed card did not appear');
  await wait(800);
  await win.webContents.executeJavaScript(`
    (function() {
      const c = document.querySelector('.plan-card.approval-card-pending .plan-changes');
      if (c) c.closest('.plan-card').setAttribute('data-b1', 'narrowed');
    })();
  `);
  await b1Shot(win, 'narrowed', 'b1_narrowed_card_waits.png');
  if (process.env.ARK_B1_RUN === '1') {     // approve the narrowed card with a real click and let it run
    await b1Click(win, 'narrowed', '.plan-approve');
    await wait(8000);
    console.log('[screenshot] b1: narrowed card approved by click');
  }
  console.log('[screenshot] SCREENSHOTS_DONE');
}

// Branch B2: ARK_SCREENSHOT_SET=b2 captures a plan card with its blast-radius
// section ("What else this touches"), clipped to the card, collapsed and expanded.
async function runB2(win, { setConsoleMode }) {
  setConsoleMode();
  win.setContentSize(1180, 1040);
  win.show();
  win.focus();
  const ok = await waitForCondition(win, `!!document.querySelector('.plan-card [data-section="blast"]')`, 60000);
  if (!ok) {
    console.log('[screenshot] WARNING: no blast-radius card appeared');
    await savePage(win, 'b2_debug.png');
    return;
  }
  await wait(1200);
  await win.webContents.executeJavaScript(`
    (function() {
      const el = document.querySelector('.plan-card [data-section="blast"]').closest('.plan-card');
      el.setAttribute('data-b1', 'b2');
    })();
  `);
  await b1Shot(win, 'b2', 'b2_blast_card.png');
  await b1Click(win, 'b2', '.plan-toggle');
  await b1Shot(win, 'b2', 'b2_blast_card_expanded.png');
  const text = await win.webContents.executeJavaScript(
    `document.querySelector('.plan-card[data-b1="b2"] [data-section="blast"]').innerText`);
  console.log('[screenshot] b2 section text: ' + JSON.stringify(text));
  console.log('[screenshot] SCREENSHOTS_DONE');
}

// B3: ARK_SCREENSHOT_SET=b3 captures the rehearsal "Result" panel of a
// 12-step plan (folded, then expanded) and a card whose rehearsal
// disagreed with the preview (yellow banner, step-by-step approval only).
async function runB3(win, { setConsoleMode }) {
  setConsoleMode();
  win.setContentSize(1180, 1040);
  win.show();
  win.focus();
  const ok = await waitForCondition(win,
    `document.querySelectorAll('.plan-card [data-section="result"]').length >= 2`, 60000);
  if (!ok) {
    console.log('[screenshot] WARNING: the B3 cards did not appear');
    await savePage(win, 'b3_debug.png');
    return;
  }
  await wait(1200);
  const tags = await win.webContents.executeJavaScript(`
    (function() {
      const out = [];
      document.querySelectorAll('.plan-card [data-section="result"]').forEach((r) => {
        const card = r.closest('.plan-card');
        const tag = card.querySelector('[data-section="rehearsal-banner"]') ? 'mismatch' : 'result';
        card.setAttribute('data-b1', tag);
        out.push(tag);
      });
      return out;
    })();
  `);
  console.log('[screenshot] b3 cards: ' + JSON.stringify(tags));
  await b1Shot(win, 'result', 'b3_result_folded.png');
  // open every folder, one round at a time (inner folders appear once their
  // parent is open; React re-renders between rounds), and the Recycle Bin
  for (let round = 0; round < 6; round++) {
    const clicked = await win.webContents.executeJavaScript(`
      (function() {
        const card = document.querySelector('.plan-card[data-b1="result"]');
        const closed = card.querySelectorAll('[data-section="result"] li[aria-expanded="false"] > .plan-tree-toggle');
        closed.forEach((b) => b.click());
        return closed.length;
      })();
    `);
    if (!clicked) break;
    await wait(300);
  }
  // the expanded card is taller than the window: clip to its Result panel
  const sel = '.plan-card[data-b1="result"] [data-section="result"]';
  const panel = await win.webContents.executeJavaScript(`
    (function() {
      const el = document.querySelector('${sel}');
      el.scrollIntoView({ block: 'start' });
      const r = el.getBoundingClientRect();
      const top = Math.max(0, Math.floor(r.top) - 6);
      return { x: Math.max(0, Math.floor(r.left) - 6), y: top, width: Math.ceil(r.width) + 12,
               height: Math.min(window.innerHeight - top, Math.ceil(r.height) + 12) };
    })();
  `);
  await wait(400);
  await saveRect(win, 'b3_result_expanded.png', panel, sel);
  await b1Shot(win, 'mismatch', 'b3_mismatch_banner.png');
  const info = await win.webContents.executeJavaScript(`
    (function() {
      const res = document.querySelector('.plan-card[data-b1="result"] [data-section="result"]').innerText;
      const card = document.querySelector('.plan-card[data-b1="mismatch"]');
      const btn = card.querySelector('.plan-approve');
      return { result: res, banner: card.querySelector('[data-section="rehearsal-banner"]').innerText,
               approve: btn ? btn.innerText : null };
    })();
  `);
  console.log('[screenshot] b3 info: ' + JSON.stringify(info));
  console.log('[screenshot] SCREENSHOTS_DONE');
}

// B4: ARK_SCREENSHOT_SET=b4 -- a folder-organising card, a real click on
// "Show me another way", the two-column branch card (captured folded, then
// with every folder of the result trees opened), and a real click on
// "Choose B" (the task then runs way B only; the backend check confirms A
// never ran).
async function runB4(win, { setConsoleMode }) {
  setConsoleMode();
  win.setContentSize(1180, 1040);
  win.show();
  win.focus();
  const ok = await waitForCondition(win,
    `!!document.querySelector('.plan-card[data-card-kind="plan"].approval-card-pending .plan-another-way')`, 60000);
  if (!ok) {
    console.log('[screenshot] WARNING: no folder-organising card appeared');
    await savePage(win, 'b4_debug.png');
    return;
  }
  await wait(1200);
  await win.webContents.executeJavaScript(`
    (function() {
      const b = document.querySelector('.plan-card[data-card-kind="plan"].approval-card-pending .plan-another-way');
      b.closest('.plan-card').setAttribute('data-b1', 'one');
    })();
  `);
  await b1Shot(win, 'one', 'b4_one_way_card.png');
  await b1Click(win, 'one', '.plan-another-way');
  const two = await waitForCondition(win,
    `!!document.querySelector('.plan-card[data-card-kind="branches"].approval-card-pending .plan-choose')`, 30000);
  if (!two) {
    console.log('[screenshot] WARNING: the branch card did not appear');
    await savePage(win, 'b4_debug.png');
    return;
  }
  await wait(1000);
  await win.webContents.executeJavaScript(`
    document.querySelector('.plan-card[data-card-kind="branches"].approval-card-pending').setAttribute('data-b1', 'two');
  `);
  await b1Shot(win, 'two', 'b4_branch_card.png');
  await win.webContents.executeJavaScript(`
    (function() {
      document.querySelectorAll('.plan-card[data-b1="two"] [data-section="branch-tree"] li[aria-expanded="false"] > .plan-tree-toggle')
        .forEach((b) => b.click());
    })();
  `);
  await wait(500);
  await b1Shot(win, 'two', 'b4_branch_card_trees_open.png');
  const info = await win.webContents.executeJavaScript(`
    (function() {
      const card = document.querySelector('.plan-card[data-b1="two"]');
      const d = card.querySelector('[data-section="differences"]');
      return { title: card.querySelector('.plan-card-title').innerText,
               differences: d ? d.innerText : null,
               choose: Array.from(card.querySelectorAll('.plan-choose')).map((b) => b.innerText),
               columns: card.querySelectorAll('.plan-branch').length };
    })();
  `);
  console.log('[screenshot] b4 info: ' + JSON.stringify(info));
  if (process.env.ARK_B4_CHOOSE === 'B') {
    await b1Click(win, 'two', '.plan-choose[data-choose="B"]');
    await wait(9000);
    console.log('[screenshot] b4: branch B chosen by click');
  }
  console.log('[screenshot] SCREENSHOTS_DONE');
}

// Demo dark: ARK_DEMO_THEME=dark|black|navy shows the b1-b4 and cards sets in
// that theme; the window's stored choice is put back afterwards, and
// ARK_DEMO_QUIT=1 closes the app once the set is done.
async function inTheme(win, fn) {
  const t = process.env.ARK_DEMO_THEME;
  let before;
  if (t) {
    await waitForCondition(win, '!!document.documentElement', 5000);
    before = await win.webContents.executeJavaScript(`localStorage.getItem('ark_theme')`);
    await win.webContents.executeJavaScript(`(function(){ localStorage.setItem('ark_theme', ${JSON.stringify(t)});
      document.documentElement.setAttribute('data-theme', ${JSON.stringify(t)}); window.dispatchEvent(new Event('ark:display')); })()`);
    console.log('[screenshot] theme ' + t);
  }
  try { await fn(); } finally {
    if (t) {
      await win.webContents.executeJavaScript(`(function(b){ if (b === null) localStorage.removeItem('ark_theme');
        else localStorage.setItem('ark_theme', b); })(${JSON.stringify(before === undefined ? null : before)})`).catch(() => {});
    }
    if (process.env.ARK_DEMO_QUIT === '1') setTimeout(() => require('electron').app.quit(), 500);
  }
}

async function run(win, { setBarMode, setConsoleMode, tray }) {
  if (process.env.ARK_SCREENSHOT_SET === 'demo') {
    await require('./demoHarness').run(win, { setBarMode, setConsoleMode });
    return;
  }
  if (['b1', 'b2', 'b3', 'b4', 'cards'].includes(process.env.ARK_SCREENSHOT_SET) && !run.themed) {
    run.themed = true;
    await inTheme(win, () => run(win, { setBarMode, setConsoleMode, tray }));
    return;
  }
  if (process.env.ARK_SCREENSHOT_SET === 'b4') {
    try { await runB4(win, { setConsoleMode }); } catch (e) { console.error('[screenshot] b4 failed:', e); }
    return;
  }
  if (process.env.ARK_SCREENSHOT_SET === 'b3') {
    try { await runB3(win, { setConsoleMode }); } catch (e) { console.error('[screenshot] b3 failed:', e); }
    return;
  }
  if (process.env.ARK_SCREENSHOT_SET === 'b2') {
    try { await runB2(win, { setConsoleMode }); } catch (e) { console.error('[screenshot] b2 failed:', e); }
    return;
  }
  if (process.env.ARK_SCREENSHOT_SET === 'b1') {
    try { await runB1(win, { setConsoleMode }); } catch (e) { console.error('[screenshot] b1 failed:', e); }
    return;
  }
  if (process.env.ARK_SCREENSHOT_SET === 'cards') {
    try { await runCards(win, { setConsoleMode }); } catch (e) { console.error('[screenshot] cards failed:', e); }
    return;
  }
  try {
    console.log('[screenshot] starting capture sequence');

    setBarMode();
    win.show();
    win.focus();
    await wait(1000);
    await savePage(win, 'command_bar.png');

    setConsoleMode();
    win.show();
    win.focus();
    await wait(800);
    await savePage(win, 'console_home.png');

    // Trigger a real push-to-talk hold via the existing jarvis-mic-btn,
    // the same element the frontend's own mouse handlers already use.
    await win.webContents.executeJavaScript(`
      (function() {
        const btn = document.querySelector('.jarvis-mic-btn');
        if (!btn) return false;
        const rect = btn.getBoundingClientRect();
        const opts = { bubbles: true, clientX: rect.x + rect.width/2, clientY: rect.y + rect.height/2 };
        btn.dispatchEvent(new MouseEvent('mousedown', opts));
        return true;
      })();
    `);
    const gotListening = await waitForCondition(win, `!!document.querySelector('.voice-orb--listening')`, 5000);
    if (gotListening) {
      await wait(400);
      await savePage(win, 'listening_orb.png');
    } else {
      console.log('[screenshot] WARNING: listening state not observed in time, skipping listening_orb.png');
    }
    await win.webContents.executeJavaScript(`
      (function() {
        const btn = document.querySelector('.jarvis-mic-btn');
        if (btn) btn.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
      })();
    `);
    // Phase 3: the orb passes through 'transcribing' while the clip is
    // sent to Whisper -- narrow window, so poll quickly rather than a
    // single fixed wait.
    const gotTranscribing = await waitForCondition(win, `!!document.querySelector('.voice-orb--transcribing')`, 3000);
    if (gotTranscribing) {
      await savePage(win, 'transcribing_orb.png');
    } else {
      console.log('[screenshot] WARNING: transcribing state not observed in time (likely too fast with a real/fake clip), skipping transcribing_orb.png');
    }
    await wait(500);

    // Trigger a real approval: click the "Write a demo note" quick-action
    // chip (filesystem.write is ask-gated by policy -- same real approval
    // path this session's earlier web-console verification used).
    await win.webContents.executeJavaScript(`
      (function() {
        const els = Array.from(document.querySelectorAll('button, .prompt-chip'));
        const target = els.find((el) => (el.textContent || '').includes('Write a demo note'));
        if (target) { target.click(); return true; }
        return false;
      })();
    `);
    const gotApproval = await waitForCondition(
      win,
      `!!document.querySelector('[class*="approval"]')`,
      60000
    );
    if (gotApproval) {
      // The approval card can render below the fold (appended to a
      // scrollable chat view under the still-visible Home panel) --
      // the DOM condition above doesn't care about visibility, so
      // scroll it into view before capturing or the screenshot can
      // show an unchanged-looking page above it.
      await win.webContents.executeJavaScript(`
        (function() {
          const el = document.querySelector('[class*="approval-card"]') || document.querySelector('[class*="approval"]');
          if (el) el.scrollIntoView({ block: 'center' });
        })();
      `);
      await wait(800);
      await savePage(win, 'console_approval_card.png');
    } else {
      console.log('[screenshot] WARNING: approval card not observed within 60s, skipping console_approval_card.png');
    }

    // The tray's right-click menu is a native OS surface, not part of the
    // Chromium window -- webContents.capturePage() can't see it, and a
    // full-desktop screenshot risks capturing whatever else is on screen
    // (tried once during this harness's development, caught unrelated
    // desktop content, and was deleted -- not attempted here). The tray
    // menu's contents are verified by reading buildTrayMenu() in main.js
    // instead of a screenshot.
    void tray;

    console.log('[screenshot] SCREENSHOTS_DONE');
  } catch (e) {
    console.error('[screenshot] harness failed:', e);
  }
}

module.exports = { run };
