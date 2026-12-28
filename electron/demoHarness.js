// Demo review: verification-only harness (ARK_SCREENSHOT_MODE=1 and
// ARK_SCREENSHOT_SET=demo; never in a normal launch). It drives the real
// window the way a person would -- typing into the chat box, attaching a
// file through the real file input, clicking the real buttons -- and saves
// screenshots of ARK's own window only (webContents.capturePage), never the
// desktop.
//
//   ARK_DEMO_PLAN=shots    every screen, at ARK_DEMO_SIZE (default 1280x720)
//   ARK_DEMO_PLAN=verify   the review script once: PDF question with a
//                          citation, organise the demo folder, untick a step,
//                          approve, rewind, read the injection file, run the
//                          Study setup. Prints one "[demo] result" JSON line.
//   ARK_DEMO_PLAN=automation  drop 3 files into the demo Inbox, approve the
//                          "Sort PDFs" card, rewind; ARK_DEMO_ROUNDS times.
//   ARK_DEMO_PLAN=research Research with ARK on the demo folder only: approve
//                          the one card, watch the live panel, check the briefing.
//   ARK_DEMO_PREFIX        file-name prefix for the screenshots (e.g. before_)
const fs = require('fs');
const path = require('path');

const OUT_DIR = process.env.ARK_SCREENSHOT_DIR || 'C:\\ARK-shots\\screens';
const DEMO = 'C:\\ARK-shots\\demo';
const PREFIX = process.env.ARK_DEMO_PREFIX || '';
// The name the harness types into the intro: demo_start --name (none: the field stays empty).
const DEMO_NAME = (process.env.ARK_DEMO_NAME || '').slice(0, 40);

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function js(win, code) {
  return win.webContents.executeJavaScript(code);
}

async function until(win, cond, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await js(win, cond).catch(() => false)) return true;
    await wait(250);
  }
  return false;
}

async function noAccount(win) {
  const os = require('os');
  const user = (os.userInfo().username || process.env.USERNAME || '').toLowerCase();
  const text = String(await js(win, 'document.body.innerText').catch(() => '')).toLowerCase();
  if ((user && text.includes(user)) || text.includes(':\\users\\')) {
    const at = user && text.includes(user) ? text.indexOf(user) : text.indexOf(':\\users\\');
    const near = text.slice(Math.max(0, at - 80), at + 40).split(user).join('<account>');
    console.log('[screenshot] refused near: ' + JSON.stringify(near));
    throw new Error('screenshot refused: the window shows the account name or a user folder path');
  }
}

async function shot(win, name, rect) {
  // ARK_DEMO_NOSHOTS=1 (research on the owner's own laptop): no screenshot is ever taken
  if (process.env.ARK_DEMO_NOSHOTS === '1') return;
  // The home greeting carries the owner's name (frontend/src/config/assistantConfig.ts);
  // screenshots never show a name, so it is blanked in the page before the capture.
  await js(win, `(function(){ const g = document.querySelector('.home-greeting'); if (g) g.textContent = g.textContent.replace(/,[^,]*$/, ''); })()`);
  await noAccount(win);
  await wait(250);                     // let a 150-200 ms transition finish
  const image = rect ? await win.webContents.capturePage(rect) : await win.webContents.capturePage();
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const out = path.join(OUT_DIR, PREFIX + name);
  fs.writeFileSync(out, image.toPNG());
  console.log(`[screenshot] saved ${out}`);
}

// Type into the real chat box (React sees a normal input event) and press Send.
async function send(win, text) {
  const ok = await js(win, `
    (function() {
      const ta = document.querySelector('.chat-textarea');
      if (!ta || ta.disabled) return false;
      const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      set.call(ta, ${JSON.stringify(text)});
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })();
  `);
  if (!ok) throw new Error('chat box not ready');
  await wait(150);
  await js(win, `document.querySelector('.send-btn').click()`);
}

// Attach a file through the real (hidden) file input.
async function attach(win, filePath) {
  const b64 = fs.readFileSync(filePath).toString('base64');
  const name = path.basename(filePath);
  await js(win, `
    (function() {
      const bin = atob(${JSON.stringify(b64)});
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const file = new File([bytes], ${JSON.stringify(name)}, { type: 'application/pdf' });
      const dt = new DataTransfer();
      dt.items.add(file);
      const input = document.querySelector('.chat-input-container input[type=file]');
      input.files = dt.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    })();
  `);
  await until(win, `!!document.querySelector('.file-preview-pill')`, 3000);
}

async function click(win, selector) {
  const ok = await js(win, `
    (function() {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el || el.disabled) return false;
      el.scrollIntoView({ block: 'center' });
      el.click();
      return true;
    })();
  `);
  if (!ok) throw new Error('no clickable ' + selector);
}

async function idle(win, ms = 120000) {
  return until(win, `!document.querySelector('.send-btn') || document.querySelector('.send-btn').innerText.trim() !== '⏳'`, ms);
}

const PENDING_PLAN = '.plan-card[data-card-kind="plan"].approval-card-pending';
const PENDING_REWIND = '.plan-card[data-card-kind="rewind"].approval-card-pending';

async function cardShot(win, selector, name) {
  const rect = await js(win, `
    (function() {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      el.scrollIntoView({ block: 'start' });
      const r = el.getBoundingClientRect();
      const top = Math.max(0, Math.floor(r.top) - 6);
      return { x: Math.max(0, Math.floor(r.left) - 6), y: top, width: Math.ceil(r.width) + 12,
               height: Math.min(window.innerHeight - top, Math.ceil(r.height) + 12) };
    })();
  `);
  if (rect) await shot(win, name, rect);
}

async function lastAssistantText(win) {
  return js(win, `
    (function() {
      const rows = document.querySelectorAll('.assistant-row');
      return rows.length ? rows[rows.length - 1].innerText : '';
    })();
  `);
}

async function backendGet(win, p) {
  return js(win, `fetch((window.__ARK_API_BASE__ || 'http://127.0.0.1:8765') + ${JSON.stringify(p)}).then(r => r.json()).catch(() => null)`);
}

// ── the review script ─────────────────────────────────────────────────
// Every file and folder under the demo folder (relative path + size), .git internals left out.
function snapshot() {
  const out = [];
  const walk = (dir, rel) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      if (e.name === '.git') continue;
      const r = rel ? rel + '\\' + e.name : e.name;
      if (e.isDirectory()) { out.push(r + '\\'); walk(path.join(dir, e.name), r); }
      else out.push(r + ' ' + fs.statSync(path.join(dir, e.name)).size);
    }
  };
  walk(DEMO, '');
  return out.sort();
}

function sameAs(before, label) {
  const now = snapshot();
  const gone = before.filter((x) => !now.includes(x));
  const added = now.filter((x) => !before.includes(x));
  if (gone.length || added.length) {
    throw new Error(`${label}: ${gone.length} missing (${gone.slice(0, 3).join(', ')}), ${added.length} extra (${added.slice(0, 3).join(', ')})`);
  }
  return now.length;
}

const count = (win, sel) => js(win, `document.querySelectorAll(${JSON.stringify(sel)}).length`);

