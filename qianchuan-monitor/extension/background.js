const REPORT_URL = 'http://127.0.0.1:8765/report';
const COMMAND_URL = 'http://127.0.0.1:8765/command';
const ACK_URL = 'http://127.0.0.1:8765/ack';
const HOST = 'qianchuan.jinritemai.com';
const EXT_VER = (() => { try { return chrome.runtime.getManifest().version || ''; } catch (_) { return ''; } })();   // 本扩展版本号（随每次上报带给软件，用于核对各浏览器是否已更新）
const HELLO_URL = 'http://127.0.0.1:8765/hello';
const ROUND_URL = 'http://127.0.0.1:8765/round';   // 每轮刷新/采集开始前的心跳：软件据此判断浏览器是否已关闭、本轮是否真的在刷新
const MONCFG_URL = 'http://127.0.0.1:8765/moncfg';  // 旧版：各账号勾选的监控网页（保留兼容）
const TABCFG_URL = 'http://127.0.0.1:8765/tabcfg';  // v1.16.0：直播间绑定的标签页（未绑定的标签页受保护：不刷新/不采集/不改动）
const LAYOUT_URL = 'http://127.0.0.1:8765/tab_layout';  // v1.16.0：浏览器标签页顺序（软件按标签位置显示数字编号，移动标签页即更新）

let myBrowserId = '';          // 本浏览器实例的固定 ID（多开浏览器时各直播间互不串台）
let lastSeq = 0;
let polling = false;
let pollingSince = 0;
let pendingHighlight = null;   // 页面尚未就绪时暂存，加载完成后补发
let pendingTabId = null;       // 只对该标签补发，避免多个千川标签都弹清单
let pendingAt = 0;             // 待补发高亮的登记时间：超过 90 秒自动作废，避免残留指令以后反复把页面切到「调控」
let pendingFull = false;       // 本次 focus 指令是否要求浏览器保持最大化（回报 ack 用）
let pendingWinId = null;       // 本次定位的目标窗口：ack 时读取它真实的窗口状态（是否全屏）
let lastBudgetReport = 0;      // 上次因「页面检测到预算变化」而立即上报的时间（防抖）
const pendingAlive = () => !!(pendingHighlight && pendingAt && Date.now() - pendingAt < 90000);
const ports = new Set();

/* 带超时的 Promise：某个标签页 / 浏览器接口不应答时，不能把整轮采集永远挂住
   （以前只要一次 await 不返回，collecting 标记就一直为 true，之后所有采集都会被忽略） */
function withTimeout(p, ms, tag) {
  return new Promise((resolve, reject) => {
    let done = false;
    const timer = setTimeout(() => {
      if (done) return;
      done = true;
      reject(new Error('timeout:' + (tag || '') + ':' + ms));
    }, ms);
    Promise.resolve(p).then(
      v => { if (!done) { done = true; clearTimeout(timer); resolve(v); } },
      e => { if (!done) { done = true; clearTimeout(timer); reject(e); } }
    );
  });
}
let refreshingRound = false;   // 正在执行「定时轮次：先 F5 刷新再采集」，避免重叠
let suppressAutoUntil = 0;     // 本轮 F5 刷新引起的页面加载完成，不再触发额外的自动采集
// 每个账号（monitor 键）各自的红色高亮/横幅：{ tabId, cmd }。
// 同一浏览器里可能有多个标签分组 / 多个账号，清名单、同步名单只动对应的那个标签页，互不干扰
const hlByMon = {};
function hlForTab(tabId) {
  for (const k in hlByMon) {
    if (hlByMon[k] && hlByMon[k].tabId === tabId) return hlByMon[k];
  }
  return null;
}

const idReady = new Promise(resolve => {
  chrome.storage.local.get(['cmdSeq', 'qcBrowserId'], r => {
    lastSeq = (r && r.cmdSeq) || 0;
    myBrowserId = (r && r.qcBrowserId) || '';
    if (!myBrowserId) {
      myBrowserId = 'b' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
      chrome.storage.local.set({ qcBrowserId: myBrowserId });
    }
    resolve(myBrowserId);
  });
});

/* 扩展启动 / 重载 / 手动刷新后立刻向软件报一次版本号（轻量，不触发页面采集）：
   软件据此马上知道该浏览器的扩展是否已升到最新版 */
function postHello() {
  idReady.then(bid => {
    try {
      fetch(HELLO_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ browserId: bid, extVer: EXT_VER, ts: Date.now() })
      }).catch(() => {});
    } catch (_) {}
  });
}
postHello();

/* 软件里单独「暂停监控」后：该浏览器停止采集上报（保存在 chrome.storage.local，重启浏览器仍有效） */
// 页面 URL 比对键：域名+路径+|aavid|adId（忽略日期等其它参数；软件端 page_url_key 同算法）
function pageUrlKey(u) {
  try {
    const x = new URL(String(u || ''));
    const a = x.searchParams.get('aavid') || '';
    const d = x.searchParams.get('adId') || '';
    let path = x.pathname.replace(/\/+$/, '');
    if (!path) path = '/';
    return x.host.toLowerCase() + path + '|' + a + '|' + d;
  } catch (_) {
    return String(u || '').slice(0, 300);
  }
}

// 读取软件端「直播间设置」：{ acct: [URL键, ...] }（acct = a:<户ID> / g:<分组名>；空/缺 = 不限制）
async function getMonCfg(bid) {
  try {
    const r = await withTimeout(fetch(MONCFG_URL + '?bid=' + encodeURIComponent(bid), { cache: 'no-store' }), 5000, 'moncfg');
    if (!r || !r.ok) return {};
    const j = await r.json();
    return (j && j.accts) || {};
  } catch (_) { return {}; }
}

async function getTabCfg(bid) {
  try {
    const r = await withTimeout(fetch(TABCFG_URL + '?bid=' + encodeURIComponent(bid), { cache: 'no-store' }), 5000, 'tabcfg');
    if (!r || !r.ok) return { tabs: {} };
    const j = await r.json();
    return (j && j.tabs && typeof j.tabs === 'object') ? j : { tabs: {} };
  } catch (_) { return { tabs: {} }; }
}

// 把当前浏览器所有千川标签的「窗口 + 顺序号」告诉软件（标签页移动 / 增删时自动上报）
let layoutTimer = null;
function scheduleTabLayout(delay) {
  try { if (layoutTimer) clearTimeout(layoutTimer); } catch (_) {}
  layoutTimer = setTimeout(() => { layoutTimer = null; postTabLayout().catch(() => {}); }, typeof delay === 'number' ? delay : 450);
}
async function postTabLayout() {
  const bid = await idReady;
  let tabs = [];
  try { tabs = await chrome.tabs.query({}); } catch (_) { return; }
  const qc = tabs.filter(t => isQcUrl(t.url));
  const body = { browserId: bid, ts: Date.now(), tabs: qc.map(t => ({
    id: t.id, windowId: t.windowId, index: typeof t.index === 'number' ? t.index : 0,
    title: String(t.title || '').slice(0, 80), url: String(t.url || '').slice(0, 400),
    active: !!t.active
  })) };
  try { await fetch(LAYOUT_URL, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }); } catch (_) {}
}

function getPausedMap() {
  return new Promise(resolve => {
    try { chrome.storage.local.get(['qcPaused'], r => resolve((r && r.qcPaused) || {})); }
    catch (_) { resolve({}); }
  });
}
function setPausedMap(mp) {
  return new Promise(resolve => {
    try { chrome.storage.local.set({ qcPaused: mp || {} }, () => resolve(true)); }
    catch (_) { resolve(false); }
  });
}

function postAck(obj) {
  try {
    fetch(ACK_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.assign({ ts: Date.now() }, obj))
    }).catch(() => {});
  } catch (_) { /* 本地软件未启动，静默 */ }
}

/* ── 只探测页面类型（不操作页面） ─────────────────────────── */

async function probeTab(tabId) {
  // v1.14.1：探测监控页面时不再顺带注入追投助手引擎（助手在 asst_run 时才按需注入，避免众多标签并发注入拖慢跳转）
  // 刚刷新完的页面内容脚本可能还在初始化：先重试一次 ping，再补注入，避免重复注入两份脚本
  for (let i = 0; i < 2; i++) {
    try {
      const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'probe' }), 8000, 'probe');
      if (r && r.ok) return r;
    } catch (_) { /* 内容脚本未注入或页面正在刷新 */ }
    if (i === 0) await new Promise(r => setTimeout(r, 250));
  }
  let ok = false;
  try { ok = await withTimeout(ensureContent(tabId), 15000, 'ensureContent'); } catch (_) { ok = false; }
  if (!ok) return null;
  try {
    const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'probe' }), 8000, 'probe2');
    return (r && r.ok) ? r : null;
  } catch (_) { return null; }
}

