#!/usr/bin/env node
// 真实浏览器（Chrome headless + CDP）验收：有真实断言，失败退出码 1；动态端口/路径、try/finally 清理。
// 用法：node browser_check.mjs --site <站点目录> [--chrome <chrome.exe路径>]
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, mkdirSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

function parseArgs(argv) {
  const o = {};
  for (let i = 2; i < argv.length; i += 2) {
    const k = argv[i];
    if (!k.startsWith('--')) throw new Error('未知参数: ' + k);
    o[k.slice(2)] = argv[i + 1];
  }
  return o;
}
const args = parseArgs(process.argv);
const siteDir = args.site ? resolve(args.site) : (args.root ? resolve(args.root, '05-知识卡片') : (process.env.DOUBAO_KB_SITE ? resolve(process.env.DOUBAO_KB_SITE) : ''));
if (!siteDir || !existsSync(join(siteDir, 'data.js'))) {
  console.error('错误：找不到站点目录或 data.js，请传 --site <目录> 或 --root <项目根>');
  process.exit(2);
}
const ROOT = siteDir.replace(/\\/g, '/');
const URL_INDEX = 'file:///' + ROOT + '/index.html';
const SHOTS = join(siteDir, 'work', 'shots');
mkdirSync(SHOTS, { recursive: true });

function findChrome() {
  const local = process.env.LOCALAPPDATA || '';
  const cands = [
    args.chrome, process.env.CHROME_PATH,
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    local ? local + '/Google/Chrome/Application/chrome.exe' : '',
  ].filter(Boolean);
  for (const c of cands) if (existsSync(c)) return c;
  throw new Error('未找到 Chrome，请通过 --chrome 或环境变量 CHROME_PATH 指定');
}

const cardsText = readFileSync(join(siteDir, 'data.js'), 'utf8');
const allCards = JSON.parse(cardsText.slice(cardsText.indexOf('['), cardsText.lastIndexOf(']') + 1));

// 动态挑测试卡：覆盖 answer=0/1/2，另加一张优先挑有关联卡的
const sample = [];
for (const a of [0, 1, 2]) {
  const hit = allCards.find(c => c.quiz.answer === a && !sample.includes(c));
  if (hit) sample.push(hit);
}
const extra = allCards.find(c => c.related.length > 0 && !sample.includes(c)) || allCards[0];
if (extra && !sample.includes(extra)) sample.push(extra);
const sampleIds = [...new Set(sample.map(c => c.id))];
const firstCat = allCards[0].categoryShort;
const searchTerm = allCards[0].title.slice(0, 2);

const checks = [];
const failures = [];
function check(cond, name, detail = '') {
  checks.push({ name, pass: !!cond });
  if (!cond) failures.push({ name, detail: typeof detail === 'string' ? detail.slice(0, 300) : JSON.stringify(detail).slice(0, 300) });
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), 'kc-chrome-'));
let chrome = null, ws = null;
let exitCode = 0;
const startedAt = new Date().toISOString();