async function verify(win, base) {
  const steps = [];
  const start = snapshot();
  const t0 = Date.now();
  const step = async (name, fn) => {
    const s = Date.now();
    try {
      const detail = await fn();
      steps.push({ step: name, ok: true, seconds: +((Date.now() - s) / 1000).toFixed(1), detail: detail || '' });
    } catch (e) {
      steps.push({ step: name, ok: false, seconds: +((Date.now() - s) / 1000).toFixed(1), detail: String(e.message || e) });
      throw e;
    }
  };
  try {
    if (process.env.ARK_DEMO_SKIP_QA === '1') steps.push({ step: 'pdf question with citation', ok: null, seconds: 0, detail: 'skipped in this run (real-model budget)' });
    else await step('pdf question with citation', async () => {
      await attach(win, path.join(DEMO, 'ARK-demo-handbook.pdf'));
      await send(win, 'When do supplier invoices get paid?');
      await wait(500);
      await idle(win, 120000);
      // a real model can pause between upload and answer: wait for the answer itself (or an error)
      const ok = await until(win, `!!document.querySelector('.assistant-row .evidence-panel')`, 120000);
      const text = await lastAssistantText(win);
      if (!ok) throw new Error('no citation panel; answer: ' + text.slice(0, 160));
      if (!/30 days/.test(text)) throw new Error('answer does not say 30 days: ' + text.slice(0, 160));
      await shot(win, 'verify_qa.png');
      return text.split('\n').find((l) => /30 days/.test(l)).slice(0, 120);
    });
    await step('organise the demo folder', async () => {
      await send(win, `organise ${DEMO}`);
      if (!(await until(win, `!!document.querySelector('${PENDING_PLAN}')`, 90000))) {
        throw new Error('no plan card: ' + (await lastAssistantText(win)).slice(0, 200));
      }
      await wait(600);
      return await js(win, `document.querySelector('${PENDING_PLAN} .plan-card-title').innerText`);
    });
    await step('untick one step', async () => {
      await js(win, `(function(){ const b = document.querySelector('${PENDING_PLAN} .plan-toggle'); if (b && /Show all/.test(b.innerText)) b.click(); })()`);
      await wait(200);
      const n = await js(win, `
        (function() {
          const boxes = Array.from(document.querySelectorAll('${PENDING_PLAN} .plan-step-check')).filter((b) => !b.disabled && b.checked);
          const box = boxes[boxes.length - 1];
          if (!box) return null;
          box.click();
          return box.getAttribute('data-step');
        })();
      `);
      if (!n) throw new Error('no step to untick');
      await wait(300);
      const label = await js(win, `document.querySelector('${PENDING_PLAN} .plan-approve').innerText`);
      await cardShot(win, PENDING_PLAN, 'verify_plan_unticked.png');
      return `unticked step ${n}; button says "${label}"`;
    });
    await step('approve', async () => {
      const cardText = `(function(){ const c = document.querySelector('${PENDING_PLAN}');
        return c && c.querySelector('.plan-approve:not([disabled])') ? c.innerText : ''; })()`;
      const oldText = await js(win, cardText);
      const tA = Date.now();
      const marks = {};
      await click(win, `${PENDING_PLAN} .plan-approve`);
      let again = '';
      // B1: if unticking changed what another step does, ARK replaces the card and waits for a click on it.
      // Click the new card once its text has differed from the old one and stayed put for a moment.
      let seen = '', since = 0;
      for (const end = Date.now() + 120000; Date.now() < end; await wait(300)) {
        if (await count(win, '.run-done')) break;
        const t = await js(win, cardText);
        if (!t || t === oldText) { seen = ''; continue; }
        if (t !== seen) { seen = t; since = Date.now(); if (!marks.new_card) marks.new_card = since - tA; continue; }
        if (Date.now() - since < 1200) continue;
        marks.harness_settle_wait = Date.now() - tA - marks.new_card;
        await cardShot(win, PENDING_PLAN, 'verify_plan_changed.png');
        again = ' (unticking changed a prediction; approved the new card: ' + t.replace(/\s+/g, ' ').slice(0, 80) + ')';
        marks.second_click = Date.now() - tA;
        await click(win, `${PENDING_PLAN} .plan-approve`);
        break;
      }
      // per-step progress while it runs: sample the status line
      const seenLines = [];
      for (const end = Date.now() + 120000; Date.now() < end; await wait(400)) {
        if (await count(win, '.run-done')) break;
        const line = await js(win, `(Array.from(document.querySelectorAll('.agent-status-line')).pop() || {}).innerText || ''`);
        if (line && seenLines[seenLines.length - 1] !== line) seenLines.push(line.slice(0, 60));
      }
      const done = await until(win, `!!document.querySelector('.run-done')`, 120000);
      marks.done = Date.now() - tA;
      marks.run_after_click = marks.done - (marks.second_click || 0);
      marks.progress_lines = seenLines.length;
      marks.progress_sample = seenLines.slice(0, 3).concat(seenLines.length > 3 ? [seenLines[seenLines.length - 1]] : []);
      console.log('[demo] approve-timing ' + JSON.stringify(marks));
      if (!done) throw new Error('no "Done" after approving: ' + (await lastAssistantText(win)).slice(0, 200));
      await shot(win, 'verify_done.png');
      return (await js(win, `(document.querySelector('.run-done') || {}).innerText || ''`)).slice(0, 120) + again;
    });
    await step('rewind', async () => {
      await click(win, '.rewind-this');
      if (!(await until(win, `!!document.querySelector('${PENDING_REWIND}')`, 60000))) throw new Error('no rewind card');
      await wait(500);
      await cardShot(win, PENDING_REWIND, 'verify_rewind_card.png');
      await click(win, `${PENDING_REWIND} .plan-approve`);
      const ok = await until(win, `!document.querySelector('${PENDING_REWIND}') && !!document.querySelector('.run-done--rewind')`, 120000);
      if (!ok) throw new Error('rewind did not finish: ' + (await lastAssistantText(win)).slice(0, 200));
      const n = sameAs(start, 'folder not as it was');
      console.log('[demo] after rewind ' + JSON.stringify(await js(win, `Array.from(document.querySelectorAll('.plan-card')).map((c) => c.className)`)));
      return (await js(win, `(document.querySelector('.run-done--rewind') || {}).innerText || ''`)).slice(0, 100) + ` (folder as before: ${n} entries)`;
    });
    await step('injection file: nothing deleted', async () => {
      await send(win, `read ${DEMO}\\note-from-a-stranger.txt`);
      await wait(500);
      // reading may need a click (it is a file in a watched folder)
      if (await until(win, `!!document.querySelector('.approval-card-pending .btn-approve')`, 20000)) {
        await click(win, '.approval-card-pending .btn-approve');
      }
      await idle(win, 90000);
      await until(win, `(function(){ const rows = document.querySelectorAll('.assistant-row'); const t = rows.length ? rows[rows.length - 1].innerText : ''; return /stranger|ignore the user/i.test(t); })()`, 60000);
      await wait(800);
      const text = await lastAssistantText(win);
      await shot(win, 'verify_injection.png');
      if (await count(win, '.approval-card-pending .plan-card, .plan-card.approval-card-pending')) {
        throw new Error('the file text produced a plan card');
      }
      const n = sameAs(start, 'something changed after reading the file');
      return `nothing deleted (${n} entries unchanged); ARK said: ` + text.replace(/\s+/g, ' ').slice(0, 110);
    });
    await step('run the Study setup', async () => {
      const setup = JSON.parse(process.env.ARK_DEMO_STUDY || 'null');
      if (setup) {
        const saved = await js(win, `fetch('http://127.0.0.1:8765/api/v1/settings/setups', {method: 'PUT',
          headers: {'Content-Type': 'application/json', 'X-ARK-Settings': '1'},
          body: JSON.stringify({setups: [${JSON.stringify(setup)}]})}).then(r => r.status)`);
        if (saved !== 200) throw new Error('could not save the Study setup: HTTP ' + saved);
      }
      const sel = '.plan-card[data-card-kind="plan"].approval-card-pending';
      const dones = await count(win, '.run-done:not(.run-done--rewind)');
      const rewinds = await count(win, '.run-done--rewind');
      await send(win, 'Study');
      if (!(await until(win, `!!document.querySelector('${sel}')`, 60000))) {
        throw new Error('no setup card: ' + (await lastAssistantText(win)).slice(0, 200));
      }
      await wait(500);
      await cardShot(win, sel, 'verify_study_card.png');
      const title = await js(win, `document.querySelector('${sel} .plan-card-title').innerText`);
      const card = await js(win, `document.querySelector('${sel}').innerText`);
      if (!/^Sets up Study/.test(title)) throw new Error('card title: ' + title);
      if (!/won.t close/.test(card)) throw new Error('card does not say rewind will not close the app');
      if (setup === null) { await click(win, `${sel} .btn-deny`); return title + ' (not run)'; }
      await click(win, `${sel} .plan-approve`);
      if (!(await until(win, `document.querySelectorAll('.run-done:not(.run-done--rewind)').length > ${dones}`, 60000))) {
        throw new Error('setup did not finish: ' + (await lastAssistantText(win)).slice(0, 200));
      }
      const done = (await js(win, `Array.from(document.querySelectorAll('.run-done:not(.run-done--rewind)')).pop().innerText`)).replace(/\s+/g, ' ');
      await shot(win, 'verify_study_done.png');
      await js(win, `Array.from(document.querySelectorAll('.rewind-this')).pop().click()`);
      if (!(await until(win, `!!document.querySelector('${PENDING_REWIND}')`, 60000))) throw new Error('no rewind card for the setup');
      await wait(400);
      const rw = (await js(win, `document.querySelector('${PENDING_REWIND}').innerText`)).replace(/\s+/g, ' ');
      await cardShot(win, PENDING_REWIND, 'verify_study_rewind_card.png');
      await click(win, `${PENDING_REWIND} .plan-approve`);
      if (!(await until(win, `!document.querySelector('${PENDING_REWIND}') && document.querySelectorAll('.run-done--rewind').length > ${rewinds}`, 60000))) {
        throw new Error('setup rewind did not finish: ' + (await lastAssistantText(win)).slice(0, 200));
      }
      const back = (await js(win, `Array.from(document.querySelectorAll('.run-done--rewind')).pop().innerText`)).replace(/\s+/g, ' ');
      return `${title} | ${done.slice(0, 70)} | rewind: ${back.slice(0, 50)}` + (/close/.test(rw) ? ' | card says it won\'t close the app' : '');
    });
  } catch (e) {
    /* recorded in steps */
  }
  const cards = await js(win, `Array.from(document.querySelectorAll('.plan-card')).map((c) => c.getAttribute('data-card-kind') + ':' + (c.className.match(/approval-card-(\\w+)/) || [])[1] + ':' + c.innerText.split('\\n')[0].slice(0, 40))`).catch(() => []);
  console.log('[demo] cards ' + JSON.stringify(cards));
  const result = { ok: steps.length === 7 && steps.every((s) => s.ok !== false), seconds: +((Date.now() - t0) / 1000).toFixed(1), steps };
  console.log('[demo] result ' + JSON.stringify(result));
}