// 选出「专门看调控计划」的页面：有调控表格、非计划详情页优先
function monitorRank(t, pr) {
  const p = pr || {};
  let s = 0;
  if (!p.detail) s += 100;
  if (/投放管理/.test(t.title || '')) s += 50;
  if (/调控/.test(t.title || '')) s += 20;
  if (t.active) s += 3;
  return s;
}

/* ── 每轮采集前 F5 刷新监控页 ─────────────────────────── */

/* 让某个标签重新加载（等同按 F5），等它加载完成；超时/失败返回 false */
function reloadTabAndWait(tabId, timeoutMs) {
  return new Promise(resolve => {
    let done = false;
    const finish = ok => {
      if (done) return;
      done = true;
      clearTimeout(tm);
      try { chrome.tabs.onUpdated.removeListener(onUpd); } catch (_) {}
      resolve(!!ok);
    };
    const onUpd = (id, info) => {
      if (id === tabId && info && info.status === 'complete') finish(true);
    };
    const tm = setTimeout(() => finish(false), timeoutMs || 30000);
    try {
      chrome.tabs.onUpdated.addListener(onUpd);
      Promise.resolve(chrome.tabs.reload(tabId)).catch(() => finish(false));
    } catch (_) { finish(false); }
  });
}

/* 定时轮次：先对各监控页做一次 F5 刷新，等页面重新渲染出调控表格再返回 */
async function refreshMonitorTabs(mon0) {
  const ids = mon0.map(m => m.t.id);
  await Promise.all(ids.map(id => reloadTabAndWait(id, 30000)));
  // 等新页面把调控表格渲染出来（最多 20 秒），再留一点时间给数据行加载
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, 1000));
    const prs = await Promise.all(ids.map(async id => {
      try { return await probeTab(id); } catch (_) { return null; }
    }));
    if (prs.every(pr => pr && pr.hasTable && pr.hasName)) {
      await new Promise(r => setTimeout(r, 1000));
      return true;
    }
  }
  return false;
}

/* ── 按账号分组：同一 Chrome 个人资料里多个标签分组 = 多个独立监控 ── */

// 每个千川标签算哪个直播间（区分规则）：
//  · 不同 Chrome 个人资料（多开 Profile）各自独立（每个个人资料的扩展有独立 browserId），各自一个直播间；
//  · 同一个 Chrome 个人资料内按「标签分组」区分：一个命名的标签分组 = 一个直播间
//    （分组里的标签都算这个直播间的，哪怕个别标签页的户ID不同也不另开卡片）；
//  · 不在任何命名分组里的标签：按户ID（页面右上角 / URL 里的 aavid）区分；
//  · 没有户ID 也没命名分组：按标签所在分组 id，最后按标签自身。
function tabAcctOf(t, pr, gtitle) {
  const a = (pr && pr.account) || {};
  let aav = String(a.aavid || '').trim();
  if (!aav) {
    const m = String((t && t.url) || '').match(/[?&](?:aavid|aadvid|advertiser_id|account_id)=(\d{4,})/);
    if (m) aav = m[1];
  }
  const gid = (t && t.groupId != null && t.groupId >= 0) ? t.groupId : -1;
  const gt = (gid >= 0) ? String(gtitle || '').replace(/\|/g, ' ').trim().slice(0, 24) : '';
  if (gt) return { key: 'g:' + gt, aavid: aav };
  if (aav) return { key: 'a:' + aav, aavid: aav };
  if (gid >= 0) return { key: 'g:#' + gid, aavid: '' };
  return { key: 't:' + (t ? t.id : 0), aavid: '' };
}

// 预取各标签分组的名字（tabGroups.get 是异步的，分账号前先统一取好，供区分键与上报的 groupTitle 使用）
async function fetchGroupTitleMap(tabs) {
  const map = {};
  for (const t of tabs) {
    if (t && t.groupId != null && t.groupId >= 0 && !(t.groupId in map)) map[t.groupId] = '';
  }
  for (const k of Object.keys(map)) {
    try {
      if (chrome.tabGroups && chrome.tabGroups.get) {
        const tg = await chrome.tabGroups.get(Number(k));
        if (tg && tg.title) map[k] = String(tg.title).slice(0, 24);
      }
    } catch (_) {}
  }
  return map;
}

function buildAcctGroups(infos, isMon, gtitleMap) {
  const map = new Map();
  const orphans = [];
  for (const x of infos) {
    const pr = x.pr || {};
    const gt = (gtitleMap && x.t && x.t.groupId != null) ? (gtitleMap[x.t.groupId] || '') : '';
    const ac = tabAcctOf(x.t, pr, gt);
    const isAcc = ac.key.startsWith('a:') || ac.key.startsWith('g:');
    if (!isAcc && !isMon(x.t, pr)) { orphans.push(x); continue; }   // 无户ID 的非监控页（如千川首页）稍后归并
    let g = map.get(ac.key);
    if (!g) { g = { acct: ac.key, aavid: ac.aavid || '', name: '', title: '', tabs: [] }; map.set(ac.key, g); }
    if (isAcc && pr.account && pr.account.name && !g.name) g.name = String(pr.account.name);
    g.tabs.push(x);
  }
  let groups = Array.from(map.values());
  if (!groups.length && orphans.length) {
    // 整个浏览器都没识别出户ID（旧行为兜底）：全部标签合成一条上报
    return [{ acct: '', aavid: '', name: '', title: '', tabs: orphans.slice() }];
  }
  // 没有户ID 的非监控标签：并入同窗口同标签分组 / 同窗口唯一分组 / 唯一分组，避免凭空多出一张空账号卡
  for (const x of orphans) {
    const gid = (x.t.groupId != null && x.t.groupId >= 0) ? x.t.groupId : -1;
    let hit = null;
    if (gid >= 0) {
      hit = groups.find(g => g.tabs.some(y => y.t.groupId === gid && y.t.windowId === x.t.windowId)) || null;
    }
    if (!hit) {
      const sameWin = groups.filter(g => g.tabs.some(y => y.t.windowId === x.t.windowId));
      if (sameWin.length === 1) hit = sameWin[0];
    }
    if (!hit && groups.length === 1) hit = groups[0];
    if (hit) hit.tabs.push(x);
  }
  return groups;
}

// 读取标签分组名（需要 tabGroups 权限；没有权限时静默跳过，不影响分组识别）
async function fillGroupTitles(groups) {
  for (const g of groups) {
    const x0 = g.tabs.find(x => x.t.groupId != null && x.t.groupId >= 0);
    if (!x0) continue;
    try {
      if (chrome.tabGroups && chrome.tabGroups.get) {
        const tg = await chrome.tabGroups.get(x0.t.groupId);
        if (tg && tg.title) g.title = String(tg.title).slice(0, 20);
      }
    } catch (_) {}
  }
}

/* ── 采集上报 ─────────────────────────────────────────── */

// 同一时间只跑一轮采集：上游（定时轮次 / 指令 / 页面加载 / 预算变化）经常几秒内多次触发，
// 并发跑会重复注入内容脚本、把正在读取的页面脚本停掉，导致采集失败
let collecting = false;
let collectingSince = 0;
let collectAgain = null;
const COLLECT_MAX_MS = 4 * 60 * 1000;   // 单轮采集最多 4 分钟：超时视为卡死，强制解锁重新开始
async function collectAll(opts) {
  const want = { refresh: !!(opts && opts.refresh) };
  if (collecting) {
    if (collectingSince && Date.now() - collectingSince < COLLECT_MAX_MS) {
      if (!collectAgain) collectAgain = want;
      else if (want.refresh) collectAgain.refresh = true;
      return;
    }
    collecting = false;   // 上一轮卡死（超过 4 分钟没返回）：解锁，重新开始本轮
    collectingSince = 0;
  }
  collecting = true;
  collectingSince = Date.now();
  try { await withTimeout(collectAllInner(want), COLLECT_MAX_MS, 'collectAll'); } catch (e) {
    // v1.16.1：采集异常不再完全静默，回传软件（/ack action=collect_error）便于诊断
    try { fetch(ACK_URL, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'collect_error', error: String((e && e.stack) || e).slice(0, 600), ts: Date.now() }) }).catch(function () {}); } catch (_) {}
  }
  collecting = false;
  collectingSince = 0;
  if (collectAgain) {
    const nx = collectAgain;
    collectAgain = null;
    setTimeout(() => collectAll(nx), 500);
  }
}