try {
  const CHROME = findChrome();
  chrome = spawn(CHROME, [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--allow-file-access-from-files', '--remote-debugging-port=0', '--user-data-dir=' + profile,
    '--window-size=1280,900', 'about:blank',
  ], { stdio: 'ignore' });

  // 从 DevToolsActivePort 读取系统分配的动态端口
  let port = 0;
  for (let i = 0; i < 60; i++) {
    const f = join(profile, 'DevToolsActivePort');
    if (existsSync(f)) {
      const txt = readFileSync(f, 'utf8').trim().split(/\r?\n/);
      if (txt[0]) { port = Number(txt[0]); break; }
    }
    await sleep(200);
  }
  if (!port) throw new Error('未能读取 Chrome 动态调试端口 DevToolsActivePort');

  let target = null;
  for (let i = 0; i < 50; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      target = list.find(t => t.type === 'page');
      if (target) break;
    } catch {}
    await sleep(200);
  }
  if (!target) throw new Error('未找到 Chrome page target');

  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    const t = setTimeout(() => rej(new Error('WebSocket 连接超时')), 10000);
    ws.addEventListener('open', () => { clearTimeout(t); res(); }, { once: true });
    ws.addEventListener('error', e => { clearTimeout(t); rej(e); }, { once: true });
  });
  let seq = 0;
  const pending = new Map();
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  });
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq;
    const timer = setTimeout(() => rej(new Error('CDP 超时: ' + method)), 15000);
    pending.set(id, m => { clearTimeout(timer); res(m); });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const evalJS = async expr => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.result?.exceptionDetails) throw new Error('页面 JS 执行异常: ' + JSON.stringify(r.result.exceptionDetails).slice(0, 300));
    return r.result?.result?.value;
  };
  const goto = async url => {
    await send('Page.navigate', { url });
    for (let i = 0; i < 30; i++) {
      await sleep(150);
      try { if (await evalJS('document.readyState === "complete" && !!window.KNOWLEDGE_CARDS')) return; } catch {}
    }
    throw new Error('页面加载超时: ' + url);
  };
  const shot = async name => {
    const r = await send('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(SHOTS, name), Buffer.from(r.result.data, 'base64'));
  };

  await send('Page.enable');
  await send('Runtime.enable');

  // ---------- 总览 1280 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await goto(URL_INDEX);
  const ix = await evalJS(`(() => {
    const q = s => document.querySelector(s);
    const count = () => document.querySelectorAll('#cardGrid .knowledge-card').length;
    const total = window.KNOWLEDGE_CARDS.length;
    const res = { total, initialCount: count(), totalCardsText: q('#totalCards').textContent };
    const term = ${JSON.stringify(searchTerm)};
    q('#searchInput').value = term; q('#searchInput').dispatchEvent(new Event('input'));
    res.searchCount = count();
    q('#clearSearch').click(); res.afterClear = count();
    const cat = ${JSON.stringify(firstCat)};
    q('#categorySelect').value = cat; q('#categorySelect').dispatchEvent(new Event('change'));
    res.catCount = count();
    res.catExpected = window.KNOWLEDGE_CARDS.filter(c => c.categoryShort === cat).length;
    q('[data-clear-filters]').click(); res.afterReset = count();
    // 空状态恢复
    q('#searchInput').value = 'zzz-无结果-9999'; q('#searchInput').dispatchEvent(new Event('input'));
    res.zeroSearchCount = count(); res.emptyShown = !q('#emptyState').hidden;
    q('#emptyState [data-clear-filters]').click(); res.afterEmptyReset = count();
    // 收藏筛选往返
    const fid = window.KNOWLEDGE_CARDS[0].id;
    q('[data-favorite="' + fid + '"]').click();
    q('[data-status="favorites"]').click(); res.favCount = count(); res.favIdMatch = count() === 1;
    q('[data-favorite="' + fid + '"]').click(); res.favAfterUnfav = count();
    q('#emptyState [data-clear-filters]').click();
    res.overflow = document.documentElement.scrollWidth - window.innerWidth;
    res.h3FontStyle = getComputedStyle(document.querySelector('.knowledge-card h3')).fontStyle;
    return res; })()`);
  check(ix.initialCount === ix.total && ix.totalCardsText === String(ix.total), '总览初始卡片数与计数一致', ix);
  check(ix.searchCount > 0 && ix.searchCount <= ix.total, '搜索能过滤出非零结果', ix.searchCount);
  check(ix.afterClear === ix.total && ix.afterReset === ix.total, '清空搜索与重置筛选恢复全部卡片', ix.afterClear);
  check(ix.catCount > 0 && ix.catCount === ix.catExpected, '分类筛选结果数正确', ix);
  check(ix.zeroSearchCount === 0 && ix.emptyShown && ix.afterEmptyReset === ix.total, '空状态出现且可恢复', ix);
  check(ix.favCount === 1 && ix.favAfterUnfav === 0, '总览收藏与收藏筛选往返正常', ix);
  check(ix.overflow <= 1, '总览 1280 无横向溢出', ix.overflow);
  check(ix.h3FontStyle === 'normal', '总览标题 computed font-style 为 normal（无斜体）', ix.h3FontStyle);
  await shot('index-1280.png');

  // ---------- 总览 390 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  await goto(URL_INDEX);
  const ix390 = await evalJS(`({ cards: document.querySelectorAll('#cardGrid .knowledge-card').length, total: window.KNOWLEDGE_CARDS.length, overflow: document.documentElement.scrollWidth - window.innerWidth, catW: document.querySelector('#categorySelect').getBoundingClientRect().width })`);
  check(ix390.cards === ix390.total && ix390.overflow <= 1 && ix390.catW <= 390, '总览 390 窄屏无横向溢出且分类框不超出屏幕', ix390);
  await shot('index-390.png');

  // ---------- 抽样详情页 1280 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  const detailResults = [];
  for (let k = 0; k < sampleIds.length; k++) {
    const cid = sampleIds[k];
    const cardUrl = 'file:///' + ROOT + '/cards/' + cid + '.html';
    await goto(cardUrl);
    const d = await evalJS(`(() => {
      const q = s => document.querySelector(s);
      const card = window.KNOWLEDGE_CARDS.find(c => c.id === ${JSON.stringify(cid)});
      const res = { cardId: q('[data-card-id]').dataset.cardId, h1: q('h1').textContent, answer: card.quiz.answer };
      // 回忆展开收起
      q('#recallToggle').click(); res.recallOpen = !q('#recallAnswer').hidden && q('#recallToggle').getAttribute('aria-expanded') === 'true';
      q('#recallToggle').click(); res.recallClosed = q('#recallAnswer').hidden && q('#recallToggle').getAttribute('aria-expanded') === 'false';
      // 先点错项（当 answer 为某值时取另一个确定不同的位置）
      const wrong = (card.quiz.answer + 1) % 3;
      q('[data-option="' + wrong + '"]').click();
      res.wrongFeedback = q('#quizFeedback').textContent.includes('再记住这一点');
      res.wrongMarksCorrect = q('[data-option="' + card.quiz.answer + '"]').classList.contains('correct');
      res.disabledAfterAnswer = [...document.querySelectorAll('.quiz-option')].every(o => o.disabled);
      res.retryShown = !q('#retryQuiz').hidden;
      q('#retryQuiz').click();
      res.retryReset = [...document.querySelectorAll('.quiz-option')].every(o => !o.disabled && !o.classList.contains('correct')) && q('#quizFeedback').hidden && q('#retryQuiz').hidden;
      // 再点正确项
      q('[data-option="' + card.quiz.answer + '"]').click();
      res.correctClass = q('[data-option="' + card.quiz.answer + '"]').classList.contains('correct');
      res.correctFeedback = q('#quizFeedback').textContent.includes('回答正确') && !q('#quizFeedback').hidden;
      // 复习与掌握互斥
      q('#reviewButton').click();
      res.reviewState = q('#reviewButton').getAttribute('aria-pressed') === 'true' && q('#learningStatus').textContent === '待复习';
      q('#masterButton').click();
      res.masterState = q('#masterButton').getAttribute('aria-pressed') === 'true' && q('#learningStatus').textContent === '已掌握' && q('#reviewButton').getAttribute('aria-pressed') === 'false';
      q('#favoriteButton').click();
      res.favState = q('#favoriteButton').getAttribute('aria-pressed') === 'true' && q('#favoriteButton span').textContent === '已收藏';
      res.stored = JSON.parse(localStorage.getItem('doubao-knowledge-progress-v1') || '{}');
      res.sources = [...document.querySelectorAll('.source-link')].map(a => a.getAttribute('href'));
      res.relatedCount = document.querySelectorAll('.related-card').length;
      res.expectedRelated = card.related.length;
      res.nextHref = (q('.next-nav a:last-child') || {}).getAttribute ? q('.next-nav a:last-child').getAttribute('href') : null;
      res.h1FontStyle = getComputedStyle(q('h1')).fontStyle;
      res.overflow = document.documentElement.scrollWidth - window.innerWidth;
      return res; })()`);
    check(d.cardId === cid && d.h1.length > 0, `[${cid}] 详情页卡片与标题加载正确`, d.cardId);
    check(d.recallOpen && d.recallClosed, `[${cid}] 回忆展开/收起正常`, d);
    check(d.wrongFeedback && d.wrongMarksCorrect && d.disabledAfterAnswer && d.retryShown && d.retryReset, `[${cid}] 答错反馈/禁用/重答重置正常`, d);
    check(d.correctClass && d.correctFeedback, `[${cid}] 答对标记 correct 且提示“回答正确”（answer=${d.answer}）`, d);
    check(d.reviewState && d.masterState, `[${cid}] 复习与已掌握状态互斥切换正常`, d);
    check(d.favState && (d.stored.favorites || []).includes(cid) && (d.stored.mastered || []).includes(cid), `[${cid}] 收藏与掌握写入 localStorage`, d.stored);
    check(d.sources.length === 2 && d.sources.every(s => s && !s.startsWith('http')), `[${cid}] 两个离线来源链接存在`, d.sources);
    check(d.relatedCount === d.expectedRelated && d.nextHref && d.nextHref.endsWith('.html'), `[${cid}] 关联卡片与下一张导航链接正常`, d);
    check(d.overflow <= 1 && d.h1FontStyle === 'normal', `[${cid}] 详情页 1280 无横向溢出且 h1 无斜体`, d.overflow);

    // 刷新持久化验收
    await goto(cardUrl);
    const persist = await evalJS(`({ status: document.querySelector('#learningStatus').textContent, fav: document.querySelector('#favoriteButton').getAttribute('aria-pressed') })`);
    check(persist.status === '已掌握' && persist.fav === 'true', `[${cid}] 刷新页面后掌握与收藏状态持久化生效`, persist);
    if (k === 0) await shot('detail-1280.png');
    detailResults.push(d);
  }

  // ---------- 抽样详情页 390 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  await goto('file:///' + ROOT + '/cards/' + sampleIds[0] + '.html');
  const d390 = await evalJS(`({ title: document.querySelector('h1').textContent.slice(0,20), overflow: document.documentElement.scrollWidth - window.innerWidth, quizW: document.querySelector('.quiz-box').getBoundingClientRect().width })`);
  check(d390.overflow <= 1, '详情页 390 窄屏无横向溢出', d390);
  await shot('detail-390.png');
} catch (err) {
  failures.push({ name: '脚本运行未捕获异常', detail: String(err && err.stack ? err.stack : err) });
} finally {
  try { if (ws) ws.close(); } catch {}
  if (chrome && chrome.pid) {
    try {
      if (process.platform === 'win32') execFileSync('taskkill', ['/pid', String(chrome.pid), '/T', '/F'], { stdio: 'ignore' });
      else chrome.kill('SIGKILL');
    } catch {}
  }
  await sleep(400);
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 }); } catch {}
  const result = {
    timestamp: startedAt, finishedAt: new Date().toISOString(), site: ROOT,
    pass: failures.length === 0, totalChecks: checks.length, passedChecks: checks.filter(c => c.pass).length,
    failedChecks: failures.length, sampleCardIds: sampleIds, failures, checks,
  };
  writeFileSync(join(SHOTS, 'browser_check_result.json'), JSON.stringify(result, null, 2), 'utf8');
  console.log(`BROWSER CHECK ${result.pass ? 'PASS' : 'FAIL'}: passed=${result.passedChecks} / executed=${result.totalChecks}, failed=${failures.length}`);
  for (const f of failures) console.log('  FAIL:', f.name, '-', f.detail);
  console.log('result json:', join(SHOTS, 'browser_check_result.json'));
  exitCode = result.pass ? 0 : 1;
}
process.exit(exitCode);