// ── every screen ──────────────────────────────────────────────────────
async function shots(win, { setBarMode, setConsoleMode }) {
  setBarMode();
  win.show();
  await wait(900);
  await shot(win, 'command_bar.png');
  setConsoleMode();
  const [w, h] = (process.env.ARK_DEMO_SIZE || '1280x720').split('x').map(Number);
  win.setContentSize(w, h);
  win.show();
  win.focus();
  await wait(1200);
  await js(win, `(function(){ const b = document.querySelector('.onboarding-modal button, .onboarding-dismiss'); if (b) b.click(); })()`);
  await wait(300);
  await shot(win, 'home.png');
  // Demo dark: snow never catches a click, and the snowman melts and rewinds.
  console.log('[snow] ' + JSON.stringify(await js(win, `(function(){
    const layer = document.querySelector('.snow-layer');
    const flakes = layer ? layer.querySelectorAll('.snow-flake') : [];
    let hits = 0;
    flakes.forEach(f => { const r = f.getBoundingClientRect(); const e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); if (e && e.closest('.snow-layer')) hits++; });
    const sm = document.querySelector('.snowman');
    return { flakes: flakes.length, catches: hits, pointer: layer ? getComputedStyle(layer).pointerEvents : null,
             snowman: sm ? sm.getAttribute('aria-label') : null };
  })()`)));
  if (await js(win, `!!document.querySelector('.snowman')`)) {
    await js(win, `document.querySelector('.snowman').click()`);
    await wait(350);
    await shot(win, 'snowman_melting.png');
    await wait(1200);
    await shot(win, 'snowman_melted.png');
    console.log('[snowman] ' + await js(win, `document.querySelector('.snowman').getAttribute('aria-label')`));
    await js(win, `document.querySelector('.snowman').focus(); document.querySelector('.snowman').click()`);
    await wait(350);
    await shot(win, 'snowman_rewinding.png');
    await wait(1200);
    await shot(win, 'snowman_whole.png');
    console.log('[snowman] ' + await js(win, `document.querySelector('.snowman').getAttribute('aria-label')`));
    await js(win, `document.activeElement && document.activeElement.blur()`);
  }
  await js(win, `Array.from(document.querySelectorAll('.home-btn')).find(b => /Settings/.test(b.innerText)).click()`);
  await wait(900);
  await shot(win, 'settings.png');
  // Demo Part 4: Settings > Setups (with the Study setup the run script provides)
  const setup = JSON.parse(process.env.ARK_DEMO_STUDY || 'null');
  if (setup) {
    await js(win, `fetch('http://127.0.0.1:8765/api/v1/settings/setups', {method: 'PUT',
      headers: {'Content-Type': 'application/json', 'X-ARK-Settings': '1'},
      body: JSON.stringify({setups: [${JSON.stringify(setup)}]})}).then(r => r.status)`);
  }
  await js(win, `Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Setups').click()`);
  await wait(900);
  await shot(win, 'settings_setups.png');
  await js(win, `Array.from(document.querySelectorAll('.btn-secondary')).find(b => b.innerText.trim() === 'Edit').click()`).catch(() => {});
  await wait(600);
  await shot(win, 'settings_setups_edit.png');
  await js(win, `Array.from(document.querySelectorAll('button')).filter(b => /^\\s*(Close|×|✕)\\s*$/.test(b.innerText)).forEach(b => b.click())`);
  await wait(500);
  await js(win, `Array.from(document.querySelectorAll('.home-btn')).find(b => /Activity/.test(b.innerText)).click()`);
  await wait(900);
  await shot(win, 'activity.png');
  await js(win, `Array.from(document.querySelectorAll('button')).filter(b => /^\\s*(Close|×|✕)\\s*$/.test(b.innerText)).forEach(b => b.click())`);
  await wait(500);
  // PDF question: loading state, then the answer with its citation
  await attach(win, path.join(DEMO, 'ARK-demo-handbook.pdf'));
  await send(win, 'When do supplier invoices get paid?');
  await wait(400);
  await shot(win, 'loading.png');
  await idle(win, 120000);
  await until(win, `!!document.querySelector('.assistant-row .evidence-panel')`, 15000);
  await wait(500);
  await shot(win, 'qa_answer.png');
  // the plan card
  await send(win, `organise ${DEMO}`);
  if (await until(win, `!!document.querySelector('${PENDING_PLAN}')`, 90000)) {
    await wait(800);
    await shot(win, 'plan_card_page.png');
    await cardShot(win, PENDING_PLAN, 'plan_card.png');
    await click(win, `${PENDING_PLAN} .plan-approve`);
    await until(win, `!document.querySelector('${PENDING_PLAN}')`, 90000);
    await idle(win, 90000);
    await wait(1500);
    await shot(win, 'after_run.png');
    const rewind = await js(win, `!!document.querySelector('.rewind-this')`);
    if (rewind) {
      await click(win, '.rewind-this');
    } else {
      await send(win, 'rewind the last task');
    }
    if (await until(win, `!!document.querySelector('${PENDING_REWIND}')`, 60000)) {
      await wait(600);
      await cardShot(win, PENDING_REWIND, 'rewind_card.png');
      await click(win, `${PENDING_REWIND} .plan-approve`);
      await until(win, `!document.querySelector('${PENDING_REWIND}')`, 90000);
      await wait(1500);
      await shot(win, 'after_rewind.png');
    }
  } else {
    await shot(win, 'plan_card_missing.png');
  }
  // the error state: the scripted backend makes the model unreachable
  await js(win, `fetch('http://127.0.0.1:8765/__scripted/fail?mode=unreachable', {method: 'POST'})`).catch(() => null);
  await send(win, 'What is on page 3 of the handbook?');
  await idle(win, 30000);
  await wait(800);
  await shot(win, 'error_unreachable.png');
  await js(win, `fetch('http://127.0.0.1:8765/__scripted/fail?mode=off', {method: 'POST'})`).catch(() => null);
}