async function collectAllInner(opts) {
  const bid = await idReady;
  let mp = {};
  try { mp = (await getPausedMap()) || {}; } catch (_) {}
  // 旧版整浏览器暂停（没有按账号分开时）：本浏览器不再采集上报（恢复后立刻重新采集）
  if (mp && mp[bid]) return;
  // 本轮（先 F5 刷新再采集）开始：先给软件发轻量心跳；浏览器被关闭时不会有这个心跳，
  // 软件到点收不到就会清空旧数据并显示「离线 · 未检测到新数据」，不会沿用上一轮旧值
  if (opts && opts.refresh) {
    try {
      await fetch(ROUND_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ts: Date.now(), browserId: bid, extVer: EXT_VER })
      });
    } catch (_) {}
  }
  let tabs = [];
  try { tabs = await chrome.tabs.query({}); } catch (_) { return; }
  const qc = tabs.filter(t => t.url && t.url.includes(HOST));
  if (!qc.length) return;

  // 先探测所有千川标签：只有「非详情页的调控表格页」才算监控页；素材/详情等页面完全不读也不动
  // 注意：计划详情页的「素材」标签里也有「调控预算/调控消耗」列，必须用 detail 排除掉
  let infos = await Promise.all(qc.map(async t => ({ t, pr: await probeTab(t.id) })));
  // 监控页认定：有调控任务表格，且满足其一：① 非详情页 ② 详情页正停在「调控」子标签
  // （素材/数据等子标签即使表格里有相似列也不算；不点击/不切换任何标签）
  // 推广管理(/brand_bid/)等非投放管理模块即使有表也不采集
  // 详情页判定更稳：当前子标签是「调控」(tkActive) 或表头带「任务名称/计划名称」(hasName，素材表没有) 才算
  const isMon = (t, pr) => !!(pr && pr.hasTable && (!pr.detail || pr.tkActive || pr.hasName) && !/\/brand_bid\//.test(t.url || ''));

  // v1.16.0：只对「直播间设置里绑定到某直播间」的标签页做刷新/采集/改动；其他未绑定标签页一律保护（只做只读探测，用于列举绑定）
  let tcfg = { tabs: {} };
  try { tcfg = await getTabCfg(bid); } catch (_) {}
  const boundOf = (tabId) => {
    try {
      const b = tcfg && tcfg.tabs && tcfg.tabs[String(tabId)];
      return (b && typeof b === 'object') ? b : null;
    } catch (_) { return null; }
  };
  const isBoundMon = (x) => { const b = boundOf(x.t.id); return !!(b && b.kind === 'monitor'); };
  // v1.16.1 修复：补回标签分组名（buildAcctGroups 需要；之前替换勾选逻辑时误删导致采集在刷新后报错不上报）
  let gtitleMap = {};
  try { gtitleMap = await fetchGroupTitleMap(qc); } catch (_) {}

  // 定时轮次（每 5 分钟一次）：先把每个「已勾选的监控页」F5 刷新，等新页面渲染好再重新探测、采集
  // （未勾选的网页：不刷新、不采集、不改动，只在下面做一次只读探测，上报为候选监控页供勾选）
  if (opts && opts.refresh) {
    if (refreshingRound) return;
    refreshingRound = true;
    try {
      const mon0 = infos.filter(x => isMon(x.t, x.pr) && isBoundMon(x));
      if (mon0.length) {
        suppressAutoUntil = Date.now() + 75000;   // 本轮刷新引起的加载完成，不再触发额外采集
        try { await refreshMonitorTabs(mon0); } catch (_) {}
        infos = await Promise.all(qc.map(async t => ({ t, pr: await probeTab(t.id) })));
      }
    } finally {
      refreshingRound = false;
    }
  }

  // 按「户ID + 标签分组」拆开：同一 Chrome 个人资料里每个标签分组各自一条监控
  const groups = buildAcctGroups(infos, isMon, gtitleMap);
  try { await fillGroupTitles(groups); } catch (_) {}

  // 定时轮次里刚 F5 刷新过页面：页面上的红色圈选/横幅会被刷新掉，采集前按各账号当前红色名单补回去
  if (opts && opts.refresh) {
    for (const hk in hlByMon) {
      const rec = hlByMon[hk];
      if (rec && rec.tabId != null && (rec.cmd.hits || []).length && qc.some(t => t.id === rec.tabId) && isBoundMon({ t: { id: rec.tabId } })) {
        try { await sendHighlight(rec.tabId, rec.cmd); } catch (_) {}
      }
    }
  }

  for (const g of groups) {
    if (mp && mp[bid + '|' + g.acct]) continue;   // 该账号单独暂停了监控
    try { await reportAcctGroup(bid, g, opts, isMon, boundOf); } catch (e) {
      try { fetch(ACK_URL, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'collect_group_error', acct: g.acct || '', error: String((e && e.stack) || e).slice(0, 600), ts: Date.now() }) }).catch(function () {}); } catch (_) {}
    }
  }
}

