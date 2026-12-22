/*
 * 千川追投批量助手 - 纯逻辑层（不依赖 DOM / chrome API，可在 Node 中单测）
 * 职责：字段词典（只用于认表头）、表头映射、行解析、素材浮层解析、计划组归并、按素材ID核对勾选、素材审计、脱敏诊断、日志导出。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.QFCore = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  /* ------------------------------------------------------------------ *
   * 字段词典：只用于从列表表头认出各列（不复制、不填写任何表单字段）
   * ------------------------------------------------------------------ */
  var FIELDS = [
    { key: 'planName', label: '计划名称', keywords: ['计划名称', '追投计划名称', '计划名', '任务名称', '追投任务名称', '追投任务名'] },
    { key: 'product', label: '商品', keywords: ['商品名称', '商品信息', '商品'] },
    { key: 'materials', label: '素材ID', keywords: ['素材id', '素材编号', '素材'] },
    { key: 'budget', label: '预算', keywords: ['日预算', '总预算', '计划预算', '预算', '调控预算'] },
    { key: 'bid', label: '出价', keywords: ['成交出价', '转化出价', '支付出价', '出价'] },
    { key: 'roi', label: 'ROI目标', keywords: ['roi目标', '支付roi目标', 'roi 目标'] },
    { key: 'roi1h', label: '1小时ROI目标', keywords: ['1小时净成交roi目标', '1小时净成交roi', '净成交roi目标', '1小时roi目标'] },
    { key: 'schedule', label: '投放时段', keywords: ['投放时段', '投放时间', '投放日期', '投放周期'] },
    { key: 'conversionGoal', label: '转化目标', keywords: ['转化目标', '优化目标', '营销目标'] },
    { key: 'targeting', label: '定向', keywords: ['定向包', '人群定向', '定向'] },
    { key: 'deliveryMode', label: '投放方式', keywords: ['投放方式', '投放模式', '出价方式'] },
    { key: 'landing', label: '投放位置/落地页', keywords: ['投放位置', '落地页', '直播间', '抖音号'] },
    // 追投任务列表常见列（只用于表头识别打分，不参与任何复制/填写）
    { key: 'chaseMode', label: '追投方式', keywords: ['追投方式', '追投类型'] },
    { key: 'duration', label: '追投时长', keywords: ['调控时长', '追投时长'] },
    { key: 'status', label: '状态', keywords: ['投放状态', '计划状态', '调控状态', '任务状态', '状态'] },
    { key: 'group', label: '计划组', keywords: ['追投计划组', '计划组名称', '计划组'] },
    { key: 'planId', label: '计划ID', keywords: ['追投计划id', '计划id', '计划编号', '追投任务id', '任务id', '追投任务编号'] }
  ];

  var FIELD_BY_KEY = {};
  FIELDS.forEach(function (f) { FIELD_BY_KEY[f.key] = f; });

  // 明显的效果指标列，不参与配置映射（除非表头与字段名完全一致）
  var METRIC_WORDS = ['消耗', '成交金额', '成交订单', '订单数', '播放', '展示', '点击', '点击率', '余额', '成本', '成交单价', '成交roi', '支付roi', '转化数', '成交人数', '曝光'];

  /* ------------------------------------------------------------------ *
   * 基础工具
   * ------------------------------------------------------------------ */
  function norm(s) {
    return String(s == null ? '' : s).replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
  }

  function normHeader(s) {
    return norm(s).toLowerCase()
      .replace(/[（(][^）)]*[）)]/g, '')
      .replace(/[\s:：*＊]/g, '');
  }

  function uniq(arr) {
    var seen = {}, out = [];
    (arr || []).forEach(function (v) {
      var k = String(v);
      if (v != null && v !== '' && !seen[k]) { seen[k] = 1; out.push(k); }
    });
    return out;
  }

  function extractIds(text) {
    var m = String(text == null ? '' : text).match(/\d{14,24}/g) || [];
    return uniq(m);
  }

  function stripPrefix(text) {
    // 去掉 “ID: 183...” / “计划ID：183...” / “追投任务ID：183...” 之类的片段后剩余的文本
    return norm(text)
      .replace(/(?:^|\s)[\u4e00-\u9fa5A-Za-z]{0,8}\s*id\s*[:：]?\s*\d{14,24}/ig, ' ')
      .replace(/(?:追投计划|追投任务|计划|任务|商品)\s*id\s*[:：]?\s*\d{14,24}/ig, ' ')
      .replace(/(?:^|\s)id\s*[:：]?\s*$/i, ' ')
      .replace(/\d{14,24}/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function isMetricHeader(h) {
    var n = normHeader(h);
    if (!n) return true;
    for (var i = 0; i < METRIC_WORDS.length; i++) if (n.indexOf(METRIC_WORDS[i]) !== -1) return true;
    return false;
  }

  /* ------------------------------------------------------------------ *
   * 表头映射
   * ------------------------------------------------------------------ */
  /**
   * @param {string[]} headers 表头文本
   * @param {Object} extra     {key: '额外关键词,用逗号分隔'} 来自设置
   * @returns {{headerMap:Object, headerIdx:Object, keys:string[]}}
   *   headerMap: key -> cell index
   */
  function mapHeaders(headers, extra) {
    var normed = (headers || []).map(normHeader);
    var headerMap = {};
    var scores = {};

    for (var i = 0; i < normed.length; i++) {
      var h = normed[i];
      if (!h) continue;
      var best = null;
      for (var j = 0; j < FIELDS.length; j++) {
        var f = FIELDS[j];
        var labels = [f.label, f.key].concat(f.keywords || []);
        if (extra && extra[f.key]) labels = labels.concat(String(extra[f.key]).split(/[,，;；\n]/).map(normHeader).filter(Boolean));
        labels = labels.map(normHeader).filter(Boolean);

        var metric = isMetricHeader(h);
        for (var k = 0; k < labels.length; k++) {
          var kw = labels[k];
          var exact = kw === h;
          if (metric && !exact) continue;
          if (!exact && h.indexOf(kw) === -1) continue;
          // 精确匹配优先；包含匹配时，关键词越贴合表头（多余字符越少）得分越高，
          // 例如“支付ROI目标”应优先于“1小时净成交ROI目标”。
          var score = (exact ? 1000 : 0) + kw.length * 10 - (exact ? 0 : Math.max(0, h.length - kw.length));
          if (!best || score > best.score) best = { key: f.key, score: score, exact: exact, kw: kw };
        }
      }
      if (!best) continue;
      if (headerMap[best.key] == null || best.score > scores[best.key]) {
        headerMap[best.key] = i;
        scores[best.key] = best.score;
      }
    }

    // 素材列：表头可能只写“素材”/“素材首段”，补一次弱匹配
    if (headerMap.materials == null) {
      for (var m = 0; m < normed.length; m++) {
        if (normed[m] === '素材' || normed[m] === '素材首段' || normed[m] === '视频素材') { headerMap.materials = m; break; }
      }
    }
    return { headerMap: headerMap, keys: Object.keys(headerMap) };
  }

  /* ------------------------------------------------------------------ *
   * 计划组标识
   * ------------------------------------------------------------------ */
  function detectGroupHeader(text) {
    var t = norm(text);
    if (!t) return null;
    // 全域推广「追投任务」列表顶部的汇总行：如 “共13条任务  9300.00  / …”
    var sm = t.match(/^共\s*(\d+)\s*条(?:任务|计划)/);
    if (sm) return { id: 'uni-count-' + sm[1], name: '追投计划组（共' + sm[1] + '条任务）' };
    var idm = t.match(/(?:追投计划|计划组|追投任务组)\s*id\s*[:：]?\s*(\d{14,24})/i);
    if (idm) {
      var dm = t.match(/(20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}[\s_T]+\d{1,2}:\d{2}(?::\d{2})?)/);
      return { id: idm[1], name: '追投计划组 ' + (dm ? dm[1] : idm[1]) };
    }
    // 仅当“追投计划”与日期之间是空白符时才视为分组标题；计划名称通常是“追投计划_2025-..-.._A”，避免误判
    var dm2 = t.match(/^(追投计划|计划组|追投任务组)[ \t]+(20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}[ \t]+\d{1,2}:\d{2}(?::\d{2})?)(?:$|\s)/);
    if (dm2) return { id: '', name: '追投计划组 ' + dm2[2] };
    return null;
  }

  function stripDateTime(name) {
    return norm(name)
      .replace(/20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:[\s_T]+\d{1,2}:\d{2}(?::\d{2})?)?/g, ' ')
      .replace(/(?:[\s_\-]*(?:副本|复制|copy)\s*\d*|[（(]\d+[）)])\s*$/i, '')
      .replace(/\s*([_\-])\s*/g, '$1')
      .replace(/([_\-])\1+/g, '$1')
      .replace(/\s+/g, ' ')
      .replace(/^[\s_\-:：]+|[\s_\-:：]+$/g, '')
      .trim();
  }

  /* ------------------------------------------------------------------ *
   * 行解析
   * ------------------------------------------------------------------ */
  /**
   * @param {string[]} cells   每个单元格的可见文本
   * @param {Object}   ctx     {headers, headerMap, extraIds: string[]（来自行的属性/图片链接）}
   */
  function parseRow(cells, ctx) {
    ctx = ctx || {};
    var headerMap = ctx.headerMap || {};
    var headers = ctx.headers || [];
    cells = cells || [];

    var raw = {};
    headers.forEach(function (h, i) { if (h && raw[h] == null) raw[h] = norm(cells[i]); });

    function cell(key) {
      var idx = headerMap[key];
      return idx == null ? '' : norm(cells[idx]);
    }

    var fields = {};
    var ids = {};

    // 计划名称 / 计划ID
    var nameCell = cell('planName');
    var nameIds = extractIds(nameCell);
    var name = stripPrefix(nameCell);
    var idText = cell('planId');
    var idFromCol = extractIds(idText);
    var planId = idFromCol[0] || nameIds[0] || '';
    if (nameIds.length && nameIds[0] === planId) name = stripPrefix(nameCell.replace(nameIds[0], ' '));
    if (!name && nameCell) name = stripPrefix(nameCell);
    if (name) fields.planName = name;
    if (planId) fields.planId = planId;
    ids.planIds = uniq(idFromCol.concat(nameIds));

    // 素材ID：素材单元格文本 + 素材单元格属性/图片链接；仍没有时用整行（属性/文本）里的长数字兜底
    var matCell = cell('materials');
    var matCellIds = extractIds(matCell);
    var matIds = matCellIds.concat(ctx.extraIds || []);
    if (!matIds.length && ctx.rowIds && ctx.rowIds.length) {
      matIds = ctx.rowIds.filter(function (x) { return x !== planId && nameIds.indexOf(x) === -1; });
    }
    matIds = uniq(matIds.filter(function (x) { return x !== planId && nameIds.indexOf(x) === -1; }));
    ids.materialIds = matIds;
    if (!matIds.length && matCell && matCell !== '-' && matCell !== '--') fields.materialsText = matCell;
    // 素材列常只显示“共6条视频/共4条视频”：记下应有条数，读取素材浮层后用来判断是否读全
    var countMatch = matCell.match(/共\s*(\d+)\s*条/);
    var materialCount = countMatch ? (parseInt(countMatch[1], 10) || 0) : 0;

    ['product', 'budget', 'schedule', 'conversionGoal', 'targeting', 'deliveryMode', 'landing', 'chaseMode', 'duration', 'bid', 'roi', 'roi1h', 'status', 'group'].forEach(function (key) {
      var v = cell(key);
      if (v && v !== '-' && v !== '--') fields[key] = v;
    });

    return {
      planId: planId,
      name: name || planId || '未命名计划',
      materialIds: matIds,
      materialCount: materialCount,
      groupName: fields.group || '',
      fields: fields,
      raw: raw
    };
  }

  /**
   * 解析素材浮层（鼠标停在素材列“共N条视频”上时展开的列表）的文本，提取每个素材的 ID 与名称。
   * 浮层里每条素材通常形如：
   *   57616360_图文_唯品大牌日…-价格-软文推广-商家视角-蔡-毛
   *   素材ID: 7718951722897899611
   * @param {string} text 浮层的 innerText
   * @returns {Array<{id:string, name:string}>}
   */
  function parseMaterialPopoverText(text) {
    var s = String(text == null ? '' : text).replace(/\u00a0/g, ' ').replace(/\r\n?/g, '\n');
    var items = [], seen = {};
    if (!s) return items;
    var re = /素材\s*ID\s*[:：]?\s*(\d{10,25})/gi;
    var m, lastEnd = 0;
    while ((m = re.exec(s))) {
      var id = m[1];
      var chunk = s.slice(lastEnd, m.index);
      lastEnd = re.lastIndex;
      if (seen[id]) continue;
      seen[id] = 1;
      var lines = chunk.split('\n').map(norm).filter(function (x) {
        if (!x) return false;
        if (/^(视频|图片|素材|素材\s*ID.*|共\s*\d+\s*条.*)$/i.test(x)) return false;
        if (/^[\d\s.,%¥￥+\-:：/]+$/.test(x)) return false; // 时长/播放量之类纯数字行
        if (/(计划|任务|账户|店铺|广告)\s*ID/i.test(x)) return false; // 其他对象的ID行不算素材名称
        return true;
      });
      var name = '';
      for (var i = lines.length - 1; i >= 0; i--) {
        if (lines[i].length >= 4 && /[\u4e00-\u9fa5A-Za-z]/.test(lines[i])) { name = lines[i]; break; }
      }
      items.push({ id: id, name: name.slice(0, 120) });
    }
    return items;
  }

  /**
   * 从“任意悬停/点击浮层”的可见文本里提取素材（比 parseMaterialPopoverText 更宽松，真实页面兜底用）：
   *  1) 先按 “素材ID: 数字” 严格解析；
   *  2) 再按 “素材ID / 视频ID / 素材编号 / ID + 12–25 位数字”（排除计划/任务/账户/店铺/广告类 ID）；
   *  3) 最后按浮层里任意 14–25 位连续数字兜底。
   * @param {string} text
   * @param {{excludeIds?:string[]}} [opts] 需要排除的 ID（如当前行的计划ID）
   */
  function parseMaterialOverlayText(text, opts) {
    opts = opts || {};
    var ex = {};
    (opts.excludeIds || []).forEach(function (id) { if (id) ex[String(id)] = 1; });
    function keep(it) { return it && it.id && !ex[String(it.id)]; }

    var strict = parseMaterialPopoverText(text).filter(keep);
    if (strict.length) return strict;

    var s = String(text == null ? '' : text).replace(/\u00a0/g, ' ').replace(/\r\n?/g, '\n');
    if (!s) return [];
    var lines = s.split('\n').map(norm).filter(Boolean);
    var out = [], seen = {};
    function push(id, name, lineIdx) {
      id = String(id);
      if (!id || ex[id] || seen[id]) return;
      seen[id] = 1;
      var nm = name || '';
      if (!nm) {
        for (var j = lineIdx - 1; j >= 0 && j >= lineIdx - 4; j--) {
          var l = lines[j];
          if (!l || l.length < 4) continue;
          if (/^(视频|图片|素材|素材\s*ID.*|共\s*\d+\s*条.*)$/i.test(l)) continue;
          if (/^[\d\s.,%¥￥+\-:：/]+$/.test(l)) continue;
          if (!/[\u4e00-\u9fa5A-Za-z]/.test(l)) continue;
          if (/\d{12,25}/.test(l)) continue;
          nm = l; break;
        }
      }
      out.push({ id: id, name: nm.slice(0, 120) });
    }

    // 2) 带标签的 ID（“素材ID / 视频ID / 素材编号 / ID：数字”）
    var labelRe = /(计划组?|任务|账户|店铺|广告|素材|视频|创意|作品|内容)?\s*(?:ID|编号)\s*[:：]?\s*(\d{12,25})/gi;
    var m;
    while ((m = labelRe.exec(s))) {
      if (/计划|任务|账户|店铺|广告/.test(m[1] || '')) continue;
      var li = s.slice(0, m.index).split('\n').length - 1;
      var l = lines[li] || '';
      var rest = l.replace(m[0], ' ').replace(/^[\s:：\-—|/]+|[\s:：\-—|/]+$/g, '');
      var name = '';
      if (rest.length >= 4 && !/^(素材|视频|图片|ID)$/i.test(rest) && !/(计划|任务|账户|店铺|广告)/.test(rest) && /[\u4e00-\u9fa5A-Za-z]/.test(rest) && !/\d{12,25}/.test(rest)) name = rest;
      push(m[2], name, li);
    }
    if (out.length) return out;

    // 3) 浮层里任意 14–25 位连续数字兜底
    lines.forEach(function (l, li) {
      var re = /\d{14,25}/g, mm;
      while ((mm = re.exec(l))) {
        var before = l.charAt(mm.index - 1), after = l.charAt(re.lastIndex);
        if (/\d/.test(before) || /\d/.test(after)) continue;
        var rest2 = (l.slice(0, mm.index) + ' ' + l.slice(re.lastIndex)).replace(/[\s:：\-—|/]+/g, ' ').trim();
        var nm = (rest2.length >= 4 && /[\u4e00-\u9fa5A-Za-z]/.test(rest2) && !/^(素材|视频|图片|ID)$/i.test(rest2)) ? rest2 : '';
        push(mm[0], nm, li);
      }
    });
    return out;
  }

  /* ------------------------------------------------------------------ *
   * 计划组归并
   * mode: 'auto' | 'header' | 'prefix' | 'single'
   * records: [{id, name, groupHeader?:{id,name}}]  按页面顺序
   * 返回 groups: [{key, name, planIds}]
   * ------------------------------------------------------------------ */
  function assignGroups(records, mode) {
    records = records || [];
    mode = mode || 'auto';
    var hasHeader = records.some(function (r) { return r.groupHeader; });
    if (mode === 'auto') mode = hasHeader ? 'header' : 'prefix';

    var groups = [];
    var map = {};
    function touch(key, name) {
      if (!map[key]) { map[key] = { key: key, name: name || '未命名计划组', planIds: [] }; groups.push(map[key]); }
      else if (name && map[key].name === '未命名计划组') map[key].name = name;
      return map[key];
    }

    records.forEach(function (r) {
      var g;
      if (mode === 'single') {
        g = touch('p:' + r.id, r.name || r.id);
      } else if (mode === 'header') {
        // 列表采集时，记录上已附带“所属分组标题行”（同一视图内最近的上方分组行）
        if (r.groupHeader) {
          var gh = r.groupHeader;
          g = touch('g:' + (gh.id || gh.name || '无名组'), gh.name || '追投计划组');
        } else {
          g = touch('g:未分组', '未分组的计划');
        }
      } else {
        var prefix = stripDateTime(r.name) || '未命名计划组';
        g = touch('n:' + prefix, prefix);
      }
      if (g.planIds.indexOf(r.id) === -1) g.planIds.push(r.id);
      r.groupKey = g.key;
    });

    return groups;
  }

  /* ------------------------------------------------------------------ *
   * 追投计划：记录数据 → 生成要填进“追投”弹窗的字段
   * ------------------------------------------------------------------ */
  // 把 "2,300.00" / "¥180" / "10.11" 之类清成输入框能接受的数字字符串（去掉千分位、货币符号与多余的 .00）
  function cleanNumber(v) {
    var s = norm(v).replace(/[,，¥￥元\s]/g, '').replace(/／.*$/, '');
    if (!/^-?\d+(\.\d+)?$/.test(s)) return '';
    if (s.indexOf('.') !== -1) s = s.replace(/0+$/, '').replace(/\.$/, '');
    return s;
  }

  function pad2(n) { return n < 10 ? '0' + n : '' + n; }

  function buildTaskName(plan, mode, opts) {
    opts = opts || {};
    var d = opts.now ? new Date(opts.now) : new Date();
    var date = d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate());
    var time = pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
    var modeLabel = mode === 'volume' ? '放量' : '控成本';
    var tpl = opts.template || '{plan}'; // 默认与复刻任务同名（直接照抄来源计划名）；模板可在“设置”里改
    var planName = (plan && plan.name) || '';
    var name = String(tpl)
      .replace(/\{date\}/g, date).replace(/\{time\}/g, time)
      .replace(/\{mode\}/g, modeLabel).replace(/\{plan\}/g, planName);
    name = norm(name);
    if (!name) name = date + '_素材追投_' + time + '_' + modeLabel;
    if (name.length > 50) name = name.slice(0, 50);
    return name;
  }

  /*
   * 统一“有效 ROI”：ROI目标（支付ROI目标）和 1小时ROI目标 里有值的那个（两者不会同时有值；都有时优先 1小时ROI，与填写弹窗时的取值一致）
   * @returns {{value:number, field:'roi'|'roi1h'|'', label:string}}
   */
  function pickRoi(fields) {
    var f = fields || {};
    var r1 = cleanNumber(f.roi1h);
    if (r1) return { value: r1, field: 'roi1h', label: '1小时ROI' };
    var r = cleanNumber(f.roi);
    if (r) return { value: r, field: 'roi', label: '支付ROI' };
    return { value: 0, field: '', label: '' };
  }

  /**
   * 由采集到的计划数据生成“追投并填写数据”的填写单（纯逻辑，可单测）
   * @param {Object} plan { name, planId, fields:{budget,roi,roi1h,bid,duration} }
   * @param {'volume'|'cost'} mode 放量追投 / 控成本追投
   * @param {Object} [opts] { optimize: 'auto'|'roi'|'bid', template, now, taskName }
   */
  function buildInvestPlan(plan, mode, opts) {
    opts = opts || {};
    var f = (plan && plan.fields) || {};
    var budget = cleanNumber(f.budget);
    var roi = cleanNumber(f.roi);
    var roi1h = cleanNumber(f.roi1h);
    var bid = cleanNumber(f.bid);
    var duration = cleanNumber(f.duration);
    var warnings = [];
    var optimize = '';
    if (mode === 'cost') {
      var want = opts.optimize || 'auto';
      if (want === 'roi' || want === 'bid') {
        optimize = want;
        // 指定了 ROI / 出价 就按指定的优化目标来，不再自动改换；缺值的处理不同：
        // ROI 两个都空 → 由调用方拦下并提示先填（按钮标红）；出价为空 → 仍按出价模式打开弹窗，出价留空由人手动填
        if (optimize === 'roi' && !(roi || roi1h)) warnings.push('该计划没有记录到 ROI 目标（支付ROI目标 / 1小时净成交ROI目标）');
        if (optimize === 'bid' && !bid) warnings.push('该计划没有记录到出价（弹窗里“我的出价”留空，需要你手动填）');
      } else if (roi || roi1h) optimize = 'roi';
      else if (bid) optimize = 'bid';
      else optimize = '';
      if (!budget) warnings.push('该计划没有记录到调控预算');
    } else {
      if (!budget) warnings.push('该计划没有记录到调控预算（调控总预算）');
      if (!duration) warnings.push('该计划没有记录到追投时长（调控时长），弹窗里的“调控时长”需要你手动填一下');
    }
    var taskName = opts.taskName ? norm(opts.taskName) : buildTaskName(plan, mode, opts);
    var values = {
      budget: budget,
      taskName: taskName
    };
    if (mode === 'volume') {
      values.duration = duration;
    } else if (optimize === 'bid') {
      // 控成本·出价：只填出价字段（没出价就留空，不拿 ROI 顶替）
      values.bid = bid || null;
    } else {
      // 控成本·ROI：弹窗字段叫“1小时净成交ROI目标”，两个 ROI 字段取有值的那个
      values.roi = roi || roi1h;
      values.roi1h = roi1h || roi;
    }
    return {
      mode: mode, optimize: optimize, values: values,
      source: { planId: (plan && plan.planId) || '', name: (plan && plan.name) || '' },
      taskName: taskName, warnings: warnings
    };
  }

  /* ------------------------------------------------------------------ *
   * 任务记录去重（同名任务只记一次）与素材搜索
   * ------------------------------------------------------------------ */
  // 任务名称归一化 key：用于“同名任务已记录就不再收集”的判断
  function taskNameKey(name) {
    return norm(name).toLowerCase();
  }

  /**
   * 采集合并前判断（纯逻辑）：已记录 id 或同名任务都跳过，只收新任务；同批同名只留第一条。
   * 同名去重按账户隔离，不同账户可以有同名任务。
   * @param {Object} existing 已记录 S.records（id -> rec）
   * @param {Array} incoming 本次页面解析到的记录
   * @returns {{added:Array, skipped:Array, skippedNames:string[]}}
   */
  function mergeCapturedRecords(existing, incoming) {
    existing = existing || {};
    var knownIds = {};
    var byName = {};
    // 同名去重按账户隔离：不同账户可以有同名任务（各自独立记录），同一账户内同名只记一次
    function nk(r) { return ((r && r.accountKey) || 'unknown') + '\u001f' + taskNameKey(r && r.name); }
    Object.keys(existing).forEach(function (id) {
      knownIds[id] = 1;
      var r = existing[id];
      var k = r && taskNameKey(r.name);
      if (k) { var ak = nk(r); if (!byName[ak]) byName[ak] = id; }
    });
    var added = [];
    var skipped = [];
    var skippedNames = [];
    (incoming || []).forEach(function (r) {
      if (!r) return;
      if (knownIds[r.id]) {
        skipped.push({ id: r.id, name: r.name || '', reason: 'recorded', existingId: r.id });
        return;
      }
      var k = taskNameKey(r.name);
      if (k && byName[nk(r)]) {
        skipped.push({ id: r.id, name: r.name || '', reason: 'sameName', existingId: byName[nk(r)] });
        if (r.name && skippedNames.indexOf(r.name) === -1) skippedNames.push(r.name);
        return;
      }
      added.push(r);
      knownIds[r.id] = 1;
      if (k) byName[nk(r)] = r.id;
    });
    return { added: added, skipped: skipped, skippedNames: skippedNames };
  }

  function parseSearchIds(query) {
    var s = String(query == null ? '' : query);
    var parts = s.split(/[\s,，;；、|]+/);
    var out = [];
    parts.forEach(function (x) {
      x = x.trim();
      if (x && out.indexOf(x) === -1) out.push(x);
    });
    return out;
  }

  function searchMaterialRecords(records, query, opts) {
    opts = opts || {};
    var all = Array.isArray(records) ? records : [];
    var list = all.filter(function (r) {
      if (!r) return false;
      if (opts.accountKey && opts.accountKey !== 'all' && (r.accountKey || 'unknown') !== opts.accountKey) return false;
      if (opts.manualGroup && opts.manualGroup !== 'all') {
        var mg = r.manualGroup || '';
        if (opts.manualGroup === 'none') { if (mg) return false; }
        else if (mg !== opts.manualGroup) return false;
      }
      return true;
    });
    var tokens = parseSearchIds(query);
    var results = [];
    tokens.forEach(function (tid) {
      var hits = [];
      list.forEach(function (r) {
        if (!r) return;
        var ids = Array.isArray(r.materialIds) ? r.materialIds : [];
        if (ids.indexOf(tid) !== -1) hits.push(r);
      });
      results.push({ id: tid, hits: hits, count: hits.length });
    });
    var totalHits = 0;
    results.forEach(function (x) { totalHits += x.count; });
    // 同时包含全部素材ID（交集）的任务
    var intersection = [];
    if (tokens.length) {
      intersection = list.filter(function (r) {
        var ids = Array.isArray(r.materialIds) ? r.materialIds : [];
        return tokens.every(function (t) { return ids.indexOf(t) !== -1; });
      });
    }
    return {
      tokens: tokens, results: results, totalHits: totalHits, recordCount: list.length,
      totalCount: all.length, match: opts.match === 'all' ? 'all' : 'any',
      intersection: intersection, intersectionCount: intersection.length
    };
  }


  function collectMaterials(plans) {
    var map = {}, list = [];
    (plans || []).forEach(function (p) {
      (p.materialIds || []).forEach(function (mid) {
        if (!map[mid]) { map[mid] = { id: mid, planIds: [], count: 0 }; list.push(map[mid]); }
        if (map[mid].planIds.indexOf(p.id) === -1) { map[mid].planIds.push(p.id); map[mid].count++; }
      });
    });
    list.sort(function (a, b) { return b.count - a.count; });
    return list;
  }

  /**
   * 素材审计：目标素材ID集合 vs 创建页当前视图识别到的素材行
   * pageRows: [{ids:[...], checked:boolean}]
   */
  function auditMaterials(targetIds, pageRows) {
    var targets = uniq(targetIds || []);
    var tset = {};
    targets.forEach(function (id) { tset[id] = 1; });
    var pageIds = {};
    var matched = [], alreadyChecked = [], extraChecked = [];
    (pageRows || []).forEach(function (r) {
      var hit = (r.ids || []).filter(function (id) { return tset[id]; });
      (r.ids || []).forEach(function (id) { pageIds[id] = 1; });
      if (hit.length) {
        hit.forEach(function (id) { if (matched.indexOf(id) === -1) matched.push(id); });
        if (r.checked) hit.forEach(function (id) { if (alreadyChecked.indexOf(id) === -1) alreadyChecked.push(id); });
      } else if (r.checked && (r.ids || []).length) {
        (r.ids || []).forEach(function (id) { if (extraChecked.indexOf(id) === -1) extraChecked.push(id); });
      }
    });
    var missingOnPage = targets.filter(function (id) { return !pageIds[id]; });
    return {
      targets: targets,
      onPage: Object.keys(pageIds),
      matched: matched,
      alreadyChecked: alreadyChecked,
      missingOnPage: missingOnPage,
      extraChecked: extraChecked
    };
  }

  /* ------------------------------------------------------------------ *
   * 页面诊断（脱敏）：把当前页的结构摘要给开发者反馈适配问题用
   * ------------------------------------------------------------------ */
  function maskSensitive(text) {
    var s = String(text == null ? '' : text);
    if (!s) return '';
    // 邮箱
    s = s.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, function (m) { return m.split('@')[0].slice(0, 2) + '***@***'; });
    // 长数字：>=10 位（11 位手机号、14–24 位计划/素材/订单 ID 等）；8 位日期保留
    s = s.replace(/\d{10,}/g, function (m) { return m.slice(0, 4) + '***[' + m.length + '位]'; });
    // 长字母数字串（token / base64 / 哈希 / 视频串）
    s = s.replace(/[A-Za-z0-9_\-+/=.]{24,}/g, function (m) { return m.slice(0, 4) + '***[' + m.length + '字符]'; });
    return s;
  }

  function fmtTime(ts) {
    var d = new Date(ts || Date.now());
    function p(n) { return n < 10 ? '0' + n : '' + n; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function clip(s, n) {
    s = String(s == null ? '' : s);
    return s.length > n ? s.slice(0, n) + '…' : s;
  }

  /**
   * 把 dom.js 采集的结构摘要拼成可读、已脱敏的诊断文本
   * @param {Object} d 见 dom.js pageDiagnostics 返回结构
   */
  function buildDiagnosticsText(d) {
    d = d || {};
    var L = [];
    L.push('=== 千川追投批量助手 · 页面诊断（已脱敏） ===');
    L.push('生成时间：' + fmtTime(d.at) + '　扩展版本：' + (d.version || '未知'));
    L.push('页面路径：' + (d.path || '未知') + (d.title ? '　标题：' + maskSensitive(clip(d.title, 60)) : ''));
    var st = d.settings || {};
    L.push('当前设置：分组方式=' + (st.groupMode || 'auto') + '；表头补充关键词=' + JSON.stringify(st.headerOverrides || {}));
    if (d.account) {
      var ac = d.account;
      L.push('账户识别：' + (ac.name ? maskSensitive(clip(ac.name, 60)) : '未识别') +
        '（ID ' + (ac.id ? maskSensitive(String(ac.id)) : '无') + '）· 命中来源=' + (ac.source || 'none'));
      if (ac.diag) L.push('  识别过程：' + maskSensitive(clip(ac.diag, 500)));
      if (ac.anchorText) L.push('  店铺详情行文本（脱敏）：' + maskSensitive(clip(ac.anchorText, 360)));
    }
    if (d.lastScan) {
      var ls = d.lastScan;
      L.push('上次采集：' + (ls.error
        ? '未成功（' + maskSensitive(clip(ls.error, 220)) + '）'
        : '成功，解析 ' + (ls.parsed || 0) + ' 条，新增 ' + (ls.added || 0) + '，更新 ' + (ls.updated || 0)) +
        '；表头 ' + ((ls.headers || []).length) + ' 列，识别字段 ' + Object.keys(ls.headerMap || {}).length + ' 个' +
        (ls.skippedRows ? '，跳过行 ' + ls.skippedRows : ''));
      if (ls.materialRead) {
        var mr = ls.materialRead;
        L.push('素材浮层读取：尝试 ' + (mr.tried || 0) + ' 条，成功 ' + (mr.ok || 0) + ' 条，未读到 ' + (mr.failed || 0) + ' 条；合计 ' + (mr.ids || 0) + ' 个素材ID' +
          (mr.failedNames && mr.failedNames.length ? '；未读到：' + clip(maskSensitive(mr.failedNames.join('、')), 140) : ''));
      }
      if (ls.materialRead && ls.materialRead.probe) {
        var pb = ls.materialRead.probe;
        L.push('悬停探测：' + (pb.row ? '行 ' + clip(maskSensitive(pb.row), 36) + '；' : '') + '新增 DOM 节点 ' + (pb.newNodes || 0) + ' 个；出现浮层=' + (pb.sawOverlay ? '是' : '否') + (pb.text ? '；浮层文本（脱敏）：' + clip(maskSensitive(pb.text), 360) : ''));
      }
      if (ls.apiRead && (ls.apiRead.captured || ls.apiRead.hints || ls.apiRead.filled)) {
        var ar = ls.apiRead;
        L.push('接口旁路（只读）：旁听到 ' + (ar.captured || 0) + ' 个同源 JSON 响应，疑似列表任务 ' + (ar.hints || 0) + ' 条，匹配到页面记录 ' + (ar.matched || 0) + ' 条，补全素材ID ' + (ar.filled || 0) + ' 条记录' +
          ((ar.endpoints && ar.endpoints.length) ? '；接口路径：' + clip((ar.endpoints || []).slice(0, 5).join('、'), 220) : '') +
          ((ar.note) ? '；' + clip(ar.note, 120) : ''));
      }
    }
    L.push('');

    var tables = d.tables || [];
    if (!tables.length) L.push('【表格】当前页面没有找到可见的数据表格。');
    tables.slice(0, 3).forEach(function (t, ti) {
      L.push('【表格 ' + (ti + 1) + '/' + tables.length + '】可见正文行 ' + (t.rowCount || 0) + ' 行');
      (t.candidates || []).slice(0, 8).forEach(function (c) {
        var cells = (c.cells || []).map(function (x) { return clip(maskSensitive(x), 24) || '∅'; }).join(' | ');
        L.push('  表头候选 ' + c.where + '（' + c.cols + ' 格，得分 ' + c.score + '）' + (c.picked ? ' ✔选中' : '') + '：' + clip(cells, 420));
      });
      if (t.mapped && Object.keys(t.mapped).length) {
        L.push('  选中表头→字段：' + Object.keys(t.mapped).map(function (k) { return k + '=' + maskSensitive(t.mapped[k]); }).join('、'));
      }
      if (t.rowShapes) L.push('  正文行结构：' + t.rowShapes);
      (t.samples || []).forEach(function (r) {
        L.push('  行' + ((r.idx || 0) + 1) + '〔' + r.shape + (r.span ? '·含跨列' : '') + '·勾选' + (r.checked ? '有' : '无') + '〕：' +
          clip((r.texts || []).map(function (x) { return clip(maskSensitive(x), 48) || '∅'; }).join(' ｜ '), 720));
        if (r.matAttrs && r.matAttrs.length) L.push('      素材格属性：' + clip(r.matAttrs.map(maskSensitive).join('；'), 400));
        if (r.rowAttrIds != null) L.push('      整行属性识别到长数字：' + r.rowAttrIds + ' 个');
      });
      L.push('');
    });

    if (d.checkboxRows && d.checkboxRows.count) {
      var cr = d.checkboxRows;
      L.push('【复选框行（素材页/勾选行）】共 ' + cr.count + ' 行，显示前 ' + (cr.rows || []).length + ' 行');
      (cr.rows || []).forEach(function (r, i) {
        L.push('  行' + (i + 1) + '〔' + (r.checked ? '已勾选' : '未勾选') + '〕' + clip(maskSensitive(r.text), 80) +
          '｜识别ID ' + (r.ids || []).length + ' 个' + ((r.ids || []).length ? '：' + r.ids.map(maskSensitive).join('、') : ''));
        if (r.attrs && r.attrs.length) L.push('      属性：' + clip(r.attrs.map(maskSensitive).join('；'), 400));
      });
      L.push('');
    }

    L.push('（说明：≥10 位数字、≥24 位字母数字串、邮箱已打码；URL 只保留页面路径，不含参数。可直接整段贴回。）');
    var text = L.join('\n');
    var LIMIT = 18000;
    if (text.length > LIMIT) text = text.slice(0, LIMIT) + '\n…（内容过长已截断 ' + (text.length - LIMIT) + ' 字符）';
    return text;
  }

  /* ------------------------------------------------------------------ *
   * 日志导出
   * ------------------------------------------------------------------ */
  function csvCell(v) {
    var s = String(v == null ? '' : v);
    if (/[",\n\r]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  function logsToCSV(logs) {
    var header = ['时间', '级别', '动作', '对象', '结果', '详情'];
    var rows = [header];
    (logs || []).forEach(function (l) {
      rows.push([l.ts, l.level, l.action, l.target || '', l.result || '', l.detail || '']);
    });
    return '\ufeff' + rows.map(function (r) { return r.map(csvCell).join(','); }).join('\r\n');
  }

  /* ------------------------------------------------------------------ *
   * 主题色：一个主色派生整套强调色阶（浅色 / 深色各一套），小面板与工作台共用
   * ------------------------------------------------------------------ */
  var THEME_DEFAULT = '#2563eb';
  var THEME_PRESETS = [
    { key: 'indigo', name: '靛蓝', color: '#2563eb' },
    { key: 'teal', name: '青色', color: '#0d9488' },
    { key: 'emerald', name: '翡翠绿', color: '#10b981' },
    { key: 'violet', name: '紫罗兰', color: '#7c3aed' },
    { key: 'rose', name: '玫粉', color: '#db2777' },
    { key: 'amber', name: '琥珀', color: '#d97706' },
    { key: 'crimson', name: '绯红', color: '#dc2626' },
    { key: 'graphite', name: '石墨', color: '#475569' }
  ];

  function normHex(v) {
    var s = String(v == null ? '' : v).trim().replace(/^#/, '');
    if (/^[0-9a-fA-F]{3}$/.test(s)) s = s[0] + s[0] + s[1] + s[1] + s[2] + s[2];
    if (!/^[0-9a-fA-F]{6}$/.test(s)) return '';
    return '#' + s.toLowerCase();
  }

  function hexToHsl(hex) {
    var h = normHex(hex);
    if (!h) return null;
    var r = parseInt(h.slice(1, 3), 16) / 255, g = parseInt(h.slice(3, 5), 16) / 255, b = parseInt(h.slice(5, 7), 16) / 255;
    var max = Math.max(r, g, b), min = Math.min(r, g, b);
    var l = (max + min) / 2, s = 0, hh = 0;
    if (max !== min) {
      var d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      if (max === r) hh = (g - b) / d + (g < b ? 6 : 0);
      else if (max === g) hh = (b - r) / d + 2;
      else hh = (r - g) / d + 4;
      hh *= 60;
    }
    return { h: Math.round(hh), s: Math.round(s * 100), l: Math.round(l * 100) };
  }

  function hslToHex(h, s, l) {
    h = ((h % 360) + 360) % 360;
    s = Math.max(0, Math.min(100, s)) / 100;
    l = Math.max(0, Math.min(100, l)) / 100;
    var c = (1 - Math.abs(2 * l - 1)) * s;
    var x = c * (1 - Math.abs((h / 60) % 2 - 1));
    var m = l - c / 2;
    var r = 0, g = 0, b = 0;
    if (h < 60) { r = c; g = x; } else if (h < 120) { r = x; g = c; } else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; } else if (h < 300) { r = x; b = c; } else { r = c; b = x; }
    function to(v) { var n = Math.round((v + m) * 255); var t = n.toString(16); return t.length < 2 ? '0' + t : t; }
    return '#' + to(r) + to(g) + to(b);
  }

  function hexToRgba(hex, alpha) {
    var h = normHex(hex);
    if (!h) return 'rgba(37,99,235,' + alpha + ')';
    var r = parseInt(h.slice(1, 3), 16), g = parseInt(h.slice(3, 5), 16), b = parseInt(h.slice(5, 7), 16);
    return 'rgba(' + r + ',' + g + ',' + b + ',' + alpha + ')';
  }

  function clampNum(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  // WCAG 相对亮度：用来决定按钮上的文字用白还是用深色（对很亮 / 很暗的色值都稳）
  function luminance(hex) {
    var h = normHex(hex);
    if (!h) return 0;
    var r = parseInt(h.slice(1, 3), 16) / 255, g = parseInt(h.slice(3, 5), 16) / 255, b = parseInt(h.slice(5, 7), 16) / 255;
    function lin(v) { return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  }

  // 返回要写到根元素上的 CSS 变量（只含强调色阶，中性/语义色由样式表负责）
  function themeVars(accent, dark) {
    var hex = normHex(accent) || THEME_DEFAULT;
    var hsl = hexToHsl(hex) || { h: 221, s: 83, l: 53 };
    var h = hsl.h, s = hsl.s, l = hsl.l;
    if (dark) {
      var baseD = hslToHex(h, clampNum(s, 35, 96), clampNum(l + 12, 56, 66));
      return {
        '--accent': baseD,
        '--accent-strong': hslToHex(h, clampNum(s, 35, 96), clampNum(l + 18, 62, 74)),
        '--accent-soft': hslToHex(h, clampNum(s, 28, 52), 20),
        '--accent-line': hslToHex(h, clampNum(s, 30, 58), 34),
        '--accent-ink': hslToHex(h, clampNum(s + 6, 40, 96), 78),
        '--accent-contrast': luminance(baseD) > 0.22 ? '#0b1220' : '#ffffff',
        '--accent-ring': hexToRgba(baseD, .28)
      };
    }
    return {
      '--accent': hex,
      '--accent-strong': hslToHex(h, s, clampNum(l - 8, 0, 100)),
      '--accent-soft': hslToHex(h, clampNum(s - 22, 0, 90), 96),
      '--accent-line': hslToHex(h, clampNum(s - 30, 0, 80), 84),
      '--accent-ink': hslToHex(h, s, clampNum(l - 10, 0, 100)),
      '--accent-contrast': luminance(hex) > 0.22 ? '#1f2430' : '#ffffff',
      '--accent-ring': hexToRgba(hex, .16)
    };
  }

  function resolveThemeMode(mode, prefersDark) {
    if (mode === 'dark') return 'dark';
    if (mode === 'light') return 'light';
    return prefersDark ? 'dark' : 'light';
  }

  /* 记录采集时间（毫秒）；兼容字符串时间与缺失 */
  function recordTimeMs(r) {
    var v = r && (r.firstCapturedAt || r.capturedAt);
    if (typeof v === 'string') { var p = Date.parse(v); v = isNaN(p) ? 0 : p; }
    return +v || 0;
  }

  /*
   * 数据来源 / 记录选择器的排序（不改原数组，返回新数组）：
   *   mode = 'recent'（默认）：最近采集的排最前；时间相同按传入顺序靠后的在前（后加入的更新）
   *   mode = 'name'  ：按任务名称 A→Z（中文按拼音、数字按大小，如 2 在 10 前）；同名再按最近在前
   */
  function sortPickerRecords(list, mode) {
    var arr = (list || []).map(function (r, i) {
      return { r: r, i: i, t: recordTimeMs(r), n: String((r && r.name) || '') };
    });
    if (mode === 'name') {
      arr.sort(function (a, b) {
        return a.n.localeCompare(b.n, 'zh-Hans-CN', { numeric: true }) || (b.t - a.t) || (b.i - a.i);
      });
    } else {
      arr.sort(function (a, b) { return (b.t - a.t) || (b.i - a.i); });
    }
    return arr.map(function (x) { return x.r; });
  }

  /*
   * 记录保护：把一批记录分成“可清空（removable）”与“受保护保留（kept）”两组（不改原数组）。
   * 保护开启（r.protected === true）的记录不会被“清空账户 / 清空其他账户”批量删掉；
   * 手动分组里的记录默认开启保护（由界面在分组 / 旧数据迁移时补上 protected=true）。
   */
  function partitionProtected(list) {
    var removable = [], kept = [];
    (list || []).forEach(function (r) {
      if (!r) return;
      if (r.protected) kept.push(r); else removable.push(r);
    });
    return { removable: removable, kept: kept };
  }

  /* ------------------------------------------------------------------ *
   * 流速监控（v1.10.0）：纯计算，不碰 DOM、不发请求。
   * 思路：列表页的「消耗」是累计值，隔一段时间读一次，用两次的差值 ÷ 时间 = 消耗流速（元/小时）；
   * 采样点 pts 格式：[时间戳ms, 累计消耗, 展示次数(-1=没读到), 点击次数(-1=没读到)]，按时间升序。
   * 判定：待启动(宽限) / 正常 / 变慢 / 停流 / 预算跑完 / 暂停 / 审核中 / 已结束。
   * ------------------------------------------------------------------ */
  var MONITOR_DEFAULT = {
    enabled: true, intervalSec: 300, windowMin: 5, slowRatio: 0.3, deadMin: 10, graceMin: 20, keepMin: 180,
    cooldownMin: 30, recoverRatio: 0.45, minPeak: 20
  };
  var MONITOR_MAX_POINTS = 240;
  var MONITOR_LABELS = { dead: '停流', slow: '变慢', normal: '正常', pending: '观察中', budget: '预算跑完', paused: '已暂停', review: '审核中', ended: '已结束' };

  function monitorConfig(raw) {
    raw = raw || {};
    function clampNum(v, def, lo, hi) {
      var n = parseFloat(v);
      if (!isFinite(n)) n = def;
      return Math.min(hi, Math.max(lo, n));
    }
    return {
      enabled: raw.enabled !== false,
      intervalSec: Math.round(clampNum(raw.intervalSec, 300, 20, 600)),
      windowMin: Math.round(clampNum(raw.windowMin, 5, 2, 30)),
      slowRatio: Math.round(clampNum(raw.slowRatio, 0.3, 0.05, 0.95) * 100) / 100,
      deadMin: Math.round(clampNum(raw.deadMin, 10, 3, 60)),
      graceMin: Math.round(clampNum(raw.graceMin, 20, 0, 180)),
      keepMin: Math.round(clampNum(raw.keepMin, 180, 30, 720)),
      cooldownMin: Math.round(clampNum(raw.cooldownMin, 30, 0, 720)),
      recoverRatio: Math.round(clampNum(raw.recoverRatio, 0.45, 0.1, 1) * 100) / 100,
      minPeak: Math.round(clampNum(raw.minPeak, 20, 0, 500) * 10) / 10
    };
  }

  // 列表单元格里的数字：'4,481.01' → 4481.01；'¥12' → 12；'1.2万' → 12000；'-' / '' / '--' → null
  function monitorNum(s) {
    var t = norm(s).replace(/[,，¥￥元\s]/g, '');
    if (!t || t === '-' || t === '--' || t === '/' || t === '—') return null;
    var mul = 1;
    if (/万$/.test(t)) { mul = 10000; t = t.slice(0, -1); }
    else if (/w$/i.test(t)) { mul = 10000; t = t.slice(0, -1); }
    var n = Number(t);
    return isFinite(n) ? n * mul : null;
  }

  // 计划状态文字归类：active 在跑 / paused 暂停 / ended 结束 / review 审核中 / other 认不出
  function monitorStatusKind(text) {
    var s = String(text == null ? '' : text);
    if (!s.trim()) return '';
    if (/(已结束|已完成|已删除|已下线|已关闭|已终止)/.test(s)) return 'ended';
    if (/(暂停|已停止|调控停止|已停投)/.test(s)) return 'paused';
    if (/(审核|待审|未通过|驳回)/.test(s)) return 'review';
    if (/(调控中|投放中|推广中|运行中|进行中|生效中|已生效|正常投放)/.test(s)) return 'active';
    return 'other';
  }

  // 从表头里认出监控要用的几列（不改表头映射，只按列名找 key）
  function monitorColumns(headers) {
    var hs = Array.isArray(headers) ? headers : [];
    function pickExact(names, res, notRe) {
      var n, i;
      for (n = 0; n < names.length; n++) {
        for (i = 0; i < hs.length; i++) if (hs[i] === names[n]) return hs[i];
      }
      if (res) {
        for (i = 0; i < hs.length; i++) {
          if (res.test(hs[i]) && !(notRe && notRe.test(hs[i]))) return hs[i];
        }
      }
      return '';
    }
    return {
      cost: pickExact(['调控消耗', '整体消耗', '消耗', '总消耗', '今日消耗'], /消耗/, /成本|roi|ROI|率|比|占比|订单/),
      show: pickExact(['调控展示次数', '展示次数', '展示'], /展示/, /成本|roi|ROI|率|比/),
      click: pickExact(['调控点击次数', '点击次数', '点击'], /点击次数/, /率|成本|比/),
      status: pickExact(['调控状态', '投放状态', '计划状态', '任务状态', '状态'], /状态/, /审核|理由|原因/),
      created: pickExact(['创建时间'], /创建时间/, null),
      // v1.15.0：计划原本的投放类型（放量 / 控成本追投）、优化目标（ROI / 出价）、追投时长，供右键「按原类型同名重建」使用
      mode: pickExact(['追投方式', '追投类型', '投放方式', '投放类型'], /追投方式|追投类型|投放方式|投放类型/, /状态|时间|预算|设置/),
      goal: pickExact(['优化目标', '转化目标'], /优化目标|转化目标/, /成本|ROI|率|状态|时间/),
      duration: pickExact(['追投时长', '调控时长', '投放时长'], /追投时长|调控时长/, /时间|结束/),
      budget: pickExact(['调控预算(元)', '调控预算', '日预算', '预算'], /预算/, /占比/),
      bid: pickExact(['出价', '我的出价', '调控出价'], /出价/, /成本|目标|方式|类型|ROI|成交|订单|状态/),
      roi1h: pickExact(['1小时净成交ROI目标', '1小时ROI目标'], /1小时.*ROI|ROI.*1小时/, /成本|订单|实际|率/),
      roi: pickExact(['支付ROI目标', 'ROI目标', '调控支付ROI目标'], /ROI目标/, /1小时|小时|成本|成交|订单|实际/),
      // 实际 ROI（页面指标列，不是“目标”）：v1.12 起监控页在消耗旁显示实际支付ROI / 实际1小时ROI
      actRoi: pickExact(['调控支付ROI', '整体支付ROI', '支付ROI', '实际支付ROI'], /支付ROI/, /目标|成本|订单|1小时|小时|成交|金额|率/),
      actRoi1h: pickExact(['调控1小时净成交ROI', '1小时净成交ROI', '调控1小时ROI', '1小时ROI'], /1小时.*ROI|ROI.*1小时/, /目标|成本|订单|实际|金额|率/)
    };
  }

  // 把列表采集结果（records 里的 raw 整行文本 + fields）转成监控读数；没有消耗列 / 没有消耗数字的行跳过
  function monitorReadings(records, headers) {
    var col = monitorColumns(headers);
    var rows = [];
    (records || []).forEach(function (r) {
      if (!r) return;
      var raw = r.raw || {};
      var fields = r.fields || {};
      var cost = monitorNum(col.cost ? raw[col.cost] : '');
      var name = r.name || fields.planName || '';
      var planId = r.planId || fields.planId || '';
      if (!name && !planId) return;
      if (cost == null) return;
      rows.push({
        planId: planId, name: name, cost: cost,
        show: monitorNum(col.show ? raw[col.show] : ''),
        clicks: monitorNum(col.click ? raw[col.click] : ''),
        budget: monitorNum(col.budget ? raw[col.budget] : (fields.budget || '')),
        bid: monitorNum(col.bid ? raw[col.bid] : ''),
        roi: monitorNum(col.roi ? raw[col.roi] : ''),
        roi1h: monitorNum(col.roi1h ? raw[col.roi1h] : ''),
        actRoi: monitorNum(col.actRoi ? raw[col.actRoi] : ''),
        actRoi1h: monitorNum(col.actRoi1h ? raw[col.actRoi1h] : ''),
        statusText: col.status ? norm(raw[col.status]) : norm(fields.status || ''),
        createdText: col.created ? norm(raw[col.created]) : '',
        modeText: col.mode ? norm(raw[col.mode]) : norm(fields.chaseMode || fields.deliveryMode || ''),
        goalText: col.goal ? norm(raw[col.goal]) : '',
        durationText: col.duration ? norm(raw[col.duration]) : norm(fields.duration || '')
      });
    });
    return { col: col, rows: rows };
  }

  // 创建时间文字 → 毫秒时间戳（认不出返回 null）：'2026-12-20 09:25:20' / '2026/12/20 09:25' / '12-20 09:25'
  function monitorBornMs(text, now) {
    var s = String(text == null ? '' : text).trim();
    if (!s) return null;
    var m = s.match(/(\d{4})[-\/.](\d{1,2})[-\/.](\d{1,2})(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?/);
    var y, mo, d, hh = 0, mi = 0, ss = 0;
    if (m) {
      y = +m[1]; mo = +m[2]; d = +m[3]; hh = +(m[4] || 0); mi = +(m[5] || 0); ss = +(m[6] || 0);
    } else {
      var m2 = s.match(/(\d{1,2})[-\/.](\d{1,2})[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?/);
      if (!m2) return null;
      y = new Date(now || Date.now()).getFullYear(); mo = +m2[1]; d = +m2[2]; hh = +m2[3]; mi = +m2[4]; ss = +(m2[5] || 0);
    }
    if (mo < 1 || mo > 12 || d < 1 || d > 31 || hh > 23 || mi > 59) return null;
    var t = new Date(y, mo - 1, d, hh, mi, ss).getTime();
    return isFinite(t) ? t : null;
  }

  // 截至 now（默认最后一个采样点）往前 windowMin 分钟的消耗流速（元/小时）。数据不够返回 null。
  function monitorFlow(pts, now, windowMin) {
    if (!Array.isArray(pts) || pts.length < 2) return null;
    var w = (windowMin > 0 ? windowMin : 5) * 60000;
    var i1 = -1, i;
    if (now == null) i1 = pts.length - 1;
    else for (i = pts.length - 1; i >= 0; i--) { if (pts[i][0] <= now) { i1 = i; break; } }
    if (i1 < 1) return null;
    var p1 = pts[i1], target = p1[0] - w, p0 = null;
    for (i = i1 - 1; i >= 0; i--) { if (pts[i][0] <= target) { p0 = pts[i]; break; } }
    if (!p0) {
      if (pts[0][0] <= p1[0] - w * 0.6) p0 = pts[0];
      else return null;
    }
    var dt = p1[0] - p0[0];
    if (dt < 30000) return null;
    var dCost = p1[1] - p0[1];
    var dShow = (p1[2] >= 0 && p0[2] >= 0) ? (p1[2] - p0[2]) : null;
    return { speed: dCost / dt * 3600000, delta: dCost, spanMin: dt / 60000, fromCost: p0[1], toCost: p1[1], showDelta: dShow };
  }

  // 历史峰速：整段采样里任意一个 windowMin 窗口的最高流速（元/小时）
  function monitorPeak(pts, windowMin) {
    if (!Array.isArray(pts) || pts.length < 2) return 0;
    var w = (windowMin > 0 ? windowMin : 5) * 60000, peak = 0, j = 0, i;
    for (i = 1; i < pts.length; i++) {
      while (j + 1 < i && pts[j + 1][0] <= pts[i][0] - w) j++;
      var p0 = pts[j];
      if (pts[i][0] - p0[0] < w) {
        if (j === 0 && pts[i][0] - pts[0][0] >= w * 0.6) p0 = pts[0];
        else continue;
      }
      var dt = pts[i][0] - p0[0];
      if (dt < 30000) continue;
      var v = (pts[i][1] - p0[1]) / dt * 3600000;
      if (v > peak) peak = v;
    }
    return peak;
  }

  /*
   * 判定一个计划当前状态。
   * snap: { pts, bornAt(创建时间ms，0/空=不知道→不做新计划宽限), budget(数字，0/空=不知道), statusText }
   * 返回：{ st, speed(元/时), peak(元/时), delta(近 windowMin 增量), deltaDead(近 deadMin 增量), cost, showSpeed, note }
   */
  function monitorJudge(snap, cfgRaw, now) {
    var cfg = monitorConfig(cfgRaw);
    snap = snap || {};
    var pts = Array.isArray(snap.pts) ? snap.pts : [];
    now = (now == null) ? Date.now() : now;
    var cost = pts.length ? pts[pts.length - 1][1] : 0;
    var lastT = pts.length ? pts[pts.length - 1][0] : now;
    var born = +snap.bornAt || 0;
    var prevSt = snap.prevSt || '';
    var budget = +snap.budget || 0;
    var peak = monitorPeak(pts, cfg.windowMin);
    var fNow = monitorFlow(pts, lastT, cfg.windowMin);
    var fDead = monitorFlow(pts, lastT, cfg.deadMin);
    var fPrev = monitorFlow(pts, lastT - cfg.windowMin * 60000, cfg.windowMin);
    var speed = fNow ? Math.max(0, fNow.speed) : 0;
    var res = {
      st: 'pending', kind: '', speed: speed, peak: peak,
      delta: fNow ? fNow.delta : 0, deltaDead: fDead ? fDead.delta : 0, cost: cost,
      showSpeed: (fNow && fNow.showDelta != null && fNow.spanMin > 0) ? (fNow.showDelta / fNow.spanMin * 60) : null,
      note: ''
    };
    function fmtMoney(v) {
      v = Number(v) || 0;
      if (Math.abs(v) >= 100) return String(Math.round(v));
      return String(Math.round(v * 100) / 100);
    }
    var kind = monitorStatusKind(snap.statusText);
    res.kind = kind;
    if (kind === 'ended') { res.st = 'ended'; res.note = '计划状态：' + (snap.statusText || '已结束'); return res; }
    if (kind === 'paused') { res.st = 'paused'; res.note = '计划状态：' + snap.statusText + '（没有在跑，不算掉流速）'; return res; }
    if (kind === 'review') { res.st = 'review'; res.note = '计划状态：' + snap.statusText + '（还没开始跑）'; return res; }
    var ageMin = born > 0 ? (now - born) / 60000 : -1;
    if (ageMin >= 0 && cfg.graceMin > 0 && ageMin < cfg.graceMin) {
      res.st = 'pending';
      res.note = '刚创建 ' + Math.max(0, Math.round(ageMin)) + ' 分钟，观察中（' + cfg.graceMin + ' 分钟内不判异常）';
      return res;
    }
    if (budget > 0 && cost >= budget * 0.98) {
      res.st = 'budget';
      res.note = '调控预算已跑完（消耗 ' + fmtMoney(cost) + ' / 预算 ' + fmtMoney(budget) + '），归零属正常';
      return res;
    }
    if (!fNow || !fDead) {
      var haveMin = pts.length ? Math.max(0, (lastT - pts[0][0]) / 60000) : 0;
      res.st = 'pending';
      res.note = '采样还不够：已有 ' + Math.floor(haveMin) + ' 分钟数据，需至少 ' + cfg.deadMin + ' 分钟才能判停流';
      return res;
    }
    if (cost > 0 && fDead.delta <= 0.005) {
      res.st = 'dead';
      res.note = '近 ' + Math.round(fDead.spanMin) + ' 分钟消耗没涨（停在 ' + fmtMoney(cost) + ' 元）';
      return res;
    }
    if (cost <= 0) {
      res.st = 'dead';
      res.note = '有消耗列但累计消耗还是 0（已观察 ' + Math.floor((lastT - pts[0][0]) / 60000) + ' 分钟' + (ageMin >= 0 ? '，创建 ' + Math.round(ageMin) + ' 分钟' : '') + '）';
      return res;
    }
    if (peak >= cfg.minPeak && peak > 0.01) {
      var line = peak * cfg.slowRatio;
      var prevSpeed = fPrev ? Math.max(0, fPrev.speed) : null;
      var slowNow = fNow.speed < line;
      var slowPrev = (prevSpeed != null) ? (prevSpeed < line) : true;
      if (slowNow && slowPrev) {
        res.st = 'slow';
        res.note = '近 ' + cfg.windowMin + ' 分钟流速 ' + monitorSpeedText(speed) + ' 元/时，低于自身峰速 ' + monitorSpeedText(peak) + ' 的 ' + Math.round(cfg.slowRatio * 100) + '%';
        return res;
      }
    }
    // 迟滞：之前是异常（停流/变慢），要回到峰速的 recoverRatio（默认 45%）才算恢复正常，避免在 30% 阈值附近来回告警
    if ((prevSt === 'slow' || prevSt === 'dead') && peak > 0.01) {
      var recLine = peak * cfg.recoverRatio;
      if (speed < recLine) {
        res.st = 'slow';
        res.note = '流速 ' + monitorSpeedText(speed) + ' 元/时，还没回到自身峰速 ' + monitorSpeedText(peak) + ' 的 ' + Math.round(cfg.recoverRatio * 100) + '%（继续观察，避免来回告警）';
        return res;
      }
    }
    res.st = 'normal';
    res.note = (peak > 0 && peak < cfg.minPeak) ? ('低量计划（峰速 ' + monitorSpeedText(peak) + ' 元/时 低于门槛 ' + cfg.minPeak + '），只判停流不判变慢') : '';
    return res;
  }

  // 流速显示：>=100 取整，>=10 一位小数，其余两位小数
  function monitorSpeedText(v) {
    v = Number(v) || 0;
    if (v < 0) v = 0;
    if (v >= 100) return String(Math.round(v));
    if (v >= 10) return v.toFixed(1);
    return v.toFixed(2);
  }
  // ROI 显示：两位小数，空值显示 '-'
  function monitorRoiText(v) {
    if (v == null || v === '' || !isFinite(Number(v))) return '-';
    return (Math.round(Number(v) * 100) / 100).toFixed(2);
  }
  // 按剩余预算和当前流速估算还能跑多久（分钟）；算不出返回 null
  function monitorRemainMin(budget, cost, speed) {
    if (!(budget > 0) || !(speed > 0.01)) return null;
    var left = budget - cost;
    if (left <= 0) return 0;
    return left / speed * 60;
  }
  function monitorDurationText(min) {
    if (min == null) return '';
    if (min <= 0) return '预算已跑完';
    if (min < 1) return '不到 1 分钟';
    if (min < 60) return '约 ' + Math.round(min) + ' 分钟';
    var h = Math.floor(min / 60), m = Math.round(min % 60);
    return '约 ' + h + ' 小时' + (m ? ' ' + m + ' 分钟' : '');
  }
  function monitorStatusLabel(st) { return MONITOR_LABELS[st] || st || '观察中'; }
  function monitorStatusClass(st) {
    return st === 'dead' ? 'red' : (st === 'slow' ? 'amber' : (st === 'normal' ? 'green' : (st === 'pending' ? 'blue' : 'gray')));
  }
  // 列表排序用：停流最前，其次变慢、观察中、预算跑完 / 暂停 / 结束，正常最后
  function monitorRank(st) {
    var m = { dead: 0, slow: 1, pending: 2, budget: 3, review: 4, paused: 4, ended: 5, normal: 6 };
    return m[st] == null ? 7 : m[st];
  }
  // 是否属于“需要重建”的异常（停流 / 变慢）
  function monitorIsBad(st) { return st === 'dead' || st === 'slow'; }

  function monitorMarkNum(v) {
    v = Number(v);
    if (!isFinite(v)) return '';
    return String(Math.round(v * 1000) / 1000);
  }

  // 采样时顺带读到的页面参数（出价 / ROI 目标 / 预算）发生变化 → 自动生成动作标注；第一次读到只当基线
  function monitorAutoMarks(prev, next, now) {
    var out = [];
    if (!prev || !next) return out;
    var t = (now == null) ? Date.now() : now;
    var defs = [
      { key: 'bid', label: '出价', up: '加出价', down: '降出价', unit: ' 元' },
      { key: 'roi1h', label: '1小时ROI', up: '提ROI', down: '降ROI', unit: '' },
      { key: 'roi', label: '支付ROI', up: '提ROI', down: '降ROI', unit: '' },
      { key: 'budget', label: '预算', up: '加预算', down: '降预算', unit: ' 元' }
    ];
    defs.forEach(function (d) {
      var a = prev[d.key], b = next[d.key];
      if (a == null || b == null || !isFinite(a) || !isFinite(b)) return;
      if (Math.abs(a - b) < 0.0001) return;
      var up = b > a;
      out.push({
        t: t, auto: true, field: d.key, type: d.key + (up ? '_up' : '_down'),
        label: up ? d.up : d.down, from: a, to: b,
        text: d.label + ' ' + monitorMarkNum(a) + ' → ' + monitorMarkNum(b) + d.unit
      });
    });
    return out;
  }

  // 手动标注动作的预设类型
  var MONITOR_MARK_LABELS = {
    bid_up: '加出价', bid_down: '降出价', roi_down: '降ROI', roi_up: '提ROI',
    budget_up: '加预算', budget_down: '降预算', mat_change: '换素材', rebuild: '重建计划', other: '其他动作'
  };

  // 标注动作之后有没有重新开始消耗：phase = waiting（还在观察）/ resumed（已重新消耗）/ failed（过了停流判定分钟数还没涨）
  function monitorMarkOutcome(pts, mark, cfgRaw, now) {
    var cfg = monitorConfig(cfgRaw);
    now = (now == null) ? Date.now() : now;
    var t = (mark && +mark.t) || 0;
    var out = { phase: 'waiting', mins: 0, delta: 0, speed: 0, text: '' };
    if (!t || !Array.isArray(pts) || !pts.length) { out.text = '还没有采样数据'; return out; }
    var lastT = pts[pts.length - 1][0];
    var elapsed = Math.max(0, now - t) / 60000;
    out.mins = Math.round(elapsed * 10) / 10;
    if (lastT < t + 30000) {
      out.phase = 'waiting';
      out.text = '等动作后的采样（动作后已过 ' + Math.round(elapsed) + ' 分钟）';
      return out;
    }
    var ref = null, i;
    for (i = pts.length - 1; i >= 0; i--) { if (pts[i][0] <= t) { ref = pts[i]; break; } }
    if (!ref) ref = pts[0]; // 动作前还没采过样：用动作后的第一个点当基线
    var last = pts[pts.length - 1];
    var dataMin = Math.max(0, (lastT - Math.max(t, ref[0])) / 60000);
    var delta = Math.round((last[1] - ref[1]) * 100) / 100;
    var f = monitorFlow(pts, lastT, cfg.windowMin);
    var speed = f ? Math.max(0, f.speed) : 0;
    out.mins = Math.round(dataMin * 10) / 10;
    out.delta = delta;
    out.speed = speed;
    if (delta > 0.05) {
      out.phase = 'resumed';
      out.text = '已重新消耗：动作后 ' + monitorMarkNum(dataMin) + ' 分钟涨了 ' + monitorMarkNum(delta) + ' 元，当前流速 ' + monitorSpeedText(speed) + ' 元/时';
      return out;
    }
    if (dataMin >= cfg.deadMin) {
      out.phase = 'failed';
      out.text = '动作后 ' + Math.round(dataMin) + ' 分钟消耗没涨（还没重新起量）';
      return out;
    }
    out.phase = 'waiting';
    out.text = '观察中：动作后 ' + monitorMarkNum(dataMin) + ' 分钟，消耗 +' + monitorMarkNum(delta) + ' 元（满 ' + cfg.deadMin + ' 分钟还没涨就提示没起量）';
    return out;
  }

  return {
    FIELDS: FIELDS,
    FIELD_BY_KEY: FIELD_BY_KEY,
    norm: norm,
    normHeader: normHeader,
    uniq: uniq,
    extractIds: extractIds,
    stripPrefix: stripPrefix,
    isMetricHeader: isMetricHeader,
    mapHeaders: mapHeaders,
    detectGroupHeader: detectGroupHeader,
    stripDateTime: stripDateTime,
    parseRow: parseRow,
    parseMaterialPopoverText: parseMaterialPopoverText,
    parseMaterialOverlayText: parseMaterialOverlayText,
    assignGroups: assignGroups,
    cleanNumber: cleanNumber,
    pickRoi: pickRoi,
    buildTaskName: buildTaskName,
    buildInvestPlan: buildInvestPlan,
    taskNameKey: taskNameKey,
    mergeCapturedRecords: mergeCapturedRecords,
    parseSearchIds: parseSearchIds,
    searchMaterialRecords: searchMaterialRecords,
    collectMaterials: collectMaterials,
    auditMaterials: auditMaterials,
    maskSensitive: maskSensitive,
    buildDiagnosticsText: buildDiagnosticsText,
    logsToCSV: logsToCSV,
    THEME_DEFAULT: THEME_DEFAULT,
    THEME_PRESETS: THEME_PRESETS,
    normHex: normHex,
    hexToHsl: hexToHsl,
    hslToHex: hslToHex,
    themeVars: themeVars,
    resolveThemeMode: resolveThemeMode,
    recordTimeMs: recordTimeMs,
    sortPickerRecords: sortPickerRecords,
    partitionProtected: partitionProtected,
    MONITOR_DEFAULT: MONITOR_DEFAULT,
    MONITOR_MAX_POINTS: MONITOR_MAX_POINTS,
    monitorConfig: monitorConfig,
    monitorNum: monitorNum,
    monitorStatusKind: monitorStatusKind,
    monitorColumns: monitorColumns,
    monitorReadings: monitorReadings,
    monitorBornMs: monitorBornMs,
    monitorFlow: monitorFlow,
    monitorPeak: monitorPeak,
    monitorJudge: monitorJudge,
    monitorSpeedText: monitorSpeedText,
    monitorRoiText: monitorRoiText,
    monitorRemainMin: monitorRemainMin,
    monitorDurationText: monitorDurationText,
    monitorStatusLabel: monitorStatusLabel,
    monitorStatusClass: monitorStatusClass,
    monitorRank: monitorRank,
    monitorIsBad: monitorIsBad,
    monitorAutoMarks: monitorAutoMarks,
    monitorMarkOutcome: monitorMarkOutcome,
    MONITOR_MARK_LABELS: MONITOR_MARK_LABELS
  };
});