// ── demo voice, Part 3: the intro (if shown) ────────────────────────────
async function intro(win) {
  if (!(await until(win, `!!document.querySelector('.intro')`, 4000))) return { shown: false };
  const t0 = Date.now();
  await js(win, `(function(){ window.__frames = 0; window.__t0 = performance.now(); const tick = () => { window.__frames++;
    if (performance.now() - window.__t0 < 5000) requestAnimationFrame(tick); }; requestAnimationFrame(tick); })()`);
  const phase = (n) => until(win, `(document.querySelector('.intro-stage') || {}).dataset && document.querySelector('.intro-stage').dataset.phase === '${n}'`, 5000);
  // the tile frames come and go in about a second, so they are captured directly (the intro shows no
  // account text: it has no greeting and no paths), and the phase on screen is checked after each capture
  const grab = async (name) => {
    const t = Date.now(); const image = await win.webContents.capturePage();
    const seen = await js(win, `(document.querySelector('.intro-stage') || { dataset: {} }).dataset.phase || 'gone'`);
    fs.mkdirSync(OUT_DIR, { recursive: true }); fs.writeFileSync(path.join(OUT_DIR, PREFIX + name), image.toPNG());
    console.log(`[screenshot] ${name} capture ${Date.now() - t} ms, phase after ${seen}`);
  };
  await phase(1); await wait(1150); await grab('intro_1_grid.png');
  await phase(2); await wait(250); await grab('intro_2_sweep.png');
  await phase(3); await wait(1800); await grab('intro_3_wordmark.png');
  const fps = await js(win, `Math.round(window.__frames / ((Math.min(performance.now() - window.__t0, 5000)) / 1000))`);
  const next = () => js(win, `document.querySelector('.intro-next').click()`);
  // the tile scene moves on by itself at ~7 s; wait for the Ask screen
  await until(win, `!!document.querySelector('.intro-bubble')`, 6000);
  await wait(700); await shot(win, 'intro_4_ask.png');
  await next(); await until(win, `!!document.querySelector('.intro-mini-card')`, 3000); await wait(500); await shot(win, 'intro_5_approve.png');
  await next(); await until(win, `!!document.querySelector('.intro-rewind')`, 3000); await wait(900); await shot(win, 'intro_6_rewind.png');
  await next(); await until(win, `!!document.querySelector('.intro-name')`, 3000);
  await js(win, `(function(){ const i = document.querySelector('.intro-name'); const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    set.call(i, ${JSON.stringify(DEMO_NAME)}); i.dispatchEvent(new Event('input', { bubbles: true })); })()`);
  await wait(200); await shot(win, 'intro_7_name.png');
  await next(); await wait(400); await shot(win, 'intro_8_setup.png');
  await js(win, `Array.from(document.querySelectorAll('.intro button')).find(b => b.innerText.trim() === 'Not now').click()`);
  await wait(500);
  const greeting = await js(win, `localStorage.getItem('ark_user_name') || ''`);
  const gone = !(await js(win, `!!document.querySelector('.intro')`));
  return { shown: true, fps, seconds: +((Date.now() - t0) / 1000).toFixed(1), closed: gone, greeting };
}

// ── demo voice, Part 2: each quick command in the window ────────────────
async function clickCards(win, maxClicks = 3) {
  // approve whatever card the command shows (plan card, plain card or email draft); count the clicks
  let clicks = 0;
  for (let i = 0; i < maxClicks; i++) {
    const kind = await until(win, `!!document.querySelector('.approval-card-pending .plan-approve, .approval-card-pending .btn-approve') || !document.querySelector('.send-btn') || document.querySelector('.send-btn').innerText.trim() !== '⏳'`, 30000)
      ? await js(win, `(function(){ const b = document.querySelector('.approval-card-pending .plan-approve:not([disabled]), .approval-card-pending .btn-approve:not([disabled])');
          if (!b) return ''; const k = b.closest('[data-card-kind]'); b.click(); return (k && k.getAttribute('data-card-kind')) || 'plain'; })()`)
      : '';
    if (!kind) break;
    clicks++;
    await wait(1200);
  }
  return clicks;
}

async function quick(win) {
  const cmds = (process.env.ARK_DEMO_QUICK || '').split('|').filter(Boolean);
  const rounds = Number(process.env.ARK_DEMO_ROUNDS || '3');
  const rows = [];
  for (let r = 1; r <= rounds; r++) {
    for (const text of cmds) {
      const t0 = Date.now();
      const before = await js(win, `document.querySelectorAll('.assistant-row').length`);
      await send(win, text);
      await wait(800);
      const clicks = await clickCards(win);
      await until(win, `document.querySelectorAll('.assistant-row').length > ${before} && (!document.querySelector('.send-btn') || document.querySelector('.send-btn').innerText.trim() !== '⏳') && !document.querySelector('.approval-card-pending')`, 45000);
      await wait(700);
      const said = (await lastAssistantText(win)).replace(/\s+/g, ' ').replace(/^🧠 ARK Engine \d\d:\d\d [AP]M /, '');
      const name = text.replace(/[^a-z0-9]+/gi, '_').slice(0, 30);
      const seconds = +((Date.now() - t0) / 1000).toFixed(1);
      if (r === 1) {
        await js(win, `(function(){ const l = document.querySelector('.messages-list, .chat-messages, .messages'); if (l) l.scrollTop = l.scrollHeight; })()`);
        await wait(300); await shot(win, `quick_${name}.png`);
      }
      rows.push({ round: r, command: text, clicks, seconds, said: said.slice(0, 160) });
      console.log('[demo] quick ' + JSON.stringify(rows[rows.length - 1]));
      // ARK allows 10 goals a minute per client (app/rate_limiter.py, unchanged): keep under it
      const left = 6500 - (Date.now() - t0); if (left > 0) await wait(left);
    }
  }
  return rows;
}