// 上报一个账号（同一浏览器里的一个标签分组 / 一个千川户）本轮的数据
async function reportAcctGroup(bid, g, opts, isMon, boundOf) {
  const gTabs = g.tabs;
  // v1.16.0：只有「绑定为该直播间调控页（kind=monitor）」的标签才刷新/采集；未绑定、素材页等只读探测作为候选页上报
  const okMon = (x) => { const b = boundOf ? boundOf(x.t.id) : null; return isMon(x.t, x.pr) && !!(b && b.kind === 'monitor'); };
  const monitors = gTabs.filter(okMon);
  monitors.sort((a, b) => monitorRank(b.t, b.pr) - monitorRank(a.t, a.pr));
  const primaryId = monitors.length ? monitors[0].t.id : null;   // 每个账号各有一张主监控页：每次自动切今天+刷新
  const pages = [];
  // 本账号户信息（只取本账号分组内标签的只读顶部信息；监控页优先）
  const ordered = gTabs.slice().sort((a, b) => {
    const am = isMon(a.t, a.pr) ? 0 : 1;
    const bm = isMon(b.t, b.pr) ? 0 : 1;
    return am - bm;
  });
  const account = { aavid: '', name: '', balance: null, daily: '', mode: '' };
  for (const x of ordered) {
    const pr = x.pr || {};
    const a = pr.account || null;
    if (a) {
      if (!account.aavid && a.aavid) account.aavid = String(a.aavid);
      if (!account.name && a.name) account.name = String(a.name);
      if (account.balance == null && typeof a.balance === 'number') account.balance = a.balance;
      if (!account.daily && a.daily) account.daily = String(a.daily);
      if (!account.mode && a.mode) account.mode = String(a.mode);
    }
  }
  if (!account.aavid && g.aavid) account.aavid = g.aavid;
  if (!account.name && g.name) account.name = String(g.name);
  // 本账号的直播间：只取本账号分组里的页面，绝不把同浏览器里别的标签分组 / 别的千川户拼进来；
  // 最终只保留一条，优先带「直播中」状态的那条。
  const accAavid = String(account.aavid || '');
  let liveSrc = ordered.filter(x => {
    const u = x.t.url || '';
    const pa = (x.pr && x.pr.account && x.pr.account.aavid) ? String(x.pr.account.aavid) : '';
    if (accAavid) return u.indexOf('aavid=' + accAavid) !== -1 || pa === accAavid;
    return true;
  });
  if (!liveSrc.length) liveSrc = ordered.slice(0, 1);
  const NOISE_LIVE = /^(收起|展开|返回|刷新|关闭|确定|取消|更多|切换|全部|不限|直播中|未开播|已下播|直播间)$/;
  const liveCands = [];
  for (const x of liveSrc) {
    for (const lv of ((x.pr && x.pr.lives) || [])) {
      if (!lv || !lv.name) continue;
      if (NOISE_LIVE.test(String(lv.name).trim())) continue;   // 页面按钮/筛选文字不能当直播间名
      liveCands.push({
        name: String(lv.name).slice(0, 40),
        status: String(lv.status || '').slice(0, 12),
        roomId: String(lv.roomId || '')
      });
    }
  }
  let lives = [];
  if (liveCands.length) {
    const onAir = liveCands.find(l => /直播中|正在直播/.test(l.status));
    const pick = Object.assign({}, onAir || liveCands[0]);
    const nk = pick.name.replace(/\s+/g, '');
    const same = liveCands.find(l => l.name.replace(/\s+/g, '') === nk &&
                                    (l.status || l.roomId));
    if (same) {
      if (!pick.status && same.status) pick.status = same.status;
      if (!pick.roomId && same.roomId) pick.roomId = same.roomId;
    }
    lives = [pick];
  }
  const hasAcc = !!(account.aavid || account.name || account.balance != null || account.daily || account.mode);
  for (const x of gTabs) {
    const isMonRaw = isMon(x.t, x.pr);
    const bd = boundOf ? boundOf(x.t.id) : null;
    const isMonitor = isMonRaw && !!(bd && bd.kind === 'monitor');   // 未绑定标签页：cand=只读候选、不采集/不自动切日期筛选/不刷新
    const base = {
      tabId: x.t.id, url: x.t.url, title: x.t.title,
      index: typeof x.t.index === 'number' ? x.t.index : 0,
      windowId: typeof x.t.windowId === 'number' ? x.t.windowId : -1,
      cand: isMonRaw,
      monitor: isMonitor,
      bound: !!bd, bindKind: bd ? String(bd.kind || '') : '', bindMon: bd ? String(bd.mon || '') : '',
      detail: !!(x.pr && x.pr.detail),
      hasTable: !!(x.pr && x.pr.hasTable), hasName: !!(x.pr && x.pr.hasName),
      tkActive: !!(x.pr && x.pr.tkActive),
      planInfo: (x.pr && x.pr.planInfo) || null,
      planTypes: (x.pr && x.pr.planTypes) || null
    };
    if (!isMonitor) {
      pages.push(Object.assign(base, { rows: [], plans: [], hasTable: false }));
      continue;
    }
    try {
      let r = await withTimeout(chrome.tabs.sendMessage(x.t.id, { type: 'extract', auto: x.t.id === primaryId }), 90000, 'extract');
      // 刷新后的轮次：若表格数据行还没加载出来（读到 0 行），稍等再补读一次，避免误判成任务消失
      if (opts && opts.refresh && r && r.ok && r.data && !(r.data.rows || []).length) {
        await new Promise(res => setTimeout(res, 1600));
        try { r = await withTimeout(chrome.tabs.sendMessage(x.t.id, { type: 'extract', auto: false }), 60000, 'extract2'); } catch (_) {}
      }
      if (r && r.ok && r.data) pages.push(Object.assign(base, r.data));
      else pages.push(Object.assign(base, { rows: [], plans: [], hasTable: false, error: (r && r.error) || 'extract-failed' }));
    } catch (e) {
      // 页面正在加载 / 扩展刚重载时内容脚本可能还没就绪：补注入后重试一次
      try {
        await ensureContent(x.t.id);
        await new Promise(res => setTimeout(res, 400));
        const r2 = await withTimeout(chrome.tabs.sendMessage(x.t.id, { type: 'extract', auto: x.t.id === primaryId }), 90000, 'extract3');
        if (r2 && r2.ok && r2.data) pages.push(Object.assign(base, r2.data));
        else pages.push(Object.assign(base, { rows: [], plans: [], hasTable: false, error: (r2 && r2.error) || String(e) }));
      } catch (e2) {
        pages.push(Object.assign(base, { rows: [], plans: [], hasTable: false, error: String(e2) }));
      }
    }
  }

  // 汇总本账号计划清单（v1.16.0 起不再自动新开计划详情标签，避免打乱标签顺序 / 影响未绑定标签页）
  const plans = new Map();
  for (const p of pages) for (const pl of (p.plans || [])) if (pl && pl.id) plans.set(pl.id, pl);
  const missing = [];

  try {
    await fetch(REPORT_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ts: Date.now(),
        browserId: bid,
        extVer: EXT_VER,
        ua: navigator.userAgent,
        acct: g.acct,               // 本浏览器内按账号区分：a:<户ID> / g:<标签分组>（无户ID 时）/ 空=旧版单账号
        groupTitle: g.title || '',  // 标签分组名（有 tabGroups 权限时）
        primaryTabId: primaryId || null,   // 本组主调控页标签（软件按这个标签页识别直播间 + 取标签页序号）
        tabCount: gTabs.length,
        pages,
        plans: Array.from(plans.values()),
        opened: missing.map(m => m.id),
        account: hasAcc ? account : null,
        lives: lives.length ? lives : null
      })
    });
  } catch (_) { /* 本地软件未启动，静默 */ }
}

/* ── 指令通道：取「去改预算」指令并定位 + 圈选 ───────────── */

async function pollCommands() {
  if (polling) {
    if (Date.now() - pollingSince < 30000) return;
    polling = false;   // 上一次轮询卡住超过 30 秒：强制解锁继续
  }
  polling = true;
  pollingSince = Date.now();
  try {
    const bid = await idReady;
    const res = await withTimeout(fetch(COMMAND_URL + '?since=' + lastSeq, { cache: 'no-store' }), 8000, 'command');
    const j = await res.json();
    const cmds = (j && j.commands) || [];
    if (cmds.length) {
      lastSeq = Math.max(lastSeq, ...cmds.map(c => c.seq || 0));
      chrome.storage.local.set({ cmdSeq: lastSeq });
      for (const c of cmds) {
        // 多开浏览器各监控一个直播间：指令带了目标浏览器 ID，只由那个浏览器执行
        if (c && c.browserId && c.browserId !== bid) continue;
        try { await withTimeout(handleCommand(c), 60000, 'handleCommand'); } catch (_) {}
      }
    }
  } catch (_) { /* 本地软件未启动，静默 */ }
  finally { polling = false; }
}

/* ── 内容脚本注入：兼容扩展安装前已打开的标签 ─────────────── */

async function ensureContent(tabId) {
  try {
    const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'ping' }), 4000, 'ping');
    if (r && r.ok) return true;
  } catch (_) { /* 尚未注入 */ }
  try {
    await withTimeout(chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] }), 10000, 'inject');
  } catch (_) { return false; }
  // 注入后要等新脚本真的注册好消息监听：逐次 ping 确认（最多约 1 秒）
  for (let i = 0; i < 4; i++) {
    await new Promise(r => setTimeout(r, 250));
    try {
      const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'ping' }), 4000, 'ping2');
      if (r && r.ok) return true;
    } catch (_) {}
  }
  return false;
}

/* ── 集成：千川追投助手 · 页面执行桥（同事的引擎，无界面；界面全部在本软件内） ──────────
   assistant/core.js + dom.js + bridge.js 在千川页面里提供「只读采集 / 流速采样 / 按素材ID勾选 / 追投并填数」；
   handleCommand('asst_run') 收到软件指令后选目标千川标签（或软件指定的 tab_id）、确保桥已注入，
   把 {fn,args} 发给页面执行，结果 POST 到软件 /asst。所有勾选 / 追投 / 填数都由用户在软件里点击触发，绝不点提交。 */
const ASST_URL = 'http://127.0.0.1:8765/asst';
const ASST_FILES = ['assistant/content/core.js', 'assistant/content/dom.js', 'assistant/bridge.js'];
const isQcUrl = u => (u || '').indexOf(HOST) !== -1 || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?\//.test(u || '');

async function ensureAssistant(tabId) {
  for (let i = 0; i < 2; i++) {
    try {
      const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'qf_run', fn: 'ping', args: {} }), 1500, 'qf-ping');
      if (r && r.ok) return true;
    } catch (_) {}
    if (i === 0) await new Promise(r => setTimeout(r, 150));
  }
  try {
    await withTimeout(chrome.scripting.executeScript({ target: { tabId }, files: ASST_FILES }), 20000, 'inject-assistant');
  } catch (_) { return false; }
  for (let i = 0; i < 5; i++) {
    await new Promise(r => setTimeout(r, 300));
    try {
      const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'qf_run', fn: 'ping', args: {} }), 1500, 'qf-ping2');
      if (r && r.ok) return true;
    } catch (_) {}
  }
  return false;
}

function ensureAssistantSoon(tabId) {
  if (!tabId) return;
  try {
    chrome.tabs.get(tabId, t => {
      if (chrome.runtime.lastError || !t || t.status !== 'complete' || !isQcUrl(t.url)) return;
      ensureAssistant(tabId).catch(() => {});
    });
  } catch (_) {}
}