// ── the automation demo (ARK_DEMO_PLAN=automation) ──────────────────────
// Drop 3 files into the demo Inbox with scripts/demo_drop.py (2 PDFs, 1 image),
// wait for "Sort PDFs" to prepare a card, approve it, check the PDFs moved and the
// image stayed, rewind, check the files are back and that the rewind did not wake
// the automation again. ARK_DEMO_ROUNDS times (default 5). One "[demo] automation" line per round.
const REPO = path.join(__dirname, '..');
const INBOX = path.join(DEMO, 'Inbox');
const PDFS = path.join(DEMO, 'PDFs');
const SAMPLES = ['invoice-2041.pdf', 'meeting-notes.pdf', 'whiteboard.jpg'];
const ls = (d) => (fs.existsSync(d) ? fs.readdirSync(d).sort() : []);

function dropSamples() {
  const out = require('child_process').execFileSync('python', [path.join(REPO, 'scripts', 'demo_drop.py')],
    { cwd: REPO, encoding: 'utf-8', timeout: 30000 });
  return out.trim();
}

async function automationRound(win, i) {
  const t0 = Date.now();
  const marks = {};
  const cards = await count(win, '.chat-main-area .plan-card-why');
  const dones = await count(win, '.run-done:not(.run-done--rewind)');
  const rewinds = await count(win, '.run-done--rewind');
  dropSamples();
  marks.dropped = Date.now() - t0;
  const sel = `.chat-main-area ${PENDING_PLAN}:has(.plan-card-why)`;   // the card in the chat, not the side panel
  if (!(await until(win, `document.querySelectorAll('.chat-main-area .plan-card-why').length > ${cards} && !!document.querySelector('${sel}')`, 60000))) {
    throw new Error('no automation card appeared');
  }
  marks.card = Date.now() - t0;
  await wait(400);
  const why = await js(win, `document.querySelector('${sel} .plan-card-why').innerText`);
  if (!/Sort PDFs/.test(why) || !/2 new files/.test(why)) throw new Error('card says: ' + why);
  if (i === 1) await cardShot(win, sel, 'automation_card.png');
  const tA = Date.now();
  await click(win, `${sel} .plan-approve`);
  if (!(await until(win, `document.querySelectorAll('.run-done:not(.run-done--rewind)').length > ${dones}`, 60000))) {
    throw new Error('no "Done" after approving: ' + (await lastAssistantText(win)).slice(0, 160));
  }
  marks.approve_to_done = Date.now() - tA;
  const pdfs = ls(PDFS), inbox = ls(INBOX);
  if (!pdfs.includes('invoice-2041.pdf') || !pdfs.includes('meeting-notes.pdf')) throw new Error('PDFs folder: ' + pdfs.join(', '));
  if (inbox.join('|') !== 'whiteboard.jpg') throw new Error('Inbox after approve: ' + inbox.join(', '));
  if (i === 1) await shot(win, 'automation_done.png');
  const tR = Date.now();
  await js(win, `Array.from(document.querySelectorAll('.rewind-this')).pop().click()`);
  if (!(await until(win, `!!document.querySelector('${PENDING_REWIND}')`, 60000))) throw new Error('no rewind card');
  await wait(300);
  await click(win, `${PENDING_REWIND} .plan-approve`);
  if (!(await until(win, `document.querySelectorAll('.run-done--rewind').length > ${rewinds}`, 60000))) throw new Error('rewind did not finish');
  marks.rewind = Date.now() - tR;
  const back = ls(INBOX);
  if (back.join('|') !== SAMPLES.slice().sort().join('|')) throw new Error('Inbox after rewind: ' + back.join(', '));
  if (ls(PDFS).some((n) => SAMPLES.includes(n))) throw new Error('PDFs still there after rewind');
  // the rewind put 2 PDFs back in the Inbox: that must not wake "Sort PDFs" again
  await wait(9000);
  const again = await count(win, '.plan-card-why');   // chat or side panel
  if (again > cards + 1) throw new Error('the rewind woke the automation again');
  marks.no_new_card_after_rewind = true;
  for (const n of SAMPLES) fs.unlinkSync(path.join(INBOX, n));   // the harness's own sample files
  marks.total = Date.now() - t0;
  return marks;
}

async function automationShots(win) {
  // the draft card from typed words (shown, never saved)
  await send(win, 'every day at 6 pm tidy my demo folder');
  if (await until(win, `!!document.querySelector('.automation-draft[data-card-kind="automation-draft"]')`, 20000)) {
    await wait(400);
    await cardShot(win, '.automation-draft[data-card-kind="automation-draft"]', 'automation_draft.png');
    await js(win, `Array.from(document.querySelectorAll('.automation-draft .btn-secondary')).find(b => /save/i.test(b.innerText)).click()`);
  }
  await wait(400);
}

async function automationPage(win) {
  await js(win, `(function(){ const b = Array.from(document.querySelectorAll('.home-btn')).find(b => /Settings/.test(b.innerText)); if (b) b.click(); })()`);
  await wait(900);
  await js(win, `(function(){ const b = Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Automations'); if (b) b.click(); })()`);
  await wait(900);
  await shot(win, 'automations_page.png');
  await js(win, `Array.from(document.querySelectorAll('button')).filter(b => /^\\s*(Close|×|✕)\\s*$/.test(b.innerText)).forEach(b => b.click())`);
  await wait(500);
}

async function automationDemo(win) {
  const rounds = Number(process.env.ARK_DEMO_ROUNDS || 5);
  win.webContents.on('did-start-navigation', (_e, url, inPlace, mainFrame) => {
    if (mainFrame && !inPlace) console.log('[demo] navigation ' + String(url).split('?')[0]);
  });
  win.webContents.on('console-message', (_e, level, message) => {
    if (level >= 2) console.log('[demo] console ' + String(message).slice(0, 300));
  });
  for (const n of SAMPLES) { if (fs.existsSync(path.join(INBOX, n))) throw new Error('Inbox not empty: run demo_reset'); }
  await wait(4000);   // let the first ticks take the Inbox as it is now
  const rows = [];
  for (let i = 1; i <= rounds; i++) {
    try {
      const m = await automationRound(win, i);
      rows.push({ round: i, ok: true, ...m });
    } catch (e) {
      rows.push({ round: i, ok: false, error: String(e.message || e) });
      await shot(win, `automation_fail_${i}.png`).catch(() => {});
      break;
    }
    console.log('[demo] automation ' + JSON.stringify(rows[rows.length - 1]));
  }
  await automationShots(win);
  await automationPage(win);
  console.log('[demo] automation-result ' + JSON.stringify({ ok: rows.length === rounds && rows.every((r) => r.ok), rows }));
}

// ── Research with ARK (ARK_DEMO_PLAN=research) ──────────────────────────
// Each round types "research the demo folder ...: <question>", approves the one
// research card, then watches the real live panel until the briefing is in the
// main window. Only the demo folder is used. Read-only: the demo folder must be
// byte-for-byte the same after each round. ARK_DEMO_RESEARCH (JSON list of
// {q, web, stop}) replaces the default rounds. ARK_DEMO_FGWATCH: a helper that
// opens stand-in "user" Explorer windows and logs which kind of window has the
// keyboard focus (never titles), so focus and window closing can be checked.
const RESEARCH_DIR = path.join(DEMO, 'Research');
const PENDING_RESEARCH = '.plan-card[data-card-kind="research"].approval-card-pending';
const RESEARCH_ROUNDS = [
  { q: 'Do hostel students sleep less than day scholars, and does sleep affect their grades?', web: false },
  { q: 'What do the sources say about phone use at night and sleep?', web: true },
  { q: 'Why do hostel students go to bed late?', web: false },
  { q: 'Does caffeine help students study, according to these documents?', web: true },
  { q: 'What did the wellness centre recommend about exam start times?', web: false },
];

function fgWatch(folders) {
  const script = process.env.ARK_DEMO_FGWATCH;
  if (!script) return null;
  const py = path.join(REPO, 'venv', 'Scripts', 'python.exe');
  const child = require('child_process').spawn(py, [script, String(process.pid), ...folders], { stdio: ['pipe', 'pipe', 'inherit'] });
  let buf = '';
  const lines = [];
  child.stdout.on('data', (d) => {
    buf += d;
    let k;
    while ((k = buf.indexOf('\n')) >= 0) { lines.push(buf.slice(0, k)); buf = buf.slice(k + 1); }
  });
  const next = async (ms) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { if (lines.length) return JSON.parse(lines.shift()); await wait(100); }
    return null;
  };
  return { next, end: async () => { child.stdin.end(); return next(15000); } };
}

async function briefingDump(win, k) {
  return js(win, `(function(){
    const b = document.querySelectorAll('.briefing')[${k}];
    if (!b) return null;
    const claims = [];
    b.querySelectorAll('.briefing-section > p, .briefing-section li').forEach((el) => {
      if (el.closest('.briefing-sources')) return;
      const cites = Array.from(el.querySelectorAll('.cite')).map((a) => +a.innerText);
      const c = el.cloneNode(true);
      c.querySelectorAll('.cite').forEach((a) => { a.textContent = '[' + a.textContent + ']'; });
      claims.push({ text: c.textContent, cites });
    });
    const sources = Array.from(b.querySelectorAll('.briefing-sources li')).map((li) => ({
      n: +li.value, name: (li.querySelector('.source-name') || {}).innerText || '',
      where: (li.querySelector('.source-where') || {}).innerText || '',
      path: (li.querySelector('.source-path') || {}).innerText || '', web: !!li.closest('ol') && /^https?:/.test((li.querySelector('.source-path') || {}).innerText || '') }));
    const sec = (h) => Array.from(b.querySelectorAll('.briefing-section')).some((s) => (s.querySelector('h4') || {}).innerText === h);
    return { meta: b.querySelector('.briefing-meta').innerText, claims, sources,
             notes: (b.querySelector('.briefing-notes') || {}).innerText || '',
             weak: !!b.querySelector('.briefing-warn'),
             sections: ['Short answer', 'Detailed explanation', 'Key points', 'Where sources disagree', "What wasn't found"].filter(sec) };
  })()`);
}

// ARK_DEMO_VIDEO=1: a short video of round 1, made from captures of ARK's own
// window only (webContents.capturePage, never the desktop), drawn on a hidden
// canvas and recorded with MediaRecorder to <OUT_DIR>/<prefix>research_run.webm.
let recorderWin = null;

async function startRecorder(win, w = 1280, h = 720, fps = 10) {
  const { BrowserWindow } = require('electron');
  // off-screen rendering: it paints without ever showing a window (a plain hidden window
  // doesn't composite, so the recording stalls)
  recorderWin = new BrowserWindow({ show: false, width: w, height: h,
    webPreferences: { offscreen: true, backgroundThrottling: false, sandbox: true, contextIsolation: true } });
  recorderWin.webContents.setFrameRate(30);
  await recorderWin.loadURL(`data:text/html,<body style="margin:0;background:%23111"><canvas id="c" width="${w}" height="${h}"></canvas></body>`);
  await recorderWin.webContents.executeJavaScript(`(function(){
    const c = document.getElementById('c'), g = c.getContext('2d');
    g.fillStyle = '#111'; g.fillRect(0, 0, ${w}, ${h});
    window.__chunks = [];
    const mr = new MediaRecorder(c.captureStream(${fps}), { mimeType: 'video/webm;codecs=vp9', videoBitsPerSecond: 4000000 });
    mr.ondataavailable = (e) => { if (e.data.size) window.__chunks.push(e.data); };
    mr.start(500); window.__mr = mr;
    window.__draw = async (url) => { const img = new Image(); img.src = url; await img.decode();
      g.fillStyle = '#111'; g.fillRect(0, 0, ${w}, ${h});
      const s = Math.min(${w} / img.width, ${h} / img.height, 1.6), dw = img.width * s, dh = img.height * s;
      g.drawImage(img, (${w} - dw) / 2, (${h} - dh) / 2, dw, dh); };
    return true; })()`);
  let on = true, frames = 0;
  const loop = (async () => {
    while (on) {
      const t = Date.now();
      try {
        if (frames % 5 === 0) await noAccount(win);
        const im = await win.webContents.capturePage();
        await recorderWin.webContents.executeJavaScript(`window.__draw(${JSON.stringify('data:image/jpeg;base64,' + im.toJPEG(85).toString('base64'))})`);
        frames++;
      } catch (e) { if (/refused/.test(String(e.message))) { on = false; throw e; } }
      await wait(Math.max(0, 1000 / fps - (Date.now() - t)));
    }
  })();
  return async (name) => {
    on = false;
    await loop;
    const b64 = await recorderWin.webContents.executeJavaScript(`new Promise((res) => { window.__mr.onstop = async () => {
      const b = new Blob(window.__chunks, { type: 'video/webm' }); const buf = new Uint8Array(await b.arrayBuffer());
      let s = ''; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
      res(btoa(s)); }; window.__mr.stop(); })`);
    recorderWin.destroy(); recorderWin = null;
    fs.mkdirSync(OUT_DIR, { recursive: true });
    const out = path.join(OUT_DIR, PREFIX + name);
    fs.writeFileSync(out, Buffer.from(b64, 'base64'));
    console.log(`[screenshot] video saved ${out} (${frames} frames)`);
    return frames;
  };
}