async function asstTabPrefs(bid) {
  try {
    const r = await chrome.storage.local.get('asstTab');
    const m = (r && r.asstTab) || {};
    return (m && typeof m === 'object') ? m : {};
  } catch (_) { return {}; }
}
function asstMemKey(fn, acct) { return fn + '|' + (acct || ''); }
async function asstRememberTab(bid, fn, tabId, acct) {
  try {
    const m = await asstTabPrefs(bid);
    m[asstMemKey(fn, acct)] = tabId;
    if (!acct) m[fn] = tabId;
    await chrome.storage.local.set({ asstTab: m });
  } catch (_) {}
}
// 页面属于哪个账号：与采集上报同一套规则（有命名标签分组 → g:分组名；否则按 URL 户ID → a:户ID）
function tabAcctKey(t, gtitleMap) {
  try {
    const gid = (t && t.groupId != null && t.groupId >= 0) ? t.groupId : -1;
    const gt = (gid >= 0 && gtitleMap) ? String(gtitleMap[gid] || '').replace(/\|/g, ' ').trim().slice(0, 24) : '';
    if (gt) return 'g:' + gt;
    const m = String((t && t.url) || '').match(/[?&](?:aavid|aadvid|advertiser_id|account_id)=(\d{4,})/);
    if (m) return 'a:' + m[1];
  } catch (_) {}
  return '';
}
// 直播间设置里该账号「勾选的监控网页」：条目=页面 URL 键（整条网址生效）或 URL键@t标签号；空=不限制
function tabTickedByCfg(t, ks, liveIds) {
  try {
    if (!Array.isArray(ks) || !ks.length) return true;
    const k = pageUrlKey(t.url);
    for (const e of ks) {
      const s = String(e || '');
      const i = s.indexOf('@t');
      const kk = i < 0 ? s : s.slice(0, i);
      if (kk !== k) continue;
      if (i < 0) return true;
      const tid = Number(s.slice(i + 2));
      if (tid === t.id) return true;
      if (!liveIds.has(tid)) return true;   // 当时勾的标签已关闭 / 浏览器重启 → 按整条网址生效
    }
    return false;
  } catch (_) { return true; }
}
const ASST_TICK_FNS = ['monitorSample', 'scanPage', 'scanWithMaterials'];   // 计划采样 / 采集只在勾选网页上执行
async function runAsstRun(cmd) {
  const out = { reqId: cmd.reqId, fn: cmd.fn, ok: false, ts: Date.now(), name: cmd.name || '' };
  try {
    const bid = await idReady;
    out.browserId = bid;
    let tabs = [];
    try { tabs = await chrome.tabs.query({}); } catch (_) {}
    const qc = tabs.filter(t => isQcUrl(t.url));
    if (!qc.length) { out.error = 'no-qianchuan-tab'; }
    else {
      const args = cmd.args || {};
      const wantAcct = String(cmd.acct || args.acct || '');
      const wantMon = String(cmd.monitor || args.monitor || '');
      // v1.16.0：追投助手按直播间（monitor 键）只操作它在「直播间设置」里绑定的标签页 —
      //   调控页（kind=monitor）用于计划扫描 / 暂停计划；素材页（kind=material）用于重建（勾素材→追投→填数→提交）
      //   其他未绑定标签页一律保护，不刷新、不采集、不改动。
      let pool = qc.slice();
      let boundApplied = false;
      if (wantMon) {
        let tcfg = { tabs: {} };
        try { tcfg = await getTabCfg(bid); } catch (_) {}
        const allKeys = Object.keys((tcfg && tcfg.tabs) || {});
        if (allKeys.length) {
          const bound = qc.filter(t => { const b = tcfg.tabs[String(t.id)]; return !!(b && String(b.mon || '') === wantMon); });
          const kindOf = (t) => { const b = tcfg.tabs[String(t.id)]; return b ? String(b.kind || '') : ''; };
          const isScan = ASST_TICK_FNS.indexOf(cmd.fn) >= 0;
          if (isScan) {
            const bm = bound.filter(t => kindOf(t) === 'monitor');
            if (bm.length) { pool = bm; boundApplied = true; } else out.error = 'no-bound-monitor-tab';
          } else if (cmd.fn === 'invest' || cmd.fn === 'checkMaterials') {
            const bmat = bound.filter(t => kindOf(t) === 'material');
            if (bmat.length) { pool = bmat; boundApplied = true; } else out.error = 'no-material-tab';
          } else if (cmd.fn === 'pausePlans') {
            const bmon = bound.filter(t => kindOf(t) === 'monitor');
            if (bmon.length) { pool = bmon; boundApplied = true; } else out.error = 'no-bound-monitor-tab';
          } else {
            if (bound.length) { pool = bound; boundApplied = true; } else out.error = 'no-bound-tab';
          }
        }
      }
      if (!boundApplied && !out.error && wantAcct) {
        // 兼容旧版（软件未提供 /tabcfg 绑定信息时）：按账号 + 旧勾选网页过滤
        let gmap = {};
        try { gmap = await fetchGroupTitleMap(qc); } catch (_) {}
        pool = qc.filter(t => tabAcctKey(t, gmap) === wantAcct);
        if (!pool.length) out.error = 'no-account-tab';
        if (pool.length && ASST_TICK_FNS.indexOf(cmd.fn) >= 0) {
          let mcfg = {};
          try { mcfg = await getMonCfg(bid); } catch (_) {}
          const ks = (mcfg && Array.isArray(mcfg[wantAcct])) ? mcfg[wantAcct] : null;
          if (ks && ks.length) {
            const liveIds = new Set(qc.map(t => t.id));
            pool = pool.filter(t => tabTickedByCfg(t, ks, liveIds));
            if (!pool.length) out.error = 'no-ticked-page';
          }
        }
      }
      if (pool.length && !out.error) {
        const mem = await asstTabPrefs(bid);
        const probeFns = (cmd.fn === 'monitorSample' || cmd.fn === 'scanPage' || cmd.fn === 'scanWithMaterials');
        const preferActive = !!(args.prefer_active);   // 手动「立即采样 / 采集当前页」：先看用户当前页面
        const cands = [];
        const add = t => { if (t && t.id != null && !cands.some(x => x.id === t.id)) cands.push(t); };
        if (cmd.tab_id != null) add(pool.find(x => x.id === cmd.tab_id) || null);
        const memTag = (wantMon || '') + '|' + (wantAcct || '');
        const memId = mem[asstMemKey(cmd.fn, memTag)];
        const memLegacy = memId != null ? memId : mem[cmd.fn];
        const memTab = memLegacy != null ? (pool.find(x => x.id === memLegacy) || null) : null;
        const actTab = pool.find(x => x.active) || null;
        if (preferActive || !probeFns) {
          add(actTab);
          add(memTab);
          add(pool[0] || null);
        } else {
          // 自动后台采样：优先该账号上次采样成功的标签，其次活动千川标签（都在本账号勾选的网页范围内）
          add(memTab);
          add(actTab);
        }
        if (probeFns) {
          const score = t => {
            const s = ((t.title || '') + ' ' + (t.url || '')).toLowerCase();
            let v = 0;
            if (/追投/.test(s)) v += 6;
            if (/素材/.test(s)) v += 3;
            if (/uni-prom/.test(s)) v += 2;
            if (/调控/.test(s)) v -= 2;
            return -v;
          };
          pool.slice().sort((a, b) => score(a) - score(b)).forEach(add);
        }
        let winner = null, lastRes = null, lastErr = '', lastT = null;
        for (let ci = 0; ci < cands.length; ci++) {
          const t = cands[ci];
          lastT = t;
          const okA = await ensureAssistant(t.id);
          if (!okA) { lastErr = 'assistant-not-ready'; continue; }
          let res = null;
          try {
            res = await withTimeout(chrome.tabs.sendMessage(t.id, { type: 'qf_run', fn: cmd.fn, args: cmd.args || {} }),
              (cmd.fn === 'scanWithMaterials' ? Math.max(15000, cmd.max_ms || 60000) : (probeFns ? Math.min(cmd.max_ms || 12000, 12000) : (cmd.max_ms || 180000))), 'asst_run:' + cmd.fn);
          } catch (e) { lastErr = String((e && e.message) || e).slice(0, 160); lastRes = null; continue; }
          if (res && res.ok) {
            lastRes = res; lastErr = '';
            if (!probeFns || (res.result && res.result.ok)) { winner = t; break; }
          } else { lastErr = (res && res.error) || 'run-failed'; lastRes = res; }
          if (!probeFns) break;
        }
        if (winner) {
          out.tab_id = winner.id;
          out.title = String(winner.title || '').slice(0, 80);
          out.url = String(winner.url || '').slice(0, 300);
          out.ok = true;
          out.result = lastRes ? lastRes.result : null;
          await asstRememberTab(bid, cmd.fn, winner.id, memTag);
        } else if (lastRes && lastRes.ok) {
          const t0 = lastT || pool[0];
          out.tab_id = t0 && t0.id;
          out.title = String(t0 && t0.title || '').slice(0, 80);
          out.url = String(t0 && t0.url || '').slice(0, 300);
          out.ok = true;
          out.result = lastRes.result;
        } else {
          out.error = lastErr || 'run-failed';
          if (lastT) out.tab_id = lastT.id;
        }
      }
    }
  } catch (e) { out.error = String((e && e.message) || e).slice(0, 200); }
  try {
    await fetch(ASST_URL, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(out) });
  } catch (_) {}
}