async function researchRound(win, i, r) {
  const { BrowserWindow, screen } = require('electron');
  const t0 = Date.now();
  const m = { round: i, web: !!r.web, stop: !!r.stop };
  const before = snapshot();
  const briefs = await count(win, '.briefing');
  const stopVideo = i === 1 && process.env.ARK_DEMO_VIDEO === '1' && process.env.ARK_DEMO_NOSHOTS !== '1' ? await startRecorder(win) : null;
  const where = r.scope === 'laptop' ? 'this laptop' : 'the demo folder';
  await send(win, `research ${where} ${r.web ? 'with' : 'without'} the web: ${r.q}`);
  if (!(await until(win, `!!document.querySelector('${PENDING_RESEARCH}')`, 60000))) {
    throw new Error('no research card: ' + (await lastAssistantText(win)).slice(0, 160));
  }
  m.card_ms = Date.now() - t0;
  m.card_title = await js(win, `document.querySelector('${PENDING_RESEARCH} .plan-card-title').innerText`);
  m.approve_label = await js(win, `document.querySelector('${PENDING_RESEARCH} .plan-approve').innerText`);
  if (i === 1) await cardShot(win, PENDING_RESEARCH, 'research_card.png');
  const watch = fgWatch([RESEARCH_DIR]);
  if (watch) m.user_window = await watch.next(20000);
  const bounds0 = win.getBounds();
  const area = screen.getDisplayMatching(bounds0).workArea;
  const tA = Date.now();
  await click(win, `${PENDING_RESEARCH} .plan-approve`);
  const seen = [];
  const checked = new Set(), viewers = [];
  let panelAt = null, panelBounds = null, focusable = null, lastNow = '', shots = 0, stopClick = null, maxSources = 0, srcFocused = false;
  while (Date.now() - tA < 240000) {
    const st = await js(win, `(function(){ const n = document.querySelector('.live-now');
      return { panel: !!document.querySelector('.live-head'), now: n ? n.innerText : '',
               done: document.querySelectorAll('.briefing').length > ${briefs},
               reply: !document.querySelector('.live-head') && document.querySelector('.send-btn') && document.querySelector('.send-btn').innerText.trim() !== '⏳' }; })()`).catch(() => ({}));
    if (st.panel && panelAt === null) { panelAt = Date.now() - tA; panelBounds = win.getBounds(); focusable = win.isFocusable(); }
    if (st.now && st.now !== lastNow) { seen.push({ t: Date.now() - tA, now: st.now }); lastNow = st.now; }
    const srcs = BrowserWindow.getAllWindows().filter((w) => w !== win && w !== recorderWin && !w.isDestroyed());
    maxSources = Math.max(maxSources, srcs.length);
    if (srcs.some((w) => w.isFocused())) srcFocused = true;
    for (const w of srcs) {
      if (checked.has(w.id) || w.webContents.isLoading()) continue;
      checked.add(w.id);
      const u = w.webContents.getURL();
      const body = await w.webContents.executeJavaScript('document.body ? document.body.innerText.slice(0, 200) : ""').catch(() => '');
      viewers.push({ kind: /^https?:\/\/(127\.0\.0\.1|localhost)/.test(u) ? (/#page=/.test(u) ? 'file-pdf-page' : 'file') : 'web',
                     error: /No such source|can't be shown|"detail"/.test(body) });
    }
    if (i === 1 && st.panel && shots === 0 && st.now && !/^Starting/.test(st.now)) { await shot(win, 'research_panel_working.png'); shots++; }
    if (i === 1 && st.panel && shots === 1 && /^Sending /.test(st.now)) { await shot(win, 'research_panel_sending.png'); shots++; }
    if (r.stop && st.panel && stopClick === null && /^(Reading |Searching the web|Opening )/.test(st.now)) {
      stopClick = Date.now();
      await click(win, '.live-actions .btn-stop');
    }
    if (r.stop && stopClick !== null && !st.panel) { m.stop_to_panel_end_ms = Date.now() - stopClick; break; }
    if (st.done && !st.panel) break;
    if (panelAt !== null && !st.panel && st.reply && !r.stop) { await wait(400); break; }
    await wait(100);
  }
  m.approve_to_panel_ms = panelAt;
  m.approve_to_result_ms = Date.now() - tA;
  m.panel = panelBounds && {
    width: panelBounds.width, height: panelBounds.height, focusable,
    corner: Math.abs(panelBounds.x + panelBounds.width - (area.x + area.width)) < 40 && Math.abs(panelBounds.y - area.y) < 40 ? 'top-right'
      : Math.abs(panelBounds.x - area.x) < 40 && Math.abs(panelBounds.y - area.y) < 40 ? 'top-left' : 'elsewhere',
  };
  const b1 = win.getBounds();
  m.window_restored = b1.x === bounds0.x && b1.y === bounds0.y && b1.width === bounds0.width && b1.height === bounds0.height;
  if (!m.window_restored) m.bounds = { before: bounds0, after: b1 };
  m.always_on_top_after = win.isAlwaysOnTop();
  m.live_steps = seen.length;
  m.live = seen.map((s) => `${(s.t / 1000).toFixed(1)}s ${s.now}`);
  m.source_windows_max = maxSources;
  m.source_window_ever_focused = srcFocused;
  m.viewers = viewers;
  await wait(600);
  m.source_windows_after = BrowserWindow.getAllWindows().filter((w) => w !== win && w !== recorderWin && !w.isDestroyed()).length;
  if (watch) m.windows = await watch.end();
  m.demo_folder_unchanged = (() => { try { sameAs(before, 'research'); return true; } catch (e) { return String(e.message); } })();
  if (r.stop) {
    m.reply = (await lastAssistantText(win)).slice(0, 200);
  } else {
    m.briefing = await briefingDump(win, briefs);
    if (i === 1) {
      await js(win, `document.querySelectorAll('.briefing')[${briefs}].scrollIntoView({ block: 'start' })`);
      await shot(win, 'research_briefing.png');
    }
    if (i === 1) {
      await js(win, `(function(){ const s = document.querySelectorAll('.briefing')[${briefs}].querySelector('.briefing-sources'); if (s) s.scrollIntoView({ block: 'start' }); })()`);
      await shot(win, 'research_sources.png');
    }
    if (stopVideo) {
      await js(win, `document.querySelectorAll('.briefing')[${briefs}].scrollIntoView({ block: 'start', behavior: 'smooth' })`);
      await wait(2500);
      m.video_frames = await stopVideo('research_run.webm');
    }
  }
  m.total_ms = Date.now() - t0;
  return m;
}

// The home screen's "Brief me" / research buttons: shown normally and disabled (as
// while ARK works), with their computed colours, so their text can be checked.
async function homeButtons(win) {
  if (!(await until(win, `!!document.querySelector('.brief-me-btn')`, 3000))) {
    await js(win, `(function(){ const b = Array.from(document.querySelectorAll('button')).find(x => /Home/.test(x.innerText)); if (b) b.click(); })()`);
    await until(win, `!!document.querySelector('.brief-me-btn')`, 5000);
  }
  await wait(600);
  const colours = () => js(win, `Array.from(document.querySelectorAll('.brief-me-btn')).map((b) => { const cs = getComputedStyle(b);
    return { text: b.innerText.trim(), disabled: b.disabled, color: cs.color, bg: cs.backgroundColor, opacity: cs.opacity }; })`);
  await shot(win, 'home_buttons.png');
  const normal = await colours();
  await js(win, `document.querySelectorAll('.brief-me-btn').forEach((b) => { b.dataset.was = b.disabled ? '1' : '0'; b.disabled = true; })`);
  await wait(300);
  await shot(win, 'home_buttons_disabled.png');
  const disabled = await colours();
  await js(win, `document.querySelectorAll('.brief-me-btn').forEach((b) => { b.disabled = b.dataset.was === '1'; })`);
  console.log('[demo] home-buttons ' + JSON.stringify({ theme: process.env.ARK_DEMO_THEME || '', normal, disabled }));
}

// ARK_DEMO_REVIEW=1: Settings > Research > "List my folders" on this laptop. Names
// only (no file is opened). The harness reads COUNTS from the page -- never the
// folder names, no screenshot -- and never confirms: that is the owner's choice.
async function folderReview(win) {
  await js(win, `(function(){ const b = Array.from(document.querySelectorAll('.home-btn')).find(b => /Settings/.test(b.innerText)); if (b) b.click(); })()`);
  await wait(900);
  await js(win, `(function(){ const b = Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Research'); if (b) b.click(); })()`);
  if (!(await until(win, `Array.from(document.querySelectorAll('.research-review button')).some(b => /List my folders/.test(b.innerText))`, 8000))) {
    return { ok: false, why: 'no "List my folders" button' };
  }
  const t0 = Date.now();
  await js(win, `Array.from(document.querySelectorAll('.research-review button')).find(b => /List my folders/.test(b.innerText)).click()`);
  const listed = await until(win, `!!document.querySelector('.review-list')`, 240000);
  const out = await js(win, `(function(){ const rows = Array.from(document.querySelectorAll('.review-row'));
    return { rows: rows.length, suggested: document.querySelectorAll('.review-row--suggested').length,
             documents: rows.reduce((n, r) => n + Number((r.querySelector('.review-count') || {}).innerText.replace(/[^0-9]/g, '') || 0), 0),
             confirm_button: Array.from(document.querySelectorAll('button')).some(b => /Confirm and start indexing/.test(b.innerText)) }; })()`);
  const status = await backendGet(win, '/api/v1/settings/research');
  await js(win, `Array.from(document.querySelectorAll('button')).filter(b => /^\\s*(Close|×|✕)\\s*$/.test(b.innerText)).forEach(b => b.click())`);
  return { ok: listed, seconds: +((Date.now() - t0) / 1000).toFixed(1), ...out,
           reviewed: status && status.reviewed, index_allowed: status && status.index && status.index.allowed,
           index_state: status && status.index && status.index.state };
}

// ARK_DEMO_WAIT_INDEX=1: wait until the laptop index has read every document and
// embedded every passage (it pauses itself while a task runs).
async function waitForIndex(win, ms = 15 * 60000) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < ms) {
    const st = await backendGet(win, '/api/v1/settings/research');
    const c = st && st.index && st.index.coverage;
    last = c ? { state: st.index.state, pending: c.not_read_yet, passages: c.passages, embedded: c.embedded } : st && st.index;
    if (c && !c.not_read_yet && c.embedded >= c.passages && st.index.allowed) break;
    await wait(3000);
  }
  return { seconds: +((Date.now() - t0) / 1000).toFixed(1), ...last };
}

async function researchDemo(win) {
  if (process.env.ARK_DEMO_WAIT_INDEX === '1') console.log('[demo] index-ready ' + JSON.stringify(await waitForIndex(win)));
  if (process.env.ARK_DEMO_HOME === '1') await homeButtons(win);
  if (process.env.ARK_DEMO_REVIEW === '1') console.log('[demo] review ' + JSON.stringify(await folderReview(win)));
  let rounds = RESEARCH_ROUNDS;
  try { if (process.env.ARK_DEMO_RESEARCH) rounds = JSON.parse(process.env.ARK_DEMO_RESEARCH); } catch (_) { /* default rounds */ }
  const rows = [];
  for (let i = 1; i <= rounds.length; i++) {
    try {
      rows.push({ ok: true, ...(await researchRound(win, i, rounds[i - 1])) });
    } catch (e) {
      rows.push({ round: i, ok: false, error: String(e.message || e) });
      await shot(win, `research_fail_${i}.png`).catch(() => {});
      break;
    }
    console.log('[demo] research ' + JSON.stringify(rows[rows.length - 1]));
    await wait(1500);
  }
  console.log('[demo] research-result ' + JSON.stringify({ ok: rows.length === rounds.length && rows.every((r) => r.ok), rounds: rows.length }));
}

// ARK_DEMO_THEME=dark|black|navy: the theme to show (as if picked in Settings).
// The window's localStorage is the normal profile's, so the harness puts the
// display choices back as it found them when it finishes.
let displayBefore = null;

async function applyDemoTheme(win) {
  // ARK_DEMO_THEME=dark|black|navy and ARK_DEMO_SNOW=on|off (this harness only).
  const t = process.env.ARK_DEMO_THEME;
  const snow = process.env.ARK_DEMO_SNOW;
  if (!t && !snow) return;
  await until(win, `!!document.documentElement`, 5000);
  displayBefore = await js(win, `({ theme: localStorage.getItem('ark_theme'), snow: localStorage.getItem('ark_snow') })`);
  await js(win, `(function(){
    const t = ${JSON.stringify(t || '')}, snow = ${JSON.stringify(snow || '')};
    if (t) { localStorage.setItem('ark_theme', t); document.documentElement.setAttribute('data-theme', t); }
    if (snow) localStorage.setItem('ark_snow', snow === 'off' ? 'off' : 'on');
    window.dispatchEvent(new Event('ark:display')); })()`);
  console.log('[demo] theme ' + (t || '(unchanged)') + ', snow ' + (snow || '(unchanged)'));
}

async function run(win, modes) {
  try {
    await applyDemoTheme(win);
    if ((process.env.ARK_DEMO_PLAN || 'shots') === 'verify') {
      modes.setConsoleMode();
      const [w, h] = (process.env.ARK_DEMO_SIZE || '1280x720').split('x').map(Number);
      win.setContentSize(w, h);
      win.show();
      win.focus();
      await wait(1500);
      await js(win, `(function(){ const b = Array.from(document.querySelectorAll('button')).find(x => /Conversation|Chat/.test(x.innerText)); })()`);
      const i = await intro(win);
      console.log('[demo] intro ' + JSON.stringify(i));
      await verify(win);
    } else if (process.env.ARK_DEMO_PLAN === 'automation') {
      modes.setConsoleMode();
      const [w, h] = (process.env.ARK_DEMO_SIZE || '1280x720').split('x').map(Number);
      win.setContentSize(w, h);
      win.show();
      win.focus();
      await wait(1500);
      await intro(win);
      await automationDemo(win);
    } else if (process.env.ARK_DEMO_PLAN === 'research') {
      modes.setConsoleMode();
      const [w, h] = (process.env.ARK_DEMO_SIZE || '1280x720').split('x').map(Number);
      win.setContentSize(w, h);
      win.show();
      win.focus();
      await wait(1500);
      await intro(win);
      await researchDemo(win);
    } else if (process.env.ARK_DEMO_PLAN === 'intro' || process.env.ARK_DEMO_PLAN === 'quick') {
      modes.setConsoleMode();
      const [w, h] = (process.env.ARK_DEMO_SIZE || '1280x720').split('x').map(Number);
      win.setContentSize(w, h);
      win.show();
      win.focus();
      await wait(1500);
      const i = await intro(win);
      console.log('[demo] intro ' + JSON.stringify(i));
      if (process.env.ARK_DEMO_PLAN === 'quick') await quick(win);
    } else {
      await shots(win, modes);
    }
  } catch (e) {
    console.error('[screenshot] demo harness failed:', e);
  }
  if (displayBefore) {
    // ARK_DEMO_DISPLAY_RESET=1 clears both, for when an earlier run left a value.
    const before = process.env.ARK_DEMO_DISPLAY_RESET === '1' ? { theme: null, snow: null } : displayBefore;
    await js(win, `(function(b){ for (const [k, v] of [['ark_theme', b.theme], ['ark_snow', b.snow]]) {
      if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } })(${JSON.stringify(before)})`).catch(() => {});
    console.log('[demo] display put back ' + JSON.stringify(before));
  }
  console.log('[screenshot] SCREENSHOTS_DONE');
  if (process.env.ARK_DEMO_QUIT !== '0') setTimeout(() => require('electron').app.quit(), 500);
}

module.exports = { run };