async function sendToTab(tabId, msg) {
  if (tabId == null) return false;
  const ready = await ensureContent(tabId);
  if (!ready) return false;
  try { const r = await withTimeout(chrome.tabs.sendMessage(tabId, msg), 8000, 'sendToTab'); return !!(r && r.ok); } catch (_) { return false; }
}

async function sendHighlight(tabId, cmd) {
  const ready = await ensureContent(tabId);
  if (!ready) return false;
  try {
    const r = await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'highlight', cmd }), 8000, 'highlight');
    return !!(r && r.ok);
  } catch (_) { return false; }
}

/* ── 把指定窗口恢复并聚焦（取消最小化→置前） ─────────────── */

/* 把窗口设为「最大化」并确认（普通窗口最大化，不进入 F11 全屏）；已经是最大化则不动 */
async function ensureMaximized(winId) {
  try {
    const w = await chrome.windows.get(winId);
    if (!w) return false;
    if (w.state === 'maximized') return true;
    if (w.state === 'minimized') {
      // 从最小化直接最大化在部分系统无效：先还原成普通窗口再最大化
      await chrome.windows.update(winId, { state: 'normal' });
      await new Promise(r => setTimeout(r, 120));
    }
    await chrome.windows.update(winId, { focused: true });
    await chrome.windows.update(winId, { state: 'maximized' });
    let c = await chrome.windows.get(winId);
    if (c && c.state !== 'maximized') {
      await new Promise(r => setTimeout(r, 180));
      await chrome.windows.update(winId, { focused: true });
      await chrome.windows.update(winId, { state: 'maximized' });
      c = await chrome.windows.get(winId);
    }
    return !!(c && c.state === 'maximized');
  } catch (_) { return false; }
}

/* 聚焦目标窗口；wantMaximized 时确保它是「最大化」窗口（不会帮用户按 F11 / 进入全屏）。
   返回 { focused, state }，state 为操作后的真实窗口状态。 */
async function focusWindow(winId, wantMaximized) {
  if (winId == null) return { focused: false, state: '' };
  let ok = false, state = '';
  try {
    const w = await chrome.windows.get(winId);
    if (w && w.state === 'minimized') {
      await chrome.windows.update(winId, { state: 'normal' });
    }
    await chrome.windows.update(winId, { focused: true });
    const chk = await chrome.windows.get(winId);
    ok = !!(chk && chk.focused);
    state = (chk && chk.state) || '';
  } catch (_) { ok = false; }
  if (wantMaximized) {
    // 先聚焦再最大化；稍后再确认两次，确保保持最大化（仅普通最大化，不切全屏）
    await ensureMaximized(winId);
    try { const c = await chrome.windows.get(winId); state = (c && c.state) || state; } catch (_) {}
    setTimeout(() => ensureMaximized(winId), 800);
    setTimeout(() => ensureMaximized(winId), 1600);
  }
  return { focused: ok, state };
}

/* 向本浏览器内所有千川标签广播「只碰标记、不动页面」的消息（clear / sync 用） */
async function broadcastQc(msg) {
  let tabs = [];
  try { tabs = await chrome.tabs.query({}); } catch (_) { return 0; }
  let n = 0;
  for (const t of tabs) {
    if (!t.url || !t.url.includes(HOST)) continue;
    try { await withTimeout(chrome.tabs.sendMessage(t.id, msg), 5000, 'broadcast'); n++; } catch (_) {}
  }
  return n;
}

/* 点击软件里账号卡片的「开始监控」：打开（或激活）该账号的调控页标签 */
async function handleOpen(cmd) {
  const bid = await idReady;
  if (cmd.browserId && cmd.browserId !== bid) return;   // 只让目标浏览器的扩展执行
  let url = String(cmd.url || '');
  if (!/^https?:\/\//.test(url)) url = 'https://qianchuan.jinritemai.com/';
  let tabs = [];
  try { tabs = await chrome.tabs.query({}); } catch (_) {}
  const qc = tabs.filter(t => t.url && t.url.includes(HOST));
  const aavid = String(cmd.aavid || '');
  let target = null;
  if (cmd.exact_url) {
    // 「绑定直播间网址后跳转」：只找同一网址的标签（任意千川页面都行）；没有就在下面新开这个网址
    target = tabs.find(t => (t.url || '').split('#')[0] === url.split('#')[0]) || null;
  } else {
    // ① 之前监控的标签还在 → 直接激活
    if (cmd.tab_id != null) target = qc.find(t => t.id === cmd.tab_id) || null;
    // ② 同一千川户的投放管理 / 调控页还在 → 激活它
    if (!target && aavid) {
      target = qc.find(t => {
        const u = t.url || '';
        return u.indexOf('aavid=' + aavid) !== -1 && /\/uni-prom(\/detail)?(\?|$)/.test(u);
      }) || null;
    }
    // ③ 同一地址
    if (!target) target = qc.find(t => (t.url || '').split('#')[0] === url) || null;
  }
  let tabId = null, winId = null;
  if (target) {
    tabId = target.id; winId = target.windowId;
    try { await chrome.tabs.update(tabId, { active: true }); } catch (_) {}
    const tu = target.url || '';
    // 现存标签若不是「该账号的调控页」，让它直接打开保存的监控地址（「绑定网址跳转」模式不动网址）
    if (!cmd.exact_url && (!/\/uni-prom(\/detail)?(\?|$)/.test(tu) || (aavid && tu.indexOf('aavid=' + aavid) === -1))) {
      try { await chrome.tabs.update(tabId, { url }); } catch (_) {}
    }
  } else {
    try {
      const opt = { url, active: true };
      let win = null;
      try { win = await chrome.windows.getLastFocused(); } catch (_) {}
      if (win && win.id != null && win.type === 'normal') opt.windowId = win.id;
      const t = await chrome.tabs.create(opt);
      tabId = t.id; winId = t.windowId;
    } catch (e) {
      postAck({ seq: cmd.seq, ok: false, action: 'open', jump: !!cmd.exact_url, opened: false, focused: false,
                reason: 'create-failed', name: cmd.name || '', title: String(e) });
      return;
    }
  }
  let fw = { focused: false, state: '' };
  try { fw = await focusWindow(winId, cmd.maximized !== false); } catch (_) {}
  postAck({
    seq: cmd.seq, ok: true, action: 'open', jump: !!cmd.exact_url, opened: true,
    focused: !!fw.focused, maximized: fw.state === 'maximized', winState: fw.state || '',
    name: cmd.name || '', title: url
  });
  // 新标签加载 / 内容脚本就绪需要一点时间：稍后立刻采集上报几次，不等 5 分钟定时
  const kick = async () => {
    if (tabId == null) return;
    try { await ensureContent(tabId); } catch (_) {}
    try { await withTimeout(chrome.tabs.sendMessage(tabId, { type: 'extract', auto: false }), 30000, 'kick'); } catch (_) {}
    await collectAll();
  };
  setTimeout(kick, 1800);
  setTimeout(kick, 4500);
  setTimeout(kick, 9000);
}

async function handleCommand(cmd) {
  if (!cmd) return;
  // 软件启动/重新打开时请求立即上报一次（只读采集）；手动「立即刷新」带 refresh=true：先 F5 刷新页面再采集
  if (cmd.action === 'report') { collectAll({ refresh: !!cmd.refresh }); return; }
  // 红色预警已解除（预算加上去/阈值调高）：只清掉该账号页面上的高亮与横幅（不切标签、不抢窗口、不全屏；
  // 同一浏览器里别的标签分组 / 别的账号页面不受影响）
  if (cmd.action === 'clear') {
    const hk = String(cmd.monitor || '');
    if (pendingHighlight && (!hk || String(pendingHighlight.monitor || '') === hk)) {
      pendingHighlight = null; pendingTabId = null; pendingAt = 0; pendingFull = false; pendingWinId = null;
    }
    if (hk) {
      const rec = hlByMon[hk];
      delete hlByMon[hk];
      if (rec) await sendToTab(rec.tabId, { type: 'clearHighlight' });
    } else {
      for (const k in hlByMon) delete hlByMon[k];
      await broadcastQc({ type: 'clearHighlight' });
    }
    postAck({ seq: cmd.seq, ok: true, action: 'clear', name: cmd.name || '' });
    return;
  }
  // 红色名单减少但仍有命中：原地同步该账号的横幅/圈选（同样不抢窗口、不全屏）
  if (cmd.action === 'sync') {
    const hs0 = cmd.hits || [];
    const hk = String(cmd.monitor || '');
    const rec = hk ? (hlByMon[hk] || null) : null;
    if (hk) {
      if (!hs0.length) delete hlByMon[hk];
      else if (rec) {
        rec.cmd = Object.assign({}, rec.cmd, {
          hits: hs0,
          rules: cmd.rules || rec.cmd.rules,
          red_pct: (cmd.red_pct != null ? cmd.red_pct : rec.cmd.red_pct),
          orange_pct: (cmd.orange_pct != null ? cmd.orange_pct : rec.cmd.orange_pct),
          threshold: (cmd.red_pct != null ? cmd.red_pct : rec.cmd.threshold)
        });
      }
    }
    if (pendingHighlight && (!hk || String(pendingHighlight.monitor || '') === hk)) {
      pendingHighlight = Object.assign({}, pendingHighlight, {
        hits: hs0,
        rules: cmd.rules || pendingHighlight.rules
      });
    }
    if (hk) {
      if (!hs0.length) { if (rec) await sendToTab(rec.tabId, { type: 'clearHighlight' }); }
      else if (rec) await sendToTab(rec.tabId, { type: 'syncHits', cmd: rec.cmd });
    } else {
      await broadcastQc({ type: 'syncHits', cmd });
    }
    postAck({ seq: cmd.seq, ok: true, action: 'sync', name: cmd.name || '' });
    return;
  }
  // 软件顶部「自动更新扩展」：从磁盘重新加载本扩展（读取最新 content.js / background.js），
  // 重载后由软件再发一次 report 指令，自动补注入内容脚本并重新采集
  if (cmd.action === 'reload_extension') {
    postAck({ seq: cmd.seq, ok: true, action: 'reload_extension', ver: EXT_VER, name: cmd.name || '' });
    setTimeout(() => { try { chrome.runtime.reload(); } catch (_) {} }, 500);
    return;
  }
  // 单个直播间 暂停 / 恢复监控：按账号单独暂停（同一浏览器里别的账号照常采集）；
  // 旧指令没带 acct 时等同暂停整个浏览器
  if (cmd.action === 'pause_monitor' || cmd.action === 'resume_monitor') {
    const bid = await idReady;
    const mp = await getPausedMap();
    const acct = String(cmd.acct || '');
    const pk = acct ? (bid + '|' + acct) : bid;
    if (cmd.action === 'pause_monitor') mp[pk] = true;
    else delete mp[pk];
    await setPausedMap(mp);
    postAck({ seq: cmd.seq, ok: true, action: cmd.action, name: cmd.name || '' });
    if (cmd.action === 'resume_monitor') collectAll();
    return;
  }
  if (cmd.action === 'open') { await handleOpen(cmd); return; }
  // 软件「🛠 追投助手」页面指令：采集 / 流速采样 / 勾选素材 / 追投并填数（异步执行，结果 POST 到软件 /asst）
  if (cmd.action === 'asst_run') { runAsstRun(cmd).catch(() => {}); return; }
  // 直播间设置 → 点某个被标记的监控网页：切到那个标签并把它所在窗口置前（不刷新、不改动页面）
  if (cmd.action === 'activate') {
    let t = null;
    try { t = await chrome.tabs.get(cmd.tab_id); } catch (_) {}
    if (!t) {
      // 标签可能被关闭 / 换了 id：按网址在本浏览器里找同网址标签
      try {
        const all = await chrome.tabs.query({});
        const u0 = String(cmd.url || '').split('#')[0];
        t = (u0 && all.find(x => (x.url || '').split('#')[0] === u0)) || null;
      } catch (_) {}
    }
    if (!t) {
      postAck({ seq: cmd.seq, ok: false, action: 'activate', focused: false, tab_id: cmd.tab_id,
                name: cmd.name || '', title: cmd.url || '', reason: 'tab-closed' });
      return;
    }
    try { await chrome.tabs.update(t.id, { active: true }); } catch (_) {}
    let fw = { focused: false, state: '' };
    try { fw = await focusWindow(t.windowId, false); } catch (_) {}
    postAck({ seq: cmd.seq, ok: true, action: 'activate', focused: !!fw.focused, tab_id: t.id,
              name: cmd.name || '', title: String(cmd.url || t.url || '').slice(0, 200), winState: fw.state || '' });
    return;
  }
  if (cmd.action !== 'focus') return;
  let tabs = [];
  try { tabs = await chrome.tabs.query({}); } catch (_) {}
  const qc = tabs.filter(t => t.url && t.url.includes(HOST));
  const isMon = (t, pr) => !!(pr && pr.hasTable && (!pr.detail || pr.tkActive || pr.hasName) && !/\/brand_bid\//.test(t.url || ''));
  const wantFull = cmd.maximized !== false;    // 默认：定位后保持浏览器最大化（普通最大化，不按 F11 全屏）
  const quickProbe = async (t, ms) => {
    try {
      const r = await withTimeout(chrome.tabs.sendMessage(t.id, { type: 'probe' }), ms || 1500, 'qprobe');
      return (r && r.ok) ? r : null;
    } catch (_) { return null; }
  };
  let target = null, probedOk = false, createdNew = false;
  // ① 软件指定了「正在监控的那张调控列表标签」：只探它一个（快），成立就直接用，不再等全部千川标签探测
  const cmdTab = (cmd.tab_id != null) ? (qc.find(x => x.id === cmd.tab_id) || null) : null;
  if (cmdTab) {
    const pr = await quickProbe(cmdTab, 1800);
    if (pr) {
      if (isMon(cmdTab, pr)) { target = { t: cmdTab, pr: pr }; probedOk = true; }
    } else {
      // 页面正在加载 / 刷新 / 内容脚本未就绪：仍优先用这张监控标签（后面补注入内容脚本），不再空等其它标签
      target = { t: cmdTab, pr: null };
    }
  }
  // ② 没指定 / 指定的标签已不是调控页：按「同账号标签分组 → 活动/标题更像调控页」短超时逐个探测，找到第一个就停
  if (!target) {
    const wantAcct = String(cmd.acct || '');
    const rank = t => {
      let s = 0;
      const u = t.url || '';
      if (t.active) s += 30;
      if (/\/uni-prom\/detail/.test(u)) s += 20;
      if (/\/uni-prom(\?|$)/.test(u)) s += 10;
      if (/brand_bid/.test(u)) s -= 50;
      return -s;
    };
    const order = qc.slice().sort((a, b) => rank(a) - rank(b));
    const grpTabs = [];
    if (wantAcct.indexOf('g:') === 0) {
      const wantTitle = wantAcct.slice(2);
      for (const x of qc) {
        const gid = (x.groupId != null && x.groupId >= 0) ? x.groupId : -1;
        if (gid < 0) continue;
        try { const tg = await chrome.tabGroups.get(gid); if (tg && String(tg.title || '').trim() === wantTitle) grpTabs.push(x); } catch (_) {}
      }
    }
    const seen = {}; const tries = [];
    grpTabs.concat(order).forEach(x => { if (!seen[x.id]) { seen[x.id] = 1; tries.push(x); } });
    for (const t of tries.slice(0, 10)) {
      const pr = await quickProbe(t, 1200);
      if (pr && isMon(t, pr)) { target = { t: t, pr: pr }; probedOk = true; break; }
    }
  }
  // ③ 兜底：所有千川标签都停在素材 / 追投任务等非调控页时，用软件带来的监控地址新开一个调控页标签再定位
  if (!target) {
    const murl = String(cmd.monitor_url || '');
    if (/^https?:\/\//.test(murl)) {
      try {
        const opt = { url: murl, active: true };
        const anyQc = qc[0];
        if (anyQc && anyQc.windowId != null) opt.windowId = anyQc.windowId;
        const nt = await chrome.tabs.create(opt);
        target = { t: nt, pr: null };
        createdNew = true;
      } catch (_) {}
    }
  }
  if (!target) {
    pendingHighlight = null; pendingTabId = null; pendingAt = 0; pendingFull = false; pendingWinId = null;
    postAck({ seq: cmd.seq, ok: false, focused: false, reason: 'no-monitor-tab', name: cmd.name, title: '未找到已打开的调控页面' });
    return;
  }

  pendingHighlight = cmd;
  pendingTabId = target.t.id;
  pendingAt = Date.now();
  pendingFull = wantFull;
  pendingWinId = target.t.windowId;
  // 记住该账号的红色名单与它所在的标签：定时 F5 刷新后只给这个标签恢复页面横幅与圈选
  hlByMon[String(cmd.monitor || ('tab:' + target.t.id))] = { tabId: target.t.id, cmd };

  // 1) 先把目标标签设为激活，再把标签所在窗口聚焦并确保最大化（只动这个窗口，不碰其他浏览器窗口）
  try { await chrome.tabs.update(target.t.id, { active: true }); } catch (_) {}
  const fw = await focusWindow(target.t.windowId, wantFull);
  const focused = !!fw.focused;

  // 2) 内容脚本：刚 probe 通就不用再确认；新开标签等加载完成后再注入
  let ready = probedOk;
  if (!ready) {
    if (createdNew) {
      const loaded = await new Promise(res => {
        let done = false;
        const fin = v => { if (done) return; done = true; try { chrome.tabs.onUpdated.removeListener(onU); } catch (_) {} res(v); };
        const onU = (id, info) => { if (id === target.t.id && info && info.status === 'complete') fin(true); };
        try { chrome.tabs.onUpdated.addListener(onU); } catch (_) {}
        setTimeout(() => fin(false), 16000);
      });
      ready = loaded ? await ensureContent(target.t.id) : false;
    } else {
      ready = await ensureContent(target.t.id);
    }
  }
  if (!ready && !createdNew) {
    pendingHighlight = null; pendingTabId = null; pendingAt = 0; pendingFull = false; pendingWinId = null;
    postAck({ seq: cmd.seq, ok: false, focused: false, reason: 'inject-failed', name: cmd.name, title: target.t.title || '' });
    return;
  }
  if (createdNew) {
    postAck({ seq: cmd.seq, ok: true, action: 'focus', focused: focused, created: true,
              maximized: fw.state === 'maximized', winState: fw.state || '', tab_id: target.t.id,
              name: cmd.name || '', title: '原标签不在调控页 → 已新开调控页并定位' });
  }

  // 3) 页面切换/渲染需要时间：立即发一次；若 1.2 秒后还没确认（页面刚跳转导致内容脚本被卸载）再补发
  setTimeout(() => {
    if (pendingAlive() && pendingHighlight.seq === cmd.seq) sendHighlight(target.t.id, cmd);
  }, createdNew ? 400 : 150);
  setTimeout(() => {
    if (pendingAlive() && pendingHighlight.seq === cmd.seq) sendHighlight(target.t.id, cmd);
  }, createdNew ? 1600 : 1200);
  if (!focused) {
    setTimeout(() => focusWindow(target.t.windowId, wantFull), 400);
  } else if (wantFull) {
    setTimeout(() => ensureMaximized(target.t.windowId), 1800);
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === 'budgetChanged') {
    // 页面检测到命中任务的预算/占比刚变了（例如用户加完预算）：立刻采集上报一次，不等 1 分钟定时
    const now = Date.now();
    if (now - lastBudgetReport > 2500) {
      lastBudgetReport = now;
      collectAll();
    }
    sendResponse({ ok: true });
    return;
  }
  if (msg && msg.type === 'needHighlight' && sender && sender.tab) {
    if (pendingAlive() && (!pendingTabId || pendingTabId === sender.tab.id)) {
      sendHighlight(sender.tab.id, pendingHighlight);
    } else {
      // 页面被定时 F5 刷新后重新加载完成：按这个标签所属账号的红色名单补回它自己的横幅与圈选
      const rec = hlForTab(sender.tab.id);
      if (rec && (rec.cmd.hits || []).length) sendHighlight(sender.tab.id, rec.cmd);
    }
    sendResponse({ ok: true });
    return;
  }
  if (msg && msg.type === 'highlightAck') {
    const cmd = pendingHighlight;
    const seq = (cmd && cmd.seq) || msg.seq || 0;
    const winId = pendingWinId;
    const name = (cmd && cmd.name) || '';
    pendingHighlight = null;
    pendingTabId = null;
    pendingAt = 0;
    pendingFull = false;
    pendingWinId = null;
    if (seq) {
      // 读取窗口真实状态再回报（而不是只回报「要求全屏」）
      (async () => {
        let full = false, maxed = false, state = '';
        try {
          if (winId != null) {
            const w = await chrome.windows.get(winId);
            state = (w && w.state) || '';
            full = state === 'fullscreen';
            maxed = state === 'maximized';
          }
        } catch (_) {}
        postAck({
          seq,
          ok: true,
          focused: !!msg.focused,
          fullscreen: full,
          maximized: maxed,
          winState: state,
          reason: msg.focused ? '' : (msg.reason || 'not-found'),
          name,
          title: msg.title || ''
        });
      })();
    }
    sendResponse({ ok: true });
    return;
  }
});

// 内容脚本的每秒心跳：唤醒 service worker 并立刻取指令
chrome.runtime.onConnect.addListener(port => {
  if (port.name !== 'qc-live') return;
  ports.add(port);
  port.onDisconnect.addListener(() => ports.delete(port));
  port.onMessage.addListener(m => { if (m && m.type === 'poll') pollCommands(); });
});

// service worker 存活期间自身也保持 1 秒轮询；被回收后靠 alarms / 心跳重建
/* v1.16.0：标签页顺序 / 增删变化 → 上报标签布局；采集后也补一次布局（软件按序号显示直播间） */
try {
  const onLayout = () => scheduleTabLayout(450);
  if (chrome.tabs.onMoved) chrome.tabs.onMoved.addListener(onLayout);
  if (chrome.tabs.onAttached) chrome.tabs.onAttached.addListener(onLayout);
  if (chrome.tabs.onDetached) chrome.tabs.onDetached.addListener(onLayout);
  if (chrome.tabs.onRemoved) chrome.tabs.onRemoved.addListener(onLayout);
  if (chrome.tabs.onCreated) chrome.tabs.onCreated.addListener((t) => { if (t && isQcUrl(t.url)) scheduleTabLayout(900); });
  if (chrome.tabs.onUpdated) chrome.tabs.onUpdated.addListener((id, info, t) => { if (t && isQcUrl(t.url) && (info.status === 'complete' || info.title)) scheduleTabLayout(700); });
  if (chrome.windows && chrome.windows.onCreated) chrome.windows.onCreated.addListener(onLayout);
  if (chrome.windows && chrome.windows.onRemoved) chrome.windows.onRemoved.addListener(onLayout);
} catch (_) {}
setTimeout(() => { scheduleTabLayout(1200); }, 1200);

setInterval(pollCommands, 1000);
pollCommands();   // 启动（含扩展重载/自动更新）后立刻取一次指令，尽快响应软件的重载与采集请求
chrome.alarms.create('cmd_poll', { periodInMinutes: 0.5, delayInMinutes: 0.01 });
// 定时采集：每 5 分钟一轮，每轮先 F5 刷新监控页再读取；已有 5 分钟闹钟则沿用，不重置计时
chrome.alarms.get('qc_poll', a => {
  if (!a || a.periodInMinutes !== 5) {
    chrome.alarms.create('qc_poll', { periodInMinutes: 5, delayInMinutes: 0.1 });
  }
});
/* 扩展每 5 分钟的计划刷新闹钟：软件在线时由软件接管周期（先计划监控采样 → 采样完成后再让软件下发 report?refresh=1 刷新调控页），
   闹钟这边不再自行 F5，避免采样期间网页被刷新；软件不在时回退为原先的「每 5 分钟刷新监控页」行为。 */
async function softRefreshFromAlarm() {
  try {
    const bid = await idReady;
    const res = await withTimeout(fetch('http://127.0.0.1:8765/cycle?bid=' + encodeURIComponent(bid), { cache: 'no-store' }), 1800, 'cycle');
    if (res && res.ok) {
      const j = await res.json();
      if (j && j.ok && j.managed) return;
    }
  } catch (_) {}
  collectAll({ refresh: true });
}
chrome.alarms.onAlarm.addListener(a => {
  if (a.name === 'qc_poll') softRefreshFromAlarm();
  else if (a.name === 'cmd_poll') pollCommands();
});
chrome.runtime.onInstalled.addListener(() => {
  try { chrome.alarms.create('qc_poll', { periodInMinutes: 5, delayInMinutes: 0.1 }); } catch (_) {}
  pollCommands(); collectAll();
});
chrome.runtime.onStartup.addListener(() => { pollCommands(); collectAll(); });

let debounce = null;
chrome.tabs.onUpdated.addListener((id, info, tab) => {
  if (info.status === 'complete' && tab.url && tab.url.includes(HOST)) {
    if (pendingAlive() && (!pendingTabId || pendingTabId === id)) {
      setTimeout(() => sendHighlight(id, pendingHighlight), 1200);
    }
    if (Date.now() < suppressAutoUntil) return;   // 本轮定时 F5 刷新引起的加载完成，不重复触发采集
    clearTimeout(debounce);
    debounce = setTimeout(() => collectAll(), 3000);
  }
});
