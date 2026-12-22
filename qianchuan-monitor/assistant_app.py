# -*- coding: utf-8 -*-
"""
追投助手中心 —— 把同事的「千川追投批量助手 v1.14.0」从浏览器扩展里搬进本软件：
  · 浏览器扩展只保留无界面的页面引擎（extension/assistant/core.js + dom.js + page-hook.js + bridge.js）；
  · 全部界面、状态、规则、监控系统都在本软件内（本文件）：计划监控（流速 / 停流 / 变慢 / 动作标注 / 待删 / 重建）、
    任务记录（采集 / 保护 / 素材ID）、素材搜索、追投队列（按素材ID勾选、追投并填数，绝不点提交）、运行日志、设置。
  · 所有数据保存在本软件的 last_state.json（store['assistant']）里，不再存在浏览器扩展的 storage 中。
纯逻辑部分（mon_* / build_invest / search_records 等）不依赖界面，可单元测试。
"""
import csv
import io
import json
import math
import os
import re
import time
import traceback
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

M = None   # 运行时由 open_center(app, monitor_module) 注入，指向 monitor 模块


# ─────────────────────────── 默认配置 / 状态 ───────────────────────────
DEFAULT_MONITOR = {
    'enabled': True, 'intervalSec': 300, 'windowMin': 5, 'slowRatio': 0.3, 'deadMin': 10, 'graceMin': 20,
    'keepMin': 180, 'cooldownMin': 30, 'recoverRatio': 0.45, 'minPeak': 20,
}
DEFAULT_SETTINGS = {
    'monitor': dict(DEFAULT_MONITOR),
    'autoReadMaterials': True, 'uncheckExtra': True,
    'taskNameTemplate': '{plan}', 'target_browser_id': '',
}
MONITOR_LABELS = {'dead': '停流', 'slow': '变慢', 'normal': '正常', 'pending': '观察中',
                  'budget': '预算跑完', 'paused': '已暂停', 'review': '审核中', 'ended': '已结束'}
MONITOR_MARK_LABELS = {
    'bid_up': '加出价', 'bid_down': '降出价', 'roi_down': '降ROI', 'roi_up': '提ROI',
    'budget_up': '加预算', 'budget_down': '降预算', 'mat_change': '换素材', 'rebuild': '重建计划', 'other': '其他动作',
}
MAX_POINTS = 240


def _now_ms():
    return int(time.time() * 1000)


def default_state():
    return {
        'settings': json.loads(json.dumps(DEFAULT_SETTINGS)),
        'records': {}, 'order': [],
        'monitor': {'plans': {}, 'byAcc': {}},
        'queue': [], 'logs': [],
        'lastScan': None, 'lastSampleAt': 0, 'lastSampleErr': '', 'lastSampleErrAt': 0,
        'lastCycleAt': 0, 'lastRefreshAt': 0, 'cyclePending': False, 'cyclePendingAt': 0,
        'sampleTab': {},
        'seq': 0,
    }


def number_float(v, d=0.0):
    return _numf(v, d)


def _numf(v, d=0.0):
    try:
        if v is None or isinstance(v, bool):
            return d
        f = float(v)
        return f if math.isfinite(f) else d
    except (TypeError, ValueError):
        return d


def _clamp_num(v, d, lo, hi):
    try:
        f = float(v)
        if not math.isfinite(f):
            f = float(d)
    except (TypeError, ValueError):
        f = float(d)
    return min(hi, max(lo, f))


def _js_round(x):
    """JS Math.round：.5 向上取整到 +∞（与 Python round 的银行家舍入不同）。"""
    try:
        return int(math.floor(float(x) + 0.5))
    except Exception:
        return 0


def numstr(v):
    """像 JS 的 String(number)：整数不带 .0，其它去掉多余尾零。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if not math.isfinite(f):
        return str(v)
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return ('%.6f' % f).rstrip('0').rstrip('.')


# ─────────────────────────── 监控纯逻辑（移植自同事 core.js，已对拍） ───────────────────────────
def norm(s):
    return re.sub(r'\s+', ' ', str('' if s is None else s).replace('\u00a0', ' ')).strip()


def clean_number(v):
    s = re.sub(r'[,，¥￥元\s]', '', norm(v))
    s = re.sub(r'／.*$', '', s)
    if not re.match(r'^-?\d+(\.\d+)?$', s or ''):
        return ''
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return s


def mon_config(raw):
    raw = raw if isinstance(raw, dict) else {}

    def c(v, d, lo, hi):
        return _clamp_num(v, d, lo, hi)

    return {
        'enabled': raw.get('enabled', True) is not False,
        'intervalSec': _js_round(_clamp_num(raw.get('intervalSec'), 300, 20, 600)),
        'windowMin': _js_round(_clamp_num(raw.get('windowMin'), 5, 2, 30)),
        'slowRatio': _js_round(_clamp_num(raw.get('slowRatio'), 0.3, 0.05, 0.95) * 100) / 100.0,
        'deadMin': _js_round(_clamp_num(raw.get('deadMin'), 10, 3, 60)),
        'graceMin': _js_round(_clamp_num(raw.get('graceMin'), 20, 0, 180)),
        'keepMin': _js_round(_clamp_num(raw.get('keepMin'), 180, 30, 720)),
        'cooldownMin': _js_round(_clamp_num(raw.get('cooldownMin'), 30, 0, 720)),
        'recoverRatio': _js_round(_clamp_num(raw.get('recoverRatio'), 0.45, 0.1, 1) * 100) / 100.0,
        'minPeak': _js_round(_clamp_num(raw.get('minPeak'), 20, 0, 500) * 10) / 10.0,
    }


def mon_num(s):
    t = re.sub(r'[,，¥￥元\s]', '', norm(s))
    if not t or t in ('-', '--', '/', '—'):
        return None
    mul = 1
    if re.search(r'万$', t):
        mul = 10000
        t = t[:-1]
    elif re.search(r'w$', t, re.I):
        mul = 10000
        t = t[:-1]
    try:
        n = float(t)
    except ValueError:
        return None
    return n * mul if math.isfinite(n) else None


def mon_status_kind(text):
    s = '' if text is None else str(text)
    if not s.strip():
        return ''
    if re.search(r'(已结束|已完成|已删除|已下线|已关闭|已终止)', s):
        return 'ended'
    if re.search(r'(暂停|已停止|调控停止|已停投)', s):
        return 'paused'
    if re.search(r'(审核|待审|未通过|驳回)', s):
        return 'review'
    if re.search(r'(调控中|投放中|推广中|运行中|进行中|生效中|已生效|正常投放)', s):
        return 'active'
    return 'other'


def monitorFlow(pts, now, windowMin):
    if not isinstance(pts, list) or len(pts) < 2:
        return None
    w = (windowMin if (windowMin or 0) > 0 else 5) * 60000.0
    i1 = -1
    if now is None:
        i1 = len(pts) - 1
    else:
        for i in range(len(pts) - 1, -1, -1):
            if pts[i][0] <= now:
                i1 = i
                break
    if i1 < 1:
        return None
    p1 = pts[i1]
    target = p1[0] - w
    p0 = None
    for i in range(i1 - 1, -1, -1):
        if pts[i][0] <= target:
            p0 = pts[i]
            break
    if p0 is None:
        if pts[0][0] <= p1[0] - w * 0.6:
            p0 = pts[0]
        else:
            return None
    dt = p1[0] - p0[0]
    if dt < 30000:
        return None
    d_cost = p1[1] - p0[1]
    d_show = (p1[2] - p0[2]) if (p1[2] >= 0 and p0[2] >= 0) else None
    return {'speed': d_cost / dt * 3600000.0, 'delta': d_cost, 'spanMin': dt / 60000.0,
            'fromCost': p0[1], 'toCost': p1[1], 'showDelta': d_show}


def monitorPeak(pts, windowMin):
    if not isinstance(pts, list) or len(pts) < 2:
        return 0.0
    w = (windowMin if (windowMin or 0) > 0 else 5) * 60000.0
    peak = 0.0
    j = 0
    for i in range(1, len(pts)):
        while j + 1 < i and pts[j + 1][0] <= pts[i][0] - w:
            j += 1
        p0 = pts[j]
        if pts[i][0] - p0[0] < w:
            if j == 0 and pts[i][0] - pts[0][0] >= w * 0.6:
                p0 = pts[0]
            else:
                continue
        dt = pts[i][0] - p0[0]
        if dt < 30000:
            continue
        v = (pts[i][1] - p0[1]) / dt * 3600000.0
        if v > peak:
            peak = v
    return peak


def mon_speed_text(v):
    v = max(0.0, _numf(v, 0.0))
    if v >= 100:
        return str(_js_round(v))
    if v >= 10:
        return '%.1f' % v
    return '%.2f' % v


def _fmt_money(v):
    v = _numf(v, 0.0)
    if abs(v) >= 100:
        return str(_js_round(v))
    return numstr(_js_round(v * 100) / 100.0)


def mon_born_ms(text, now=None):
    s = '' if text is None else str(text).strip()
    if not s:
        return None
    m = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?', s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0); mi = int(m.group(5) or 0); ss = int(m.group(6) or 0)
    else:
        m2 = re.search(r'(\d{1,2})[-/.](\d{1,2})[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?', s)
        if not m2:
            return None
        y = datetime.fromtimestamp(((now or _now_ms()) / 1000.0)).year
        mo, d = int(m2.group(1)), int(m2.group(2))
        hh, mi, ss = int(m2.group(3)), int(m2.group(4)), int(m2.group(5) or 0)
    if mo < 1 or mo > 12 or d < 1 or d > 31 or hh > 23 or mi > 59:
        return None
    try:
        t = datetime(y, mo, d, hh, mi, ss).timestamp() * 1000
        return int(t) if math.isfinite(t) else None
    except ValueError:
        return None


def mon_judge(snap, cfg_raw, now=None):
    cfg = mon_config(cfg_raw)
    snap = snap if isinstance(snap, dict) else {}
    pts = snap.get('pts') if isinstance(snap.get('pts'), list) else []
    now = _now_ms() if now is None else now
    cost = pts[-1][1] if pts else 0.0
    last_t = pts[-1][0] if pts else now
    born = _numf(snap.get('bornAt'), 0.0)
    prev_st = snap.get('prevSt') or ''
    budget = _numf(snap.get('budget'), 0.0)
    peak = monitorPeak(pts, cfg['windowMin'])
    f_now = monitorFlow(pts, last_t, cfg['windowMin'])
    f_dead = monitorFlow(pts, last_t, cfg['deadMin'])
    f_prev = monitorFlow(pts, last_t - cfg['windowMin'] * 60000, cfg['windowMin'])
    speed = max(0.0, f_now['speed']) if f_now else 0.0
    res = {'st': 'pending', 'kind': '', 'speed': speed, 'peak': peak,
           'delta': f_now['delta'] if f_now else 0.0,
           'deltaDead': f_dead['delta'] if f_dead else 0.0, 'cost': cost,
           'showSpeed': ((f_now['showDelta'] / f_now['spanMin'] * 60.0)
                         if (f_now and f_now.get('showDelta') is not None and f_now['spanMin'] > 0) else None),
           'note': ''}
    kind = mon_status_kind(snap.get('statusText'))
    res['kind'] = kind
    if kind == 'ended':
        res['st'] = 'ended'; res['note'] = '计划状态：' + (snap.get('statusText') or '已结束'); return res
    if kind == 'paused':
        res['st'] = 'paused'; res['note'] = '计划状态：' + (snap.get('statusText') or '') + '（没有在跑，不算掉流速）'; return res
    if kind == 'review':
        res['st'] = 'review'; res['note'] = '计划状态：' + (snap.get('statusText') or '') + '（还没开始跑）'; return res
    age_min = ((now - born) / 60000.0) if born > 0 else -1
    if age_min >= 0 and cfg['graceMin'] > 0 and age_min < cfg['graceMin']:
        res['st'] = 'pending'
        res['note'] = '刚创建 %d 分钟，观察中（%d 分钟内不判异常）' % (max(0, _js_round(age_min)), cfg['graceMin'])
        return res
    if budget > 0 and cost >= budget * 0.98:
        res['st'] = 'budget'
        res['note'] = '调控预算已跑完（消耗 %s / 预算 %s），归零属正常' % (_fmt_money(cost), _fmt_money(budget))
        return res
    if not f_now or not f_dead:
        have_min = max(0.0, (last_t - pts[0][0]) / 60000.0) if pts else 0.0
        res['st'] = 'pending'
        res['note'] = '采样还不够：已有 %d 分钟数据，需至少 %d 分钟才能判停流' % (math.floor(have_min), cfg['deadMin'])
        return res
    if cost > 0 and f_dead['delta'] <= 0.005:
        res['st'] = 'dead'
        res['note'] = '近 %d 分钟消耗没涨（停在 %s 元）' % (_js_round(f_dead['spanMin']), _fmt_money(cost))
        return res
    if cost <= 0:
        res['st'] = 'dead'
        res['note'] = '有消耗列但累计消耗还是 0（已观察 %d 分钟%s）' % (
            math.floor((last_t - pts[0][0]) / 60000.0),
            ('，创建 %d 分钟' % _js_round(age_min)) if age_min >= 0 else '')
        return res
    if peak >= cfg['minPeak'] and peak > 0.01:
        line = peak * cfg['slowRatio']
        prev_speed = max(0.0, f_prev['speed']) if f_prev else None
        slow_now = f_now['speed'] < line
        slow_prev = (prev_speed < line) if prev_speed is not None else True
        if slow_now and slow_prev:
            res['st'] = 'slow'
            res['note'] = '近 %d 分钟流速 %s 元/时，低于自身峰速 %s 的 %d%%' % (
                cfg['windowMin'], mon_speed_text(speed), mon_speed_text(peak), _js_round(cfg['slowRatio'] * 100))
            return res
    if prev_st in ('slow', 'dead') and peak > 0.01:
        rec_line = peak * cfg['recoverRatio']
        if speed < rec_line:
            res['st'] = 'slow'
            res['note'] = '流速 %s 元/时，还没回到自身峰速 %s 的 %d%%（继续观察，避免来回告警）' % (
                mon_speed_text(speed), mon_speed_text(peak), _js_round(cfg['recoverRatio'] * 100))
            return res
    res['st'] = 'normal'
    res['note'] = (('低量计划（峰速 %s 元/时 低于门槛 %s），只判停流不判变慢' % (mon_speed_text(peak), numstr(cfg['minPeak'])))
                   if (0 < peak < cfg['minPeak']) else '')
    return res


def monitorRemainMin(budget, cost, speed):
    if not (budget > 0) or not (speed > 0.01):
        return None
    left = budget - cost
    if left <= 0:
        return 0.0
    return left / speed * 60.0


def monitorDurationText(minutes):
    if minutes is None:
        return ''
    if minutes <= 0:
        return '预算已跑完'
    if minutes < 1:
        return '不到 1 分钟'
    if minutes < 60:
        return '约 %d 分钟' % _js_round(minutes)
    h = int(minutes // 60)
    m = _js_round(minutes % 60)
    return '约 %d 小时%s' % (h, (' %d 分钟' % m) if m else '')


def mon_status_label(st):
    return MONITOR_LABELS.get(st, st or '观察中')


def mon_rank(st):
    return {'dead': 0, 'slow': 1, 'pending': 2, 'budget': 3, 'review': 4, 'paused': 4, 'ended': 5, 'normal': 6}.get(st, 7)


def mon_is_bad(st):
    return st in ('dead', 'slow')


def mon_mark_num(v):
    try:
        v = float(v)
        if not math.isfinite(v):
            return ''
    except (TypeError, ValueError):
        return ''
    return numstr(_js_round(v * 1000) / 1000.0)


def mon_auto_marks(prev, nxt, now):
    out = []
    if not prev or not nxt:
        return out
    defs = [
        ('bid', '出价', '加出价', '降出价', ' 元'),
        ('roi1h', '1小时ROI', '提ROI', '降ROI', ''),
        ('roi', '支付ROI', '提ROI', '降ROI', ''),
        ('budget', '预算', '加预算', '降预算', ' 元'),
    ]
    for key, label, up_l, down_l, unit in defs:
        a = prev.get(key); b = nxt.get(key)
        if a is None or b is None:
            continue
        if abs(a - b) < 0.0001:
            continue
        up = b > a
        out.append({'t': now, 'auto': True, 'field': key, 'type': key + ('_up' if up else '_down'),
                    'label': up_l if up else down_l, 'from': a, 'to': b,
                    'text': '%s %s → %s%s' % (label, mon_mark_num(a), mon_mark_num(b), unit)})
    return out


def mon_mark_outcome(pts, mark, cfg_raw, now=None):
    cfg = mon_config(cfg_raw)
    now = _now_ms() if now is None else now
    t = _numf((mark or {}).get('t'), 0.0)
    out = {'phase': 'waiting', 'mins': 0.0, 'delta': 0.0, 'speed': 0.0, 'text': ''}
    if not t or not isinstance(pts, list) or not pts:
        out['text'] = '还没有采样数据'
        return out
    last_t = pts[-1][0]
    elapsed = max(0.0, now - t) / 60000.0
    out['mins'] = _js_round(elapsed * 10) / 10.0
    if last_t < t + 30000:
        out['phase'] = 'waiting'
        out['text'] = '等动作后的采样（动作后已过 %d 分钟）' % _js_round(elapsed)
        return out
    ref = None
    for i in range(len(pts) - 1, -1, -1):
        if pts[i][0] <= t:
            ref = pts[i]
            break
    if ref is None:
        ref = pts[0]
    last = pts[-1]
    data_min = max(0.0, (last_t - max(t, ref[0])) / 60000.0)
    delta = _js_round((last[1] - ref[1]) * 100) / 100.0
    f = monitorFlow(pts, last_t, cfg['windowMin'])
    speed = max(0.0, f['speed']) if f else 0.0
    out['mins'] = _js_round(data_min * 10) / 10.0
    out['delta'] = delta
    out['speed'] = speed
    if delta > 0.05:
        out['phase'] = 'resumed'
        out['text'] = '已重新消耗：动作后 %s 分钟涨了 %s 元，当前流速 %s 元/时' % (
            mon_mark_num(data_min), mon_mark_num(delta), mon_speed_text(speed))
        return out
    if data_min >= cfg['deadMin']:
        out['phase'] = 'failed'
        out['text'] = '动作后 %d 分钟消耗没涨（还没重新起量）' % _js_round(data_min)
        return out
    out['phase'] = 'waiting'
    out['text'] = '观察中：动作后 %s 分钟，消耗 +%s 元（满 %d 分钟还没涨就提示没起量）' % (
        mon_mark_num(data_min), mon_mark_num(delta), cfg['deadMin'])
    return out



# ─────────────────────────── 状态规范化 / 导出 ───────────────────────────
def _norm_marks(raw):
    seen = {}
    out = []
    for i, m in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(m, dict):
            continue
        t = _numf(m.get('t'), 0.0)
        if t <= 0:
            continue
        mid = str(m.get('id') or ('m%d_%d' % (int(t), i)))
        if mid in seen:
            continue
        seen[mid] = 1
        out.append({'id': mid, 't': int(t), 'auto': bool(m.get('auto')), 'field': str(m.get('field') or ''),
                    'type': str(m.get('type') or 'other'), 'label': str(m.get('label') or '动作')[:16],
                    'text': str(m.get('text') or m.get('label') or '')[:160], 'note': str(m.get('note') or '')[:120],
                    'from': m.get('from') if isinstance(m.get('from'), (int, float)) else None,
                    'to': m.get('to') if isinstance(m.get('to'), (int, float)) else None})
    out.sort(key=lambda x: x['t'])
    return out[-40:]


def _normalize_plan(p):
    p = p if isinstance(p, dict) else {}
    pts = []
    for pt in (p.get('pts') if isinstance(p.get('pts'), list) else []):
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            t = _numf(pt[0], None); c = _numf(pt[1], None)
            if t is None or c is None:
                continue
            pts.append([int(t), c, _numf(pt[2], -1) if len(pt) > 2 else -1, _numf(pt[3], -1) if len(pt) > 3 else -1])
    pts.sort(key=lambda x: x[0])
    pts = pts[-MAX_POINTS:]

    def nulln(v):
        return None if v is None or not isinstance(v, (int, float)) else float(v)
    return {
        'k': str(p.get('k') or ''), 'id': str(p.get('id') or ''), 'name': str(p.get('name') or ''),
        'accountKey': str(p.get('accountKey') or 'unknown'), 'accountName': str(p.get('accountName') or '未识别账户'),
        'browserId': str(p.get('browserId') or ''), 'recId': str(p.get('recId') or ''),
        'budget': _numf(p.get('budget'), 0.0), 'statusText': str(p.get('statusText') or ''),
        'firstAt': int(_numf(p.get('firstAt'), pts[0][0] if pts else 0)),
        'lastAt': int(_numf(p.get('lastAt'), pts[-1][0] if pts else 0)),
        'bornAt': int(_numf(p.get('bornAt'), 0)), 'pts': pts,
        'st': str(p.get('st') or 'pending'), 'stAt': int(_numf(p.get('stAt'), 0)), 'note': str(p.get('note') or ''),
        'speed': _numf(p.get('speed'), 0.0), 'peak': _numf(p.get('peak'), 0.0),
        'lastDelta': _numf(p.get('lastDelta'), 0.0),
        'showSpeed': None if p.get('showSpeed') is None else _numf(p.get('showSpeed'), 0.0),
        'muted': bool(p.get('muted')), 'alertAt': int(_numf(p.get('alertAt'), 0)),
        'rebuiltAt': int(_numf(p.get('rebuiltAt'), 0)), 'replacedBy': str(p.get('replacedBy') or ''),
        'lastCost': _numf(p.get('lastCost'), pts[-1][1] if pts else 0.0),
        'lastBid': nulln(p.get('lastBid')), 'lastRoi': nulln(p.get('lastRoi')), 'lastRoi1h': nulln(p.get('lastRoi1h')),
        'actRoi': nulln(p.get('actRoi')), 'actRoi1h': nulln(p.get('actRoi1h')),
        'gone': bool(p.get('gone')), 'goneAt': int(_numf(p.get('goneAt'), 0)),
        'delPlan': bool(p.get('delPlan')), 'marks': _norm_marks(p.get('marks')),
    }


def normalize_state(raw):
    st = default_state()
    if not isinstance(raw, dict):
        return st
    sraw = raw.get('settings') if isinstance(raw.get('settings'), dict) else {}
    st['settings']['monitor'] = mon_config(sraw.get('monitor'))
    st['settings']['autoReadMaterials'] = sraw.get('autoReadMaterials', True) is not False
    st['settings']['uncheckExtra'] = sraw.get('uncheckExtra', True) is not False
    st['settings']['taskNameTemplate'] = str(sraw.get('taskNameTemplate') or '{plan}')[:80]
    st['settings']['target_browser_id'] = str(sraw.get('target_browser_id') or '')
    recs = raw.get('records') if isinstance(raw.get('records'), dict) else {}
    clean = {}
    for rid, r in recs.items():
        if not isinstance(r, dict):
            continue
        r = dict(r)
        r['id'] = str(r.get('id') or rid)
        r['materialIds'] = [str(x) for x in (r.get('materialIds') or []) if str(x)][:300]
        clean[str(rid)] = r
    st['records'] = clean
    order = [str(x) for x in (raw.get('order') or []) if str(x) in clean]
    for rid in clean:
        if rid not in order:
            order.append(rid)
    st['order'] = order
    mraw = raw.get('monitor') if isinstance(raw.get('monitor'), dict) else {}
    plans = mraw.get('plans') if isinstance(mraw.get('plans'), dict) else {}
    for k, p in plans.items():
        if isinstance(p, dict):
            pp = dict(p); pp['k'] = str(k)
            st['monitor']['plans'][str(k)] = _normalize_plan(pp)
    st['monitor']['byAcc'] = mraw.get('byAcc') if isinstance(mraw.get('byAcc'), dict) else {}
    st['queue'] = [dict(q) for q in (raw.get('queue') or []) if isinstance(q, dict)][-200:]
    st['logs'] = [dict(x) for x in (raw.get('logs') or []) if isinstance(x, dict)][:500]
    ls = raw.get('lastScan')
    st['lastScan'] = ls if isinstance(ls, dict) else None
    for key in ('lastSampleAt', 'lastSampleErrAt'):
        st[key] = int(_numf(raw.get(key), 0))
    st['lastSampleErr'] = str(raw.get('lastSampleErr') or '')
    for key in ('lastCycleAt', 'lastRefreshAt', 'cyclePendingAt'):
        st[key] = int(_numf(raw.get(key), 0))
    st['cyclePending'] = bool(raw.get('cyclePending'))
    spt = raw.get('sampleTab') if isinstance(raw.get('sampleTab'), dict) else {}
    st['sampleTab'] = {str(k): int(_numf(v, 0)) for k, v in spt.items()
                       if isinstance(v, (int, float)) and int(_numf(v, 0)) > 0}
    st['seq'] = int(_numf(raw.get('seq'), 0))
    return st


def export_state(st):
    if not isinstance(st, dict):
        return None
    try:
        return json.loads(json.dumps(st, ensure_ascii=False))
    except Exception:
        return None


# ─────────────────────────── 任务记录 / 素材 / 追投计划 ───────────────────────────
def name_key(name):
    return norm(name).lower()


def _acc_of(res):
    a = (res or {}).get('account') if isinstance((res or {}).get('account'), dict) else {}
    key = str(a.get('key') or a.get('id') or a.get('name') or 'unknown')
    name = str(a.get('name') or '') or ('账户 ' + (str(a.get('id') or '')[-6:] or key[-6:]))
    return key, name


def merge_records(st, res, browser_id='', now_ms=None):
    """采集合并：已记录 id 或同账户同名任务跳过（同名不二次收集），只收新增；返回新增记录 id 列表。"""
    now = now_ms or _now_ms()
    records = res.get('records') if isinstance(res.get('records'), list) else []
    ak, an = _acc_of(res)
    by_name = {}
    for rid, r in st['records'].items():
        k = name_key(r.get('name'))
        if k and (str(r.get('accountKey') or 'unknown') == ak) and k not in by_name:
            by_name[k] = rid
    added = []
    skipped = []
    for r in records:
        if not isinstance(r, dict):
            continue
        rid = str(r.get('id') or r.get('planId') or ('name:' + str(r.get('name') or '')))
        if not rid or rid in st['records'] or rid.startswith('name:name:'):
            skipped.append(rid); continue
        nk = name_key(r.get('name'))
        if nk and nk in by_name:
            skipped.append(rid); continue
        fields = r.get('fields') if isinstance(r.get('fields'), dict) else {}
        keep_fields = {k: fields.get(k) for k in ('budget', 'bid', 'roi', 'roi1h', 'duration', 'schedule', 'status',
                                                   'deliveryMode', 'conversionGoal', 'targeting', 'group', 'planId', 'materialsText') if k in fields}
        rec = {
            'id': rid, 'planId': str(r.get('planId') or ''), 'name': str(r.get('name') or '')[:120],
            'materialIds': [str(x) for x in (r.get('materialIds') or [])][:300],
            'materialCount': int(_numf(r.get('materialCount'), 0)),
            'materialsText': str(r.get('materialsText') or '')[:120],
            'fields': keep_fields, 'accountKey': ak, 'accountName': an, 'browserId': str(browser_id or ''),
            'capturedAt': now, 'protected': False, 'manualGroup': '', 'materialReadError': '',
            'checked': bool(r.get('checked')),
        }
        st['records'][rid] = rec
        st['order'].append(rid)
        added.append(rid)
        if nk:
            by_name[nk] = rid
    return {'added': added, 'skipped': skipped}


def merge_materials(st, materials):
    """把桥返回的素材浮层读取结果并回记录。materials: [{id, ok, ids, error}]"""
    okn = 0; idn = 0; failed = []
    for x in materials or []:
        if not isinstance(x, dict):
            continue
        rid = str(x.get('id') or '')
        rec = st['records'].get(rid)
        if rec is None:
            continue
        if x.get('ok'):
            ids = [str(i) for i in (x.get('ids') or []) if str(i)]
            merged = list(rec.get('materialIds') or [])
            for i in ids:
                if i not in merged:
                    merged.append(i)
            rec['materialIds'] = merged[:300]
            rec['materialReadError'] = ''
            rec['materialsReadAt'] = _now_ms()
            okn += 1; idn += len(ids)
        else:
            rec['materialReadError'] = str(x.get('error') or '未读到素材ID')[:120]
            failed.append(rec.get('name') or rid)
    return {'ok': okn, 'ids': idn, 'failed': failed, 'tried': len([x for x in (materials or []) if isinstance(x, dict)])}


def pick_roi(fields):
    f = fields or {}
    r1 = clean_number(f.get('roi1h'))
    if r1:
        return {'value': r1, 'field': 'roi1h'}
    r = clean_number(f.get('roi'))
    if r:
        return {'value': r, 'field': 'roi'}
    return {'value': '', 'field': ''}


def build_task_name(rec, mode, template=None, now_ms=None):
    d = datetime.fromtimestamp((now_ms or _now_ms()) / 1000.0)
    date = d.strftime('%Y%m%d'); tm = d.strftime('%H:%M:%S')
    mode_label = '放量' if mode == 'volume' else '控成本'
    tpl = template or '{plan}'
    name = (str(tpl).replace('{date}', date).replace('{time}', tm).replace('{mode}', mode_label)
            .replace('{plan}', str(rec.get('name') or '')))
    name = norm(name)
    if not name:
        name = '%s_素材追投_%s_%s' % (date, tm, mode_label)
    return name[:50]


def build_invest(rec, mode, optimize='auto', template=None, task_name=None, now_ms=None):
    """按记录生成「追投并填数」的填写单（移植自同事 Core.buildInvestPlan）。"""
    f = rec.get('fields') or {}
    budget = clean_number(f.get('budget')); roi = clean_number(f.get('roi'))
    roi1h = clean_number(f.get('roi1h')); bid = clean_number(f.get('bid')); duration = clean_number(f.get('duration'))
    warnings = []
    op = ''
    if mode == 'cost':
        want = optimize or 'auto'
        if want in ('roi', 'bid'):
            op = want
            if op == 'roi' and not (roi or roi1h):
                warnings.append('该计划没有记录到 ROI 目标（支付ROI目标 / 1小时净成交ROI目标）')
            if op == 'bid' and not bid:
                warnings.append('该计划没有记录到出价（弹窗里“我的出价”留空，需要你手动填）')
        elif roi or roi1h:
            op = 'roi'
        elif bid:
            op = 'bid'
        else:
            op = ''
        if not budget:
            warnings.append('该计划没有记录到调控预算')
    else:
        if not budget:
            warnings.append('该计划没有记录到调控预算（调控总预算）')
        if not duration:
            warnings.append('该计划没有记录到追投时长（调控时长），弹窗里的“调控时长”需要你手动填一下')
    tname = norm(task_name) if task_name else build_task_name(rec, mode, template, now_ms)
    values = {'budget': budget, 'taskName': tname}
    if mode == 'volume':
        values['duration'] = duration
    elif op == 'bid':
        values['bid'] = bid or None
    else:
        values['roi'] = roi or roi1h
        values['roi1h'] = roi1h or roi
    return {'mode': mode, 'optimize': op, 'values': values, 'taskName': tname, 'warnings': warnings}


def search_records(st, ids, mode='any', account=''):
    """素材搜索：按素材ID反查任务记录；mode='all' 为交集（任务需同时包含全部素材ID）。"""
    want = []
    for x in ids:
        x = str(x).strip()
        if x and x not in want:
            want.append(x)
    out = []
    if not want:
        return out
    for rid in st['order']:
        rec = st['records'].get(rid)
        if not rec:
            continue
        if account and str(rec.get('accountKey') or '') != account:
            continue
        mats = [str(i) for i in (rec.get('materialIds') or [])]
        hit = [i for i in want if i in mats]
        if not hit:
            continue
        if mode == 'all' and len(hit) != len(want):
            continue
        out.append({'record': rec, 'matched': hit})
    return out


def queue_add(st, rec, mode='cost', optimize='auto', task_name=None):
    """把记录加入追投队列（控成本 / 放量）；同一记录同模式进行中的不重复入队。"""
    if rec is None:
        return None, '找不到任务记录'
    mode = 'volume' if mode == 'volume' else 'cost'
    if mode == 'cost' and optimize not in ('roi', 'bid'):
        optimize = 'roi' if pick_roi(rec.get('fields') or {}).get('value') else 'bid'
    else:
        optimize = '' if mode == 'volume' else optimize
    for q in st['queue']:
        if (q.get('recordId') == rec.get('id') and q.get('mode') == mode and (q.get('optimize') or '') == (optimize or '')
                and q.get('status') in ('pending', 'filling')):
            return None, '已经在追投队列里（待执行 / 执行中）'
    built = build_invest(rec, mode, optimize or 'auto', template=st['settings'].get('taskNameTemplate'), task_name=task_name)
    if mode == 'cost' and not built['optimize']:
        return None, '这条记录缺少 ROI 目标和出价，无法生成控成本追投填写单'
    if mode == 'cost' and built['optimize'] == 'roi' and not (built['values'].get('roi') or built['values'].get('roi1h')):
        return None, '这条记录没有 ROI 目标，改用「控成本·出价」或先在列表页重新采集'
    st['seq'] = int(st.get('seq') or 0) + 1
    q = {'qid': 'q%d' % st['seq'], 'recordId': rec.get('id'), 'name': rec.get('name') or '',
         'accountKey': rec.get('accountKey') or 'unknown', 'accountName': rec.get('accountName') or '',
         'mode': mode, 'optimize': built['optimize'], 'taskName': built['taskName'],
         'values': built['values'], 'warnings': built['warnings'],
         'status': 'pending', 'createdAt': _now_ms(), 'updatedAt': _now_ms(), 'note': ''}
    st['queue'].append(q)
    return q, ''



# ─────────────────────────── 依赖 monitor 模块（运行时注入 M）的逻辑 ───────────────────────────
def _st(m):
    """取（并在需要时初始化）store['assistant']；调用方需已持 m.lock。"""
    st = m.store.get('assistant')
    if not isinstance(st, dict) or 'settings' not in st or 'monitor' not in st:
        st = default_state()
        m.store['assistant'] = st
    return st


def _log(m, lv, title, detail=''):
    line = '【追投助手】' + title + ((' · ' + detail) if detail else '')
    try:
        m.log(line[:600])
    except Exception:
        pass
    try:
        with m.lock:
            st = _st(m)
            st['logs'].insert(0, {'t': _now_ms(), 'lv': lv, 'title': title[:80], 'detail': str(detail or '')[:600]})
            del st['logs'][500:]
    except Exception:
        pass


def _win(app):
    w = getattr(app, 'asst_win', None) if app is not None else None
    try:
        if w is not None and w.alive():
            return w
    except Exception:
        pass
    return None


def browsers(m):
    out = []
    seen = set()
    with m.lock:
        for key, mon in m.store.get('monitors', {}).items():
            bid = str(mon.get('browser_id') or '')
            if not bid or bid in seen:
                continue
            seen.add(bid)
            try:
                label = m.mon_display(mon) or '未命名直播间'
                prof = str(mon.get('profile_name') or '') or ('浏览器 ' + bid[-6:])
                online = m.mon_is_online(mon)
            except Exception:
                label, prof, online = '直播间', '浏览器', False
            out.append({'bid': bid, 'key': key, 'label': label, 'profile': prof, 'online': bool(online),
                        'ext': str(mon.get('ext_ver') or '')})
    out.sort(key=lambda x: (0 if x['online'] else 1, x['label']))
    return out


def pick_browser(m):
    """自动采样 / 默认目标浏览器：设置里选的目标浏览器（在线时），否则第一个在线的浏览器。"""
    bs = browsers(m)
    if not bs:
        return ''
    with m.lock:
        st = _st(m)
        want = str(st['settings'].get('target_browser_id') or '')
    for b in bs:
        if b['bid'] == want and b['online']:
            return want
    for b in bs:
        if b['online']:
            return b['bid']
    return ''


def enqueue_run(m, fn, args=None, browser_id='', tab_id=None, kind='', meta=None, manual=False, max_ms=None):
    """给某浏览器的扩展登记一条 asst_run 指令（由页面桥执行 fn）；返回 (reqId, 错误信息)。"""
    bid = str(browser_id or '')
    if not bid:
        bid = pick_browser(m)
    if not bid:
        return None, '没有在线的直播间浏览器（请先打开千川页面并确认扩展在线）'
    with m.lock:
        m.store['asst_seq'] = int(m.store.get('asst_seq') or 0) + 1
        rid = 'a%d_%d' % (int(time.time()), m.store['asst_seq'])
        pend = {'reqId': rid, 'fn': fn, 'kind': kind or fn, 'browser_id': bid, 'ts': time.time(), 'manual': bool(manual)}
        if meta:
            pend.update(meta)
        m.store.setdefault('asst_pending', {})[rid] = pend
        for k in [k for k, v in m.store['asst_pending'].items() if time.time() - v.get('ts', 0) > 400]:
            m.store['asst_pending'].pop(k, None)
        m.store['cmd_seq'] += 1
        cmd = {'seq': m.store['cmd_seq'], 'action': 'asst_run', 'ts': time.time(), 'reqId': rid,
               'fn': fn, 'args': args or {}, 'browserId': bid, 'name': (meta or {}).get('label', '')}
        if tab_id is not None:
            cmd['tab_id'] = tab_id
        if max_ms:
            cmd['max_ms'] = int(max_ms)
        m.store['commands'].append(cmd)
        m.store['commands'] = [c for c in m.store['commands'] if time.time() - c['ts'] < 300][-40:]
        return rid, ""


def _push_mark(p, mk):
    if not isinstance(p.get('marks'), list):
        p['marks'] = []
    t = int(_numf(mk.get('t'), _now_ms()))
    m = {'id': 'm%d_%d' % (t, len(p['marks'])), 't': t, 'auto': bool(mk.get('auto')),
         'field': str(mk.get('field') or ''), 'type': str(mk.get('type') or 'other'),
         'label': str(mk.get('label') or '动作')[:16], 'text': str(mk.get('text') or mk.get('label') or '')[:160],
         'note': str(mk.get('note') or '')[:120],
         'from': mk.get('from') if isinstance(mk.get('from'), (int, float)) else None,
         'to': mk.get('to') if isinstance(mk.get('to'), (int, float)) else None}
    p['marks'].append(m)
    p['marks'].sort(key=lambda x: x['t'])
    if len(p['marks']) > 40:
        p['marks'] = p['marks'][-40:]
    return m


def _find_record_id(st, name, ak, browser_id=''):
    nk = name_key(name)
    if not nk:
        return ''
    hit = ''
    for rid in st['order']:
        r = st['records'].get(rid)
        if not r:
            continue
        if name_key(r.get('name')) != nk:
            continue
        if str(r.get('accountKey') or 'unknown') != str(ak or 'unknown'):
            continue
        if hit:
            continue
        hit = rid
    return hit


def apply_monitor_sample(m, res, browser_id='', now_ms=None):
    """把扩展桥返回的一次列表采样（monitorSample.rows）并进监控状态并逐条判定（移植自同事 panel.monSample）。"""
    now = now_ms or _now_ms()
    acc = res.get('account') if isinstance(res.get('account'), dict) else {}
    ak = str(acc.get('key') or acc.get('id') or acc.get('name') or 'unknown')
    an = str(acc.get('name') or '') or ('账户 ' + ak[-6:])
    rows = res.get('rows') if isinstance(res.get('rows'), list) else []
    with m.lock:
        st = _st(m)
        cfg = mon_config(st['settings']['monitor'])
        plans = st['monitor']['plans']
        alerted = []
        auto_marked = []
        resumed = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            pid = str(row.get('planId') or '')
            name = str(row.get('name') or '')
            key = ('%s|' % (browser_id or '')) + (('p:' + pid) if pid else ('n:' + ak + ':' + name))
            if key in seen:
                continue
            seen.add(key)
            p = plans.get(key)
            if not p:
                p = _normalize_plan({'k': key, 'id': pid, 'name': name, 'accountKey': ak, 'accountName': an,
                                     'browserId': browser_id, 'firstAt': now, 'pts': [], 'st': 'pending', 'stAt': now})
            if p.get('gone'):
                # 之前消失被判暂停的计划又出现在列表里：恢复监控
                p['gone'] = False
                p['goneAt'] = 0
                resumed.append({'key': key, 'name': p.get('name') or name})
            p['name'] = name or p.get('name') or ''
            p['id'] = pid or p.get('id') or ''
            p['accountKey'] = ak
            p['accountName'] = an
            p['browserId'] = browser_id
            prev = {'bid': p.get('lastBid'), 'roi': p.get('lastRoi'), 'roi1h': p.get('lastRoi1h'),
                    'budget': (p.get('budget') if _numf(p.get('budget'), 0) > 0 else None)}
            nxt = {'bid': row.get('bid'), 'roi': row.get('roi'), 'roi1h': row.get('roi1h'),
                   'budget': (row.get('budget') if _numf(row.get('budget'), 0) > 0 else None)}
            for mk in mon_auto_marks(prev, nxt, now):
                _push_mark(p, mk)
                auto_marked.append({'name': p['name'], 'mk': mk})
            if row.get('bid') is not None:
                p['lastBid'] = row.get('bid')
            if row.get('roi') is not None:
                p['lastRoi'] = row.get('roi')
            if row.get('roi1h') is not None:
                p['lastRoi1h'] = row.get('roi1h')
            p['actRoi'] = row.get('actRoi')
            p['actRoi1h'] = row.get('actRoi1h')
            if _numf(row.get('budget'), 0) > 0:
                p['budget'] = _numf(row.get('budget'), 0)
            if row.get('statusText'):
                p['statusText'] = str(row.get('statusText'))
            born = mon_born_ms(row.get('createdText'), now)
            if born:
                p['bornAt'] = born
            show = -1 if row.get('show') is None else _numf(row.get('show'), -1)
            clicks = -1 if row.get('clicks') is None else _numf(row.get('clicks'), -1)
            cost = _numf(row.get('cost'), 0.0)
            pts = p['pts']
            if pts and now - pts[-1][0] < 20000:
                pts[-1][0] = now; pts[-1][1] = cost; pts[-1][2] = show; pts[-1][3] = clicks
            else:
                pts.append([now, cost, show, clicks])
            keep_from = now - cfg['keepMin'] * 60000
            while len(pts) > 2 and pts[0][0] < keep_from:
                pts.pop(0)
            if len(pts) > MAX_POINTS:
                del pts[:len(pts) - MAX_POINTS]
            if not p.get('firstAt'):
                p['firstAt'] = now
            p['lastAt'] = now
            p['lastCost'] = cost
            p['recId'] = _find_record_id(st, p['name'], ak, browser_id)
            prev_st = p.get('st') or 'pending'
            j = mon_judge({'pts': pts, 'bornAt': p.get('bornAt'), 'budget': p.get('budget'),
                           'statusText': p.get('statusText'), 'prevSt': prev_st}, cfg, now)
            p['st'] = j['st']; p['note'] = j['note']; p['speed'] = j['speed']; p['peak'] = j['peak']
            p['lastDelta'] = j['delta']; p['showSpeed'] = j.get('showSpeed')
            if j['st'] != prev_st:
                p['stAt'] = now
            cooled = (not p.get('alertAt')) or (now - p.get('alertAt') >= (cfg['cooldownMin'] or 0) * 60000)
            if mon_is_bad(j['st']) and not mon_is_bad(prev_st) and not p.get('muted') and not p.get('replacedBy') and cooled:
                p['alertAt'] = now
                alerted.append({'key': key, 'name': p['name'], 'st': j['st'], 'note': j['note']})
            plans[key] = p
        # 每次采样自动记录「已消失计划」：上一轮还在、这次列表里没有了 → 判定为已暂停，不再监控 / 不再告警
        gone_new = []
        for k, p in list(plans.items()):
            if p.get('gone'):
                continue
            if str(p.get('browserId') or '') != str(browser_id or ''):
                continue
            if str(p.get('accountKey') or 'unknown') != ak:
                continue
            if k in seen or not (p.get('lastAt') or 0):
                continue
            p['gone'] = True
            p['goneAt'] = now
            p['st'] = 'paused'
            p['stAt'] = now
            p['speed'] = 0.0
            p['note'] = '本次采样未在列表中出现（已消失）→ 判定为已暂停，不再监控'
            gone_new.append({'key': k, 'name': p.get('name') or p.get('id') or ''})
        # 清理：未消失计划 12 小时没再出现才清；已消失计划作为记录保留（最多 120 条）
        for k in list(plans.keys()):
            if plans[k].get('gone'):
                continue
            if (plans[k].get('lastAt') or 0) < now - 12 * 3600 * 1000:
                plans.pop(k, None)
        gone_ids = [k for k, p in plans.items() if p.get('gone')]
        if len(gone_ids) > 120:
            gone_ids.sort(key=lambda k: plans[k].get('goneAt') or plans[k].get('lastAt') or 0)
            for k in gone_ids[:len(gone_ids) - 120]:
                plans.pop(k, None)
        if len(plans) > 300:
            ks = sorted(plans.keys(), key=lambda k: (1 if plans[k].get('gone') else 0, plans[k].get('lastAt') or 0))
            for k in ks[:len(plans) - 300]:
                plans.pop(k, None)
        st['monitor']['byAcc'][ak] = {'at': now, 'name': an, 'count': len(rows), 'cols': res.get('col') or {},
                                      'browserId': browser_id}
        st['lastSampleAt'] = now
        st['lastSampleErr'] = ''
        return {'alerted': alerted, 'auto_marked': auto_marked, 'gone': gone_new, 'resumed': resumed,
                'count': len(rows), 'error': ''}


def _summarize_check(audit):
    a = audit if isinstance(audit, dict) else {}
    clicked = a.get('clicked') or []
    already = a.get('alreadyChecked') or []
    failed = a.get('clickFailed') or []
    missing = a.get('missingOnPage') or []
    unchecked = a.get('unchecked') or []
    unfailed = a.get('uncheckFailed') or []
    bits = ['确认勾选 %d 个' % len(clicked)]
    if already:
        bits.append('已勾选 %d 个' % len(already))
    if unchecked:
        bits.append('取消非目标已勾选 %d 个' % len(unchecked))
    if failed:
        bits.append('点了没生效 %d 个' % len(failed))
    if unfailed:
        bits.append('取消非目标未生效 %d 个' % len(unfailed))
    if missing:
        bits.append('未找到 %d 个' % len(missing))
    return '；'.join(bits)


def handle_asst_result(app, payload, m):
    """处理扩展后台 POST /asst 发回来的执行结果（由 App.drain 调用）。"""
    rid = str((payload or {}).get('reqId') or '')
    with m.lock:
        pend = (m.store.get('asst_pending') or {}).pop(rid, None)
        if pend is None:
            return
        st = _st(m)
    fn = pend.get('fn'); kind = pend.get('kind') or fn
    res = payload.get('result') if isinstance(payload.get('result'), dict) else None
    ok = bool(payload.get('ok')) and res is not None
    err = str(payload.get('error') or '')
    bid = pend.get('browser_id') or ''
    win = _win(app)
    now = _now_ms()
    try:
        if kind == 'monitorSample':
            cycle = bool(pend.get('cycle'))
            sample_ok = bool(ok and res.get('ok'))
            if sample_ok:
                info = apply_monitor_sample(m, res, bid, now)
                with m.lock:
                    st = _st(m)
                    st['lastSampleAt'] = now
                    if payload.get('tab_id') is not None:
                        st['sampleTab'][bid] = int(payload.get('tab_id'))
                    counts = {'dead': 0, 'slow': 0, 'pending': 0, 'normal': 0}
                    for pp in st['monitor']['plans'].values():
                        if not pp.get('gone') and pp.get('st') in counts:
                            counts[pp['st']] += 1
                if info.get('alerted'):
                    for a in info['alerted']:
                        _log(m, 'warn', '流速异常（需重建）', '%s：%s' % (a['name'], a['note']))
                if info.get('auto_marked'):
                    _log(m, 'info', '监控到页面参数变化（自动标注）',
                         '；'.join('%s %s' % (x['name'], x['mk']['text']) for x in info['auto_marked'][:4]))
                if info.get('gone'):
                    _log(m, 'warn', '计划已消失 → 判定已暂停，不再监控',
                         '、'.join(x['name'] for x in info['gone'][:8]) + ((' 等 %d 个' % len(info['gone'])) if len(info['gone']) > 8 else ''))
                if info.get('resumed'):
                    _log(m, 'info', '已消失计划重新出现 → 恢复监控',
                         '、'.join(x['name'] for x in info['resumed'][:8]))
                _log(m, 'ok', '流速采样', '读到 %d 条计划；停流 %d、变慢 %d、观察中 %d、正常 %d%s' % (
                    info['count'], counts['dead'], counts['slow'], counts['pending'], counts['normal'],
                    ('；已消失判暂停 %d 个' % len(info['gone'])) if info.get('gone') else ''))
                if win:
                    win.refresh_monitor()
                    if pend.get('manual'):
                        win.set_status('采样完成：读到 %d 条计划（%s）' % (
                            info['count'], (res.get('page') or {}).get('title') or (payload.get('title') or '追投列表页')))
            else:
                e = (res or {}).get('error') if isinstance(res, dict) else ''
                msg = err or e or '采样失败'
                if msg == 'no-qianchuan-tab':
                    msg = '该浏览器里没有打开千川页面'
                elif msg == 'assistant-not-ready':
                    msg = '页面桥还没就绪，请在千川页面按 F5 后再试'
                with m.lock:
                    _st(m)['lastSampleErr'] = msg
                    _st(m)['lastSampleErrAt'] = now
                    # 采样失败（如当前停在别的页面时）也尽量不把错误标签记成成功标签
                if pend.get('manual'):
                    _log(m, 'warn', '流速采样失败', msg)
                if win:
                    win.refresh_monitor()
                    win.set_status('采样失败：' + msg[:120], warn=True)
            m.save_snapshot()
            if cycle:
                _after_cycle_sample(app, m, bid, sample_ok)
            return

        if kind == 'scanPage':
            if not ok:
                msg = _err_text(err, '采集失败')
                _log(m, 'warn', '采集当前页失败', msg)
                if win:
                    win.set_status('采集失败：' + msg[:120], warn=True)
                return
            if not res.get('ok'):
                msg = str(res.get('error') or '当前页面没有识别到任务列表表格')
                with m.lock:
                    st = _st(m); st['lastScan'] = {'at': now, 'error': msg[:200]}
                _log(m, 'warn', '采集当前页失败', msg[:200])
                if win:
                    win.set_status('采集失败：' + msg[:120], warn=True)
                return
            with m.lock:
                st = _st(m)
                merged = merge_records(st, res, bid, now)
                st['lastScan'] = {'at': now, 'url': (res.get('page') or {}).get('url'), 'title': (res.get('page') or {}).get('title'),
                                  'headers': res.get('headers') or [], 'parsed': len(res.get('records') or []),
                                  'added': len(merged['added']), 'skipped': len(merged['skipped']), 'error': ''}
                targets = []
                for rid in merged['added']:
                    rec = st['records'][rid]
                    if rec.get('materialCount', 0) > len(rec.get('materialIds') or []):
                        targets.append({'id': rid, 'planId': rec.get('planId') or '', 'name': rec.get('name') or '',
                                        'materialCount': rec.get('materialCount') or 0})
                auto_read = bool(st['settings'].get('autoReadMaterials', True)) and bool(targets)
            _log(m, 'ok', '采集当前页', '解析 %d 条，新增 %d 条，跳过已记录/同名 %d 条；表头：%s' % (
                len(res.get('records') or []), len(merged['added']), len(merged['skipped']),
                ' / '.join(str(x) for x in (res.get('headers') or [])[:8])))
            if win:
                win.refresh_records(); win.refresh_monitor()
                win.set_status('采集完成：新增 %d 条，跳过 %d 条' % (len(merged['added']), len(merged['skipped'])))
            m.save_snapshot()
            if auto_read:
                _run_materials(m, targets, bid, kind='scanMaterials', max_ms=60000 + 5000 * len(targets))
                if win:
                    win.set_status('采集完成：新增 %d 条；正在逐行读取素材ID（%d 条）…' % (len(merged['added']), len(targets)))
            return

        if kind == 'scanMaterials':
            if not ok or not res.get('ok'):
                msg = _err_text(err or ((res or {}).get('error') if isinstance(res, dict) else ''), '读取素材ID失败')
                _log(m, 'warn', '读取素材ID失败', msg)
                if win:
                    win.set_status('读取素材ID失败：' + msg[:100], warn=True)
                return
            with m.lock:
                st = _st(m)
                info = merge_materials(st, res.get('materials') or [])
            _log(m, 'ok' if not info['failed'] else 'warn', '读取素材ID',
                 '读取 %d 条：成功 %d 条、读到 %d 个素材ID%s' % (
                     info['tried'], info['ok'], info['ids'],
                     ('；未读到：' + '、'.join(info['failed'][:6])) if info['failed'] else ''))
            if win:
                win.refresh_records()
                win.set_status('读取素材ID：成功 %d/%d 条，共 %d 个素材ID%s' % (
                    info['ok'], info['tried'], info['ids'], ('；未读到 %d 条' % len(info['failed'])) if info['failed'] else ''))
            m.save_snapshot()
            return

        if kind == 'checkMaterials':
            if not ok:
                msg = _err_text(err, '勾选素材失败')
                _log(m, 'warn', '按素材ID勾选素材失败', msg)
                if win:
                    win.set_status('勾选失败：' + msg[:120], warn=True)
                return
            sm = _summarize_check(res)
            bad = bool((res.get('clickFailed') or []) or (res.get('missingOnPage') or []) or (res.get('uncheckFailed') or []))
            _log(m, 'warn' if bad else 'ok', '按素材ID勾选素材 · %s' % (pend.get('label') or ''), sm + '（只勾选，未点提交）')
            if win:
                win.set_status('勾选素材：' + sm, warn=bad)
            return

        if kind == 'invest':
            qid = pend.get('qid') or ''
            with m.lock:
                st = _st(m)
                q = next((x for x in st['queue'] if x.get('qid') == qid), None)
            if not ok:
                msg = _err_text(err, '执行失败')
                with m.lock:
                    if q is not None:
                        q['status'] = 'failed'; q['note'] = msg[:160]; q['updatedAt'] = now
                _log(m, 'warn', '追投并填写数据失败 · %s' % (pend.get('label') or ''), msg)
                if win:
                    win.refresh_queue(); win.set_status('执行失败：' + msg[:120], warn=True)
                m.save_snapshot()
                return
            audit = res.get('audit') or {}
            r2 = res.get('res') if isinstance(res.get('res'), dict) else None
            chk = _summarize_check(audit) if audit else ''
            if res.get('aborted'):
                note = str(res.get('reason') or '素材勾选未全部生效，未点追投')
                with m.lock:
                    if q is not None:
                        q['status'] = 'failed'; q['note'] = note[:160]; q['updatedAt'] = now
                _log(m, 'warn', '追投并填写数据 · 未点追投 · %s' % (pend.get('label') or ''), chk + '；' + note)
                if win:
                    win.refresh_queue(); win.set_status('未点追投：' + note[:110], warn=True)
                m.save_snapshot()
                return
            if r2 and r2.get('ok'):
                filled = '；'.join('%s=%s' % (f.get('label'), f.get('actual')) for f in (r2.get('filled') or []))
                note = '已点追投并填写：' + filled + '（未点提交，请核对后自己提交）'
                with m.lock:
                    if q is not None:
                        q['status'] = 'filled'; q['note'] = note[:200]; q['updatedAt'] = now
                _log(m, 'ok', '追投并填写数据 · %s' % (pend.get('label') or ''), (chk + '；' if chk else '') + note)
                if win:
                    win.refresh_queue(); win.set_status('已填写（未提交）：' + filled[:90], warn=False)
            else:
                note = ''
                if r2:
                    note = str(r2.get('error') or '') or ('；'.join(r2.get('warnings') or []) or ('缺失：' + '、'.join(r2.get('missingFields') or [])))
                note = note or '填写失败'
                with m.lock:
                    if q is not None:
                        q['status'] = 'failed'; q['note'] = note[:160]; q['updatedAt'] = now
                _log(m, 'warn', '追投并填写数据未完成 · %s' % (pend.get('label') or ''), (chk + '；' if chk else '') + note)
                if win:
                    win.refresh_queue(); win.set_status('追投填数未完成：' + note[:110], warn=True)
            m.save_snapshot()
            return
    except Exception:
        _log(m, 'error', '处理扩展返回出错', traceback.format_exc()[-300:])


def _err_text(err, default='操作失败'):
    e = str(err or '')
    mapping = {
        'no-qianchuan-tab': '该浏览器里没有打开千川页面（请先打开对应列表页）',
        'assistant-not-ready': '页面桥还没就绪，请在千川页面按 F5 刷新后再试',
        'run-failed': '页面没有返回结果',
        'no-url': '扩展版本过旧',
    }
    if e in mapping:
        return mapping[e]
    if e.startswith('timeout:asst_run') or e.startswith('timeout:inject-assistant'):
        return '页面响应超时（页面可能正在加载 / 被弹窗挡住）'
    return e[:200] or default


# ─────────────────────────── 软件主动发起的请求 ───────────────────────────
def request_monitor_sample(app, m, manual=True, bid=None, label=None):
    with m.lock:
        st = _st(m)
        enabled = bool(st['settings']['monitor'].get('enabled', True))
        want = str(st['settings'].get('target_browser_id') or '')
        cand = []
        for key, mon in m.store.get('monitors', {}).items():
            b = str(mon.get('browser_id') or '')
            if not b:
                continue
            try:
                on = bool(m.mon_is_online(mon)); lbl = m.mon_display(mon) or ''
            except Exception:
                on, lbl = False, ''
            cand.append((b, on, lbl))
    if not enabled and not manual:
        return None
    if not bid:
        for b, on, lbl in cand:
            if on and b == want:
                bid, label = b, lbl
                break
        if not bid:
            for b, on, lbl in cand:
                if on:
                    bid, label = b, lbl
                    break
    if not bid:
        if manual:
            _log(m, 'warn', '流速采样未发送', '没有在线的直播间浏览器')
            w = _win(app)
            if w:
                w.set_status('没有在线的直播间浏览器（请先打开千川页面并确认扩展在线）', warn=True)
        return None
    with m.lock:
        st = _st(m)
        tab_id = None if manual else (st.get('sampleTab') or {}).get(bid)
        if tab_id is not None:
            tab_id = int(tab_id)
    call_args = {'prefer_active': True} if manual else {}
    rid, msg = enqueue_run(m, 'monitorSample', call_args, browser_id=bid, tab_id=tab_id, kind='monitorSample',
                           meta={'label': label or ''}, manual=manual, max_ms=30000)
    if rid is None:
        if manual:
            _log(m, 'warn', '流速采样未发送', msg)
            w = _win(app)
            if w:
                w.set_status(msg, warn=True)
        return None
    w = _win(app)
    if w and manual:
        w.set_status('已请求采样千川追投列表页…（后台读取，不切换当前页面；%s）' % (label or '浏览器'))
    return rid

def request_scan_page(app, m, manual=True, browser_id=None):
    bid = browser_id or pick_browser(m)
    rid, msg = enqueue_run(m, 'scanPage', {'settings': {}}, browser_id=bid, kind='scanPage', manual=manual, max_ms=60000)
    if rid is None:
        _log(m, 'warn', '采集未发送', msg)
        w = _win(app)
        if w:
            w.set_status(msg, warn=True)
        return None
    w = _win(app)
    if w:
        w.set_status('正在读取当前千川任务/计划列表页…')
    return rid


def _run_materials(m, targets, bid, kind='scanMaterials', max_ms=120000):
    rid, msg = enqueue_run(m, 'scanWithMaterials', {'settings': {}, 'targets': targets, 'timeout': 1400, 'apiMs': 120},
                           browser_id=bid, kind=kind, manual=True, max_ms=max_ms)
    if rid is None:
        _log(m, 'warn', '读取素材ID未发送', msg)
    return rid


def request_materials(app, m, rec_ids=None, manual=True):
    with m.lock:
        st = _st(m)
        targets = []
        for rid in (rec_ids if rec_ids is not None else st['order']):
            rec = st['records'].get(rid)
            if not rec:
                continue
            if rec_ids is None:
                exp = rec.get('materialCount') or 0
                if rec.get('materialIds') and (not exp or len(rec['materialIds']) >= exp):
                    continue
            targets.append({'id': rid, 'planId': rec.get('planId') or '', 'name': rec.get('name') or '',
                            'materialCount': rec.get('materialCount') or 0})
    if not targets:
        w = _win(app)
        if w:
            w.set_status('没有需要读取素材ID的任务（缺少素材的行已在记录里，或没有记录）', warn=True)
        return None
    bid = pick_browser(m)
    req = _run_materials(m, targets, bid, kind='scanMaterials', max_ms=min(300000, 60000 + 5000 * len(targets)))
    w = _win(app)
    if req and w:
        w.set_status('正在逐行悬停素材列读取素材ID（%d 条）…' % len(targets))
    return req


def request_check_materials(app, m, rec_id, manual=True):
    with m.lock:
        st = _st(m)
        rec = st['records'].get(rec_id)
        if not rec:
            return None
        targets = list(rec.get('materialIds') or [])
        uncheck = bool(st['settings'].get('uncheckExtra', True))
        name = rec.get('name') or rec_id
    if not targets:
        w = _win(app)
        if w:
            w.set_status('这条任务记录还没有素材ID：先到任务列表页采集，或点「读取素材ID」', warn=True)
        return None
    bid = pick_browser(m)
    rid, msg = enqueue_run(m, 'checkMaterials',
                           {'targetIds': targets, 'uncheckExtra': uncheck}, browser_id=bid,
                           kind='checkMaterials', meta={'label': name}, manual=manual, max_ms=min(240000, 60000 + 4000 * len(targets)))
    if rid is None:
        w = _win(app)
        if w:
            w.set_status(msg, warn=True)
        _log(m, 'warn', '按素材ID勾选素材未发送', msg)
        return None
    _log(m, 'info', '按素材ID勾选素材 · 已发送指令', name + '（%d 个目标素材ID）' % len(targets))
    w = _win(app)
    if w:
        w.set_status('已请求在素材页按素材ID逐个勾选：%s（%d 个）…' % (name[:24], len(targets)))
    return rid


def request_queue_run(app, m, qid):
    with m.lock:
        st = _st(m)
        q = next((x for x in st['queue'] if x.get('qid') == qid), None)
        if q is None:
            return None
        if q.get('status') == 'filling':
            w = _win(app)
            if w:
                w.set_status('这条队列项正在执行中，请等它完成…', warn=True)
            return None
        rec = st['records'].get(q.get('recordId'))
        targets = list((rec or {}).get('materialIds') or [])
        uncheck = bool(st['settings'].get('uncheckExtra', True))
        args = {'targetIds': targets, 'mode': q.get('mode') or 'cost',
                'optimize': q.get('optimize') or ('roi' if (q.get('mode') or 'cost') == 'cost' else ''),
                'values': q.get('values') or {}, 'uncheckExtra': uncheck}
        q['status'] = 'filling'; q['updatedAt'] = _now_ms(); q['note'] = '正在页面勾选素材 / 填追投弹窗…'
        name = q.get('name') or qid
    bid = pick_browser(m)
    rid, msg = enqueue_run(m, 'invest', args, browser_id=bid, kind='invest', meta={'qid': qid, 'label': name},
                           manual=True, max_ms=240000)
    if rid is None:
        with m.lock:
            if q is not None:
                q['status'] = 'pending'; q['note'] = msg
        _log(m, 'warn', '追投队列执行未发送', msg)
        w = _win(app)
        if w:
            w.refresh_queue(); w.set_status(msg, warn=True)
        return None
    _log(m, 'info', '追投队列开始执行（不会自动提交）', '%s · %s' % (
        name, '放量追投' if args['mode'] == 'volume' else ('控成本·' + ('ROI' if args['optimize'] == 'roi' else '出价'))))
    w = _win(app)
    if w:
        w.refresh_queue()
        w.set_status('已请求在页面执行：%s（自动勾选素材 → 点追投 → 填数；绝不点提交）…' % name[:24])
    m.save_snapshot()
    return rid


def request_add_queue(app, m, rec_id, mode='cost', optimize='auto'):
    with m.lock:
        st = _st(m)
        rec = st['records'].get(rec_id)
        q, msg = queue_add(st, rec, mode, optimize)
    w = _win(app)
    if q is None:
        if w:
            w.set_status('加入追投队列失败：' + msg, warn=True)
        return None
    _log(m, 'info', '加入追投队列', '%s · %s · 任务名：%s' % (q['name'], '放量追投' if q['mode'] == 'volume' else ('控成本·' + ('ROI' if q['optimize'] == 'roi' else '出价')), q['taskName']))
    if w:
        w.refresh_queue()
        w.set_status('已加入追投队列：%s（到「追投队列」页可执行）' % q['name'][:24])
    m.save_snapshot()
    return q


def _after_cycle_sample(app, m, bid, sample_ok):
    """5 分钟联动周期的第二步：采样完成（或失败）后，才触发原本的「刷新调控页并采集」。"""
    with m.lock:
        st = _st(m)
        st['cyclePending'] = False
        st['lastRefreshAt'] = time.time()
    try:
        m.request_report(refresh=True)
    except Exception:
        pass
    _log(m, 'info', '5 分钟联动：%s → 触发刷新调控页' % ('采样完成' if sample_ok else '采样未成功，仍按原节奏'),
         '采样期间不刷新网页；采样完成后再由原 5 分钟刷新逻辑 F5 调控页并采集')


def auto_tick(app, m):
    """主界面每 1 秒调用一次：每 5 分钟（intervalSec，默认 300）一个联动周期 —
       先让目标浏览器在后台只读采样追投任务/计划列表页（不切标签、不刷新）；
       采样完成后（_after_cycle_sample）再触发原本的 5 分钟刷新一次调控页并采集。
       监控关闭时仍按 5 分钟刷新调控页。"""
    try:
        now = time.time()
        with m.lock:
            st = m.store.get('assistant')
            if not isinstance(st, dict) or 'settings' not in st:
                return
            cfg = mon_config(st['settings'].get('monitor'))
            interval = max(20.0, number_float(cfg.get('intervalSec'), 300.0))
            if not m.store.get('monitors'):
                return
            pend = m.store.get('asst_pending') or {}
            if any(p.get('kind') == 'monitorSample' and now - p.get('ts', 0) < 120 for p in pend.values()):
                return
            if st.get('cyclePending'):
                ts = number_float(st.get('cyclePendingAt'), 0) / 1000.0
                if now - ts < 45:
                    return
                st['cyclePending'] = False
            last = number_float(st.get('lastCycleAt'), 0) or number_float(st.get('lastAutoAt'), 0)
            if now - last < interval:
                return
            st['lastCycleAt'] = now
            st['lastAutoAt'] = now  # 兼容旧字段
            enable = bool(cfg.get('enabled', True))
            if enable:
                st['cyclePending'] = True
                st['cyclePendingAt'] = int(now * 1000)
            want = str(st['settings'].get('target_browser_id') or '')
            bids = []
            labels = {}
            for _k, mon in m.store.get('monitors', {}).items():
                b = str(mon.get('browser_id') or '')
                if b and m.mon_is_online(mon):
                    if b not in bids:
                        bids.append(b)
                    try:
                        labels.setdefault(b, m.mon_display(mon) or '')
                    except Exception:
                        pass
            bid = want if want in bids else (bids[0] if bids else '')
            tab_id = (st.get('sampleTab') or {}).get(bid) if bid else None
            if tab_id is not None:
                tab_id = int(tab_id)
            if not enable:
                st['cyclePending'] = False
        if not bid:
            with m.lock:
                _st(m)['cyclePending'] = False
            return
        if not enable:
            # 计划监控关闭：依然每 5 分钟刷新一次调控页（原行为）
            try:
                m.request_report(refresh=True)
            except Exception:
                pass
            with m.lock:
                _st(m)['lastRefreshAt'] = now
            return
        rid, msg = enqueue_run(m, 'monitorSample', {}, browser_id=bid, tab_id=tab_id, kind='monitorSample',
                               meta={'label': labels.get(bid, ''), 'cycle': True}, manual=False, max_ms=30000)
        if rid is None:
            with m.lock:
                _st(m)['cyclePending'] = False
            _log(m, 'warn', '计划监控采样未发送', msg)
            try:
                m.request_report(refresh=True)
            except Exception:
                pass
    except Exception:
        try:
            m.write_crash_log('assistant auto_tick:\n' + traceback.format_exc())
        except Exception:
            pass

def export_monitor_csv(st, path):
    rows = sorted(st['monitor']['plans'].values(), key=lambda p: (0 if not (p.get('muted') or p.get('replacedBy')) else 9, mon_rank(p.get('st'))))
    with io.open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['状态', '计划名称', '计划ID', '账户', '流速(元/时)', '峰速(元/时)', '近%s分涨(元)' % 'N', '预算', '出价', 'ROI目标', '实际ROI', '备注'])
        for p in rows:
            w.writerow([('已暂停(消失)' if p.get('gone') else mon_status_label(p.get('st'))), p.get('name'), p.get('id'), p.get('accountName'),
                        mon_speed_text(p.get('speed')), mon_speed_text(p.get('peak')), '%.2f' % _numf(p.get('lastDelta'), 0),
                        p.get('budget') or '', p.get('lastBid') if p.get('lastBid') is not None else '',
                        p.get('lastRoi') if p.get('lastRoi') is not None else (p.get('lastRoi1h') if p.get('lastRoi1h') is not None else ''),
                        p.get('actRoi') if p.get('actRoi') is not None else '', p.get('note') or ''])
    return len(rows)



# ─────────────────────────── 软件内界面：追投助手中心 ───────────────────────────
def _fmt_time(ms, date=False):
    try:
        d = datetime.fromtimestamp((ms or 0) / 1000.0)
    except Exception:
        return '-'
    return (d.strftime('%m-%d %H:%M') if date else d.strftime('%H:%M:%S'))


class MarkDialog(tk.Toplevel):
    """标注动作：选择动作类型 + 备注。"""

    def __init__(self, parent, m, plan_name):
        super().__init__(parent)
        self.m = m
        self.result = None
        self.title('标注动作 · %s' % (plan_name or '')[:30])
        try:
            m.apply_icon(self)
        except Exception:
            pass
        self.configure(bg=m.BG)
        self.transient(parent)
        self.resizable(False, False)
        wrap = tk.Frame(self, bg=m.BG)
        wrap.pack(fill='both', expand=True, padx=20, pady=16)
        tk.Label(wrap, text='给「%s」标注一个动作（用于观察动作后消耗有没有重新起来）' % (plan_name or '')[:40],
                 font=(m.F_UI, 10, 'bold'), fg=m.TEXT, bg=m.BG).pack(anchor='w')
        row = tk.Frame(wrap, bg=m.BG)
        row.pack(fill='x', pady=(10, 6))
        tk.Label(row, text='动作类型', font=(m.F_UI, 9), fg=m.TEXT, bg=m.BG).pack(side='left')
        self.type_var = tk.StringVar(value=list(MONITOR_MARK_LABELS.keys())[0])
        cb = ttk.Combobox(row, state='readonly', width=16, values=[MONITOR_MARK_LABELS[k] for k in MONITOR_MARK_LABELS])
        cb.current(0)
        self._keys = list(MONITOR_MARK_LABELS.keys())
        self._cb = cb
        cb.pack(side='left', padx=(8, 0))
        row2 = tk.Frame(wrap, bg=m.BG)
        row2.pack(fill='x', pady=(2, 8))
        tk.Label(row2, text='备注（可选）', font=(m.F_UI, 9), fg=m.TEXT, bg=m.BG).pack(side='left')
        self.note_var = tk.StringVar()
        tk.Entry(row2, textvariable=self.note_var, font=(m.F_UI, 9), width=34, bg=m.SURFACE2, fg=m.TEXT,
                 relief='flat').pack(side='left', padx=(8, 0), fill='x', expand=True, ipady=3)
        brow = tk.Frame(wrap, bg=m.BG)
        brow.pack(fill='x', pady=(8, 0))
        m._mini_btn(brow, '取消', self.destroy).pack(side='right')
        m._mini_btn(brow, '确定标注', self._ok, primary=True).pack(side='right', padx=(0, 8))
        self._cb.bind('<<ComboboxSelected>>', self._on_sel)
        self.bind('<Return>', lambda e: self._ok())
        self.bind('<Escape>', lambda e: self.destroy())
        self.update_idletasks()
        try:
            m._center_popup(self, parent, 460, max(200, self.winfo_reqheight()))
        except Exception:
            pass
        self.grab_set()

    def _on_sel(self, _e=None):
        pass

    def _ok(self):
        idx = self._cb.current()
        key = self._keys[idx] if 0 <= idx < len(self._keys) else 'other'
        label = MONITOR_MARK_LABELS.get(key, '其他动作')
        note = str(self.note_var.get() or '').strip()[:80]
        self.result = {'type': key, 'label': label, 'note': note,
                       'text': label + (('（' + note + '）') if note else '')}
        self.destroy()


class AssistantCenterWindow(tk.Toplevel):
    """追投助手中心（全部界面在软件内）：计划监控 / 任务记录 / 素材搜索 / 追投队列 / 运行日志 / 设置。"""

    def __init__(self, app, m):
        super().__init__(app)
        self.app = app
        self.m = m
        self._alive = True
        self.mon_filter = 'all'
        self._mon_map = {}
        self.title('追投助手 · 计划监控（千川追投批量助手已集成到软件内）')
        try:
            m.apply_icon(self)
        except Exception:
            pass
        self.configure(bg=m.BG)
        try:
            m._center_popup(self, app, 1260, 860)
        except Exception:
            self.geometry('1260x860+70+40')
        self.minsize(1040, 680)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self._build()
        self.refresh_all()
        self.after(1800, self._tick)

    def alive(self):
        try:
            return bool(self._alive and self.winfo_exists())
        except Exception:
            return False

    def close(self):
        self._alive = False
        try:
            if getattr(self.app, 'asst_win', None) is self:
                self.app.asst_win = None
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    # ── 界面搭建 ──
    def _build(self):
        m = self.m
        head = tk.Frame(self, bg=m.BG)
        head.pack(fill='x', padx=18, pady=(12, 6))
        left = tk.Frame(head, bg=m.BG)
        left.pack(side='left', fill='x', expand=True)
        tk.Label(left, text='追投助手 · 计划监控', font=(m.F_UI, 13, 'bold'), fg=m.TEXT, bg=m.BG).pack(anchor='w')
        tk.Label(left, text='同事的「千川追投批量助手」已集成到软件内：扩展只负责读页面 / 按指令勾素材、点追投并填数（绝不点提交）；'
                            '监控、记录、搜索、队列、日志、设置都在这里',
                 font=(m.F_UI, 8), fg=m.MUTED, bg=m.BG, justify='left', wraplength=820).pack(anchor='w', pady=(2, 0))
        right = tk.Frame(head, bg=m.BG)
        right.pack(side='right', anchor='n')
        tk.Label(right, text='目标浏览器', font=(m.F_UI, 9), fg=m.MUTED, bg=m.BG).pack(side='left')
        self.brow_var = tk.StringVar()
        self.brow_cb = ttk.Combobox(right, textvariable=self.brow_var, state='readonly', width=42, font=(m.F_UI, 9))
        self.brow_cb.pack(side='left', padx=(6, 0))
        self.brow_cb.bind('<<ComboboxSelected>>', self._on_brow)

        # 底部状态栏（先占住，避免被内容挤出）
        bar = tk.Frame(self, bg=m.BG)
        bar.pack(side='bottom', fill='x', padx=18, pady=(0, 10))
        self.status_l = tk.Label(bar, text='就绪', font=(m.F_UI, 9), fg=m.MUTED, bg=m.BG, anchor='w')
        self.status_l.pack(side='left', fill='x', expand=True)
        m._mini_btn(bar, '关闭', self.close).pack(side='right')

        style = ttk.Style()
        try:
            style.configure('Asst.TNotebook.Tab', padding=[12, 6], font=(m.F_UI, 10))
        except Exception:
            pass
        self.nb = ttk.Notebook(self, style='Asst.TNotebook')
        self.nb.pack(fill='both', expand=True, padx=14, pady=(4, 8))
        self._build_monitor_tab()
        self._build_records_tab()
        self._build_search_tab()
        self._build_queue_tab()
        self._build_logs_tab()
        self._build_settings_tab()

        self._style_tree(self.tree_mon)
        self._style_tree(self.tree_rec)
        self._style_tree(self.tree_search)
        self._style_tree(self.tree_queue)
        self._style_tree(self.tree_logs)

    def _style_tree(self, tree):
        m = self.m
        try:
            tree.tag_configure('dead', background='#FDECEC', foreground='#C62B31')
            tree.tag_configure('slow', background='#FFF4E0', foreground='#B45309')
            tree.tag_configure('normal', background='#E8F7EF', foreground='#1F7A4D')
            tree.tag_configure('pending', background='#EDF4FF', foreground='#2B4C7E')
            tree.tag_configure('gray', background='#F4F6F9', foreground='#6B7787')
            tree.tag_configure('prot', background='#FFF7E0', foreground='#7A4B00')
            tree.tag_configure('fail', background='#FDECEC', foreground='#C62B31')
            tree.tag_configure('ok', background='#E8F7EF', foreground='#1F7A4D')
        except Exception:
            pass

    @staticmethod
    def _tree(parent, cols, heads, widths, stretch_col=None, height=14):
        tf = tk.Frame(parent, bg='#FFFFFF')
        tf.pack(fill='both', expand=True, padx=10, pady=(0, 8))
        tree = ttk.Treeview(tf, columns=cols, show='headings', selectmode='browse', height=height)
        for c, h, w in zip(cols, heads, widths):
            tree.heading(c, text=h)
            tree.column(c, width=w, minwidth=40, anchor=('w' if c in ('name', 'acct', 'note', 'detail', 'task', 'mids') else 'center'),
                        stretch=(c == stretch_col))
        sb = ttk.Scrollbar(tf, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        tree.pack(side='left', fill='both', expand=True)
        return tree

    def _build_monitor_tab(self):
        m = self.m
        f = tk.Frame(self.nb, bg=m.SURFACE)
        self.nb.add(f, text=' 计划监控 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=10, pady=(10, 4))
        self.mon_cards = {}
        for key, label in (('all', '全部'), ('dead', '停流'), ('slow', '变慢'), ('pending', '观察中'),
                           ('normal', '正常'), ('budget', '预算跑完/暂停/结束'), ('gone', '已暂停·消失'), ('other', '已忽略/已重建')):
            lb = tk.Label(top, text=label, font=(m.F_UI, 9, 'bold'), fg=m.TEXT, bg=m.SURFACE2, padx=10, pady=4, cursor='hand2')
            lb.pack(side='left', padx=(0, 6))
            lb.bind('<Button-1>', lambda e, k=key: self.set_mon_filter(k))
            self.mon_cards[key] = lb
        tk.Label(top, text='点状态卡筛选；双击行可标注动作', font=(m.F_UI, 8), fg=m.DIM, bg=m.SURFACE).pack(side='left', padx=(6, 0))
        btns = tk.Frame(f, bg=m.SURFACE)
        btns.pack(fill='x', padx=10, pady=(2, 6))
        m._mini_btn(btns, '立即采样', self.act_sample, primary=True).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '重建并加入追投队列', self.act_rebuild).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '标注动作', self.act_mark).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '忽略 / 恢复', self.act_mute).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '标记待删 / 取消', self.act_delplan).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '导出 CSV', self.act_export_csv).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '清空监控', self.act_clear_mon, danger=True).pack(side='left')
        cols = ('st', 'name', 'acct', 'speed', 'peak', 'delta', 'budget', 'bid', 'roi', 'remain', 'note')
        heads = ('状态', '计划名称', '账户', '流速 元/时', '峰速 元/时', '近N分涨', '预算', '出价', 'ROI', '剩余', '备注 / 动作后效果')
        widths = (58, 154, 72, 98, 98, 78, 52, 50, 50, 100, 324)
        self.tree_mon = self._tree(f, cols, heads, widths, stretch_col='note', height=15)
        self.tree_mon.bind('<Double-1>', lambda e: self.act_mark())
        self.mon_tip = tk.Label(f, text='', font=(m.F_UI, 8), fg=m.DIM, bg=m.SURFACE, anchor='w')
        self.mon_tip.pack(fill='x', padx=10, pady=(0, 4))

    def _build_records_tab(self):
        m = self.m
        f = tk.Frame(self.nb, bg=m.SURFACE)
        self.nb.add(f, text=' 任务记录 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=10, pady=(10, 4))
        tk.Label(top, text='搜索', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left')
        self.rec_kw = tk.StringVar()
        ent = tk.Entry(top, textvariable=self.rec_kw, font=(m.F_UI, 9), width=22, bg='#FFFFFF', fg=m.TEXT, relief='flat', highlightthickness=1, highlightbackground=m.LINE, highlightcolor=m.ACCENT)
        ent.pack(side='left', padx=(6, 10), ipady=3)
        self.rec_kw.trace_add('write', lambda *a: self.refresh_records())
        m._mini_btn(top, '采集当前页', self.act_scan, primary=True).pack(side='left', padx=(0, 6))
        m._mini_btn(top, '读取缺失素材ID', lambda: request_materials(self.app, self.m)).pack(side='left', padx=(0, 6))
        m._mini_btn(top, '读取选中素材ID', self.act_read_sel).pack(side='left', padx=(0, 6))
        m._mini_btn(top, '按素材ID勾选素材（页面）', self.act_check_mats).pack(side='left', padx=(0, 6))
        btns = tk.Frame(f, bg=m.SURFACE)
        btns.pack(fill='x', padx=10, pady=(0, 6))
        tk.Label(btns, text='选中记录 → 加入追投队列：', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left', padx=(0, 4))
        m._mini_btn(btns, '控成本·ROI', lambda: self.act_add_queue('cost', 'roi')).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '控成本·出价', lambda: self.act_add_queue('cost', 'bid')).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '放量追投', lambda: self.act_add_queue('volume', '')).pack(side='left', padx=(0, 10))
        m._mini_btn(btns, '保护 / 解除', self.act_protect).pack(side='left', padx=(0, 6))
        m._mini_btn(btns, '删除记录', self.act_del_record, danger=True).pack(side='left')
        cols = ('acct', 'name', 'pid', 'mats', 'budget', 'bid', 'roi', 'roi1h', 'status', 'prot')
        heads = ('账户', '任务名称', '计划ID', '素材数/素材ID', '预算', '出价', 'ROI', '1hROI', '状态', '保护')
        widths = (92, 186, 116, 224, 58, 52, 52, 62, 78, 62)
        self.tree_rec = self._tree(f, cols, heads, widths, stretch_col='mats', height=15)

    def _build_search_tab(self):
        m = self.m
        f = tk.Frame(self.nb, bg=m.SURFACE)
        self.nb.add(f, text=' 素材搜索 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=10, pady=(10, 4))
        tk.Label(top, text='素材ID（多个可用空格 / 逗号 / 换行分隔）', font=(m.F_UI, 9, 'bold'), fg=m.TEXT, bg=m.SURFACE).pack(anchor='w')
        self.search_txt = tk.Text(f, height=4, font=(m.F_UI, 9), bg=m.SURFACE2, fg=m.TEXT, relief='flat', wrap='word')
        self.search_txt.pack(fill='x', padx=10, pady=(4, 6))
        row = tk.Frame(f, bg=m.SURFACE)
        row.pack(fill='x', padx=10, pady=(0, 6))
        self.search_all = tk.BooleanVar(value=False)
        tk.Checkbutton(row, text='交集（任务必须同时包含全部素材ID）', variable=self.search_all, font=(m.F_UI, 9),
                       fg=m.MUTED, bg=m.SURFACE, activebackground=m.SURFACE, selectcolor=m.SURFACE,
                       highlightthickness=0, bd=0).pack(side='left')
        m._mini_btn(row, '搜索', self.act_search, primary=True).pack(side='left', padx=(10, 6))
        m._mini_btn(row, '清空', lambda: (self.search_txt.delete('1.0', 'end'), self.refresh_search())).pack(side='left')
        self.search_info = tk.Label(row, text='', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE)
        self.search_info.pack(side='left', padx=(10, 0))
        cols = ('mids', 'name', 'acct', 'budget', 'roi', 'bid', 'pid')
        heads = ('命中素材ID', '任务名称', '账户', '预算', 'ROI目标', '出价', '计划ID')
        widths = (230, 250, 130, 66, 64, 60, 140)
        self.tree_search = self._tree(f, cols, heads, widths, stretch_col='name', height=14)

    def _build_queue_tab(self):
        m = self.m
        f = tk.Frame(self.nb, bg=m.SURFACE)
        self.nb.add(f, text=' 追投队列 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=10, pady=(10, 6))
        m._mini_btn(top, '执行选中（页面勾素材 → 点追投 → 填数）', self.act_queue_run, primary=True).pack(side='left', padx=(0, 6))
        m._mini_btn(top, '删除选中', self.act_queue_del).pack(side='left', padx=(0, 6))
        m._mini_btn(top, '清空已完成/失败', self.act_queue_clear).pack(side='left', padx=(0, 10))
        tk.Label(f, text='执行前请确认目标浏览器停在要追投的「素材列表页」（页面上有可勾选的素材行和“追投”按钮）；执行时自动勾素材 → 点追投 → 填数，绝不点提交。',
                 font=(m.F_UI, 8), fg=m.DIM, bg=m.SURFACE, anchor='w').pack(fill='x', padx=10, pady=(0, 4))
        cols = ('st', 'acct', 'name', 'mode', 'vals', 'task', 'time', 'note')
        heads = ('状态', '账户', '来源任务', '方式', '填写数值', '新任务名', '时间', '结果说明')
        widths = (82, 64, 138, 102, 166, 118, 118, 328)
        self.tree_queue = self._tree(f, cols, heads, widths, stretch_col='note', height=15)

    def _build_logs_tab(self):
        m = self.m
        f = tk.Frame(self.nb, bg=m.SURFACE)
        self.nb.add(f, text=' 运行日志 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=10, pady=(10, 6))
        m._mini_btn(top, '清空日志', self.act_clear_logs).pack(side='left')
        tk.Label(top, text='只记录本机操作，不上传任何数据', font=(m.F_UI, 8), fg=m.DIM, bg=m.SURFACE).pack(side='left', padx=(10, 0))
        cols = ('t', 'lv', 'title', 'detail')
        heads = ('时间', '级别', '操作', '说明')
        widths = (110, 52, 200, 560)
        self.tree_logs = self._tree(f, cols, heads, widths, stretch_col='detail', height=16)

    def _build_settings_tab(self):
        m = self.m
        f = tk.Frame(self.nb, bg=m.SURFACE)
        self.nb.add(f, text=' 设置 ')
        tk.Label(f, text='计划监控（流速监控）规则', font=(m.F_UI, 11, 'bold'), fg=m.TEXT, bg=m.SURFACE).pack(anchor='w', padx=10, pady=(10, 2))
        tk.Label(f, text='只读当前「追投任务列表 / 追投计划列表」页已显示的消耗列（后台读取，不切标签、不刷新网页、不点按钮、不发请求）；'
                         '每 5 分钟（默认 300 秒）先采样 → 采样完成后再刷新调控页；列表里消失的计划自动记为「已暂停·消失」不再监控。改完点「保存设置」立即生效。',
                 font=(m.F_UI, 8), fg=m.MUTED, bg=m.SURFACE, justify='left', wraplength=1150).pack(anchor='w', padx=10)
        grid = tk.Frame(f, bg=m.SURFACE)
        grid.pack(anchor='w', padx=10, pady=(8, 4))
        self.set_vars = {}
        fields = [
            ('intervalSec', '采样/刷新联动间隔（秒，默认300=5分钟）'), ('windowMin', '统计窗口（分钟，2~30）'),
            ('slowRatio', '变慢阈值：当前流速低于自身峰速的比例（0.05~0.95）'), ('deadMin', '停流判定：近多少分钟消耗没涨（3~60）'),
            ('graceMin', '新计划宽限（分钟，0~180）'), ('keepMin', '每计划采样数据保留（分钟，30~720）'),
            ('cooldownMin', '告警冷却（分钟，0~720）'), ('recoverRatio', '恢复比例：异常后回到峰速的多少算恢复（0.1~1）'),
            ('minPeak', '低量门槛：峰速低于此值（元/时）只判停流不判变慢（0~500）'),
        ]
        for idx, (key, label) in enumerate(fields):
            half = 5
            r = idx if idx < half else idx - half
            cb = 0 if idx < half else 2
            tk.Label(grid, text=label, font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE).grid(row=r, column=cb, sticky='w', pady=2, padx=(0 if cb == 0 else 18, 0))
            var = tk.StringVar()
            tk.Entry(grid, textvariable=var, font=(m.F_UI, 9), width=10, bg=m.SURFACE2, fg=m.TEXT, relief='flat').grid(row=r, column=cb + 1, sticky='w', padx=(8, 0), ipady=2)
            self.set_vars[key] = var
        chk = tk.Frame(f, bg=m.SURFACE)
        chk.pack(anchor='w', padx=10, pady=(4, 4))
        self.sv_enabled = tk.BooleanVar(value=True)
        self.sv_autoread = tk.BooleanVar(value=True)
        self.sv_uncheck = tk.BooleanVar(value=True)
        for var, text in ((self.sv_enabled, '启用计划监控（按采样间隔自动采样目标浏览器当前千川列表页）'),
                          (self.sv_autoread, '采集当前页后自动逐行悬停素材列读取素材ID'),
                          (self.sv_uncheck, '按素材ID勾选素材时取消非目标已勾选素材')):
            tk.Checkbutton(chk, text=text, variable=var, font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE,
                           activebackground=m.SURFACE, selectcolor=m.SURFACE, highlightthickness=0, bd=0).pack(anchor='w', pady=1)
        row = tk.Frame(f, bg=m.SURFACE)
        row.pack(anchor='w', padx=10, pady=(4, 4))
        tk.Label(row, text='追投新任务名模板（可用 {plan} {date} {time} {mode}；默认 {plan} = 与来源任务同名）',
                 font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE).pack(side='left')
        self.sv_tpl = tk.StringVar(value='{plan}')
        tk.Entry(row, textvariable=self.sv_tpl, font=(m.F_UI, 9), width=26, bg=m.SURFACE2, fg=m.TEXT, relief='flat').pack(side='left', padx=(8, 0), ipady=2)
        brow = tk.Frame(f, bg=m.SURFACE)
        brow.pack(anchor='w', padx=10, pady=(8, 4))
        m._mini_btn(brow, '保存设置', self.act_save_settings, primary=True).pack(side='left')
        tk.Label(f, text='说明：① 监控状态 停流 / 变慢 / 观察中 / 正常 / 预算跑完 / 已暂停 / 审核中 / 已结束 全部显示在「计划监控」页；\n'
                         '② 采样时自动比对上一轮的出价 / ROI / 预算，变了就记一条动作标注并显示在备注里，之后看消耗有没有重新起来；\n'
                         '③ 「重建并加入追投队列」只入队，执行追投时也绝不点提交；④ 数据保存在本软件 last_state.json，不再存在浏览器扩展里。',
                 font=(m.F_UI, 8), fg=m.MUTED, bg=m.SURFACE, justify='left', wraplength=1150).pack(anchor='w', padx=10, pady=(6, 0))



    # ── 刷新界面 ──
    def set_status(self, text, warn=False):
        try:
            self.status_l.configure(text=str(text or '')[:220], fg=(self.m.ACCENT_D if warn else '#2F6F4F'))
        except Exception:
            pass

    def refresh_all(self):
        self.refresh_browsers()
        self.fill_settings()
        self.refresh_monitor()
        self.refresh_records()
        self.refresh_search()
        self.refresh_queue()
        self.refresh_logs()

    def refresh_browsers(self):
        m = self.m
        try:
            bs = browsers(m)
            self._bids = [b['bid'] for b in bs]
            vals = ['%s · %s · %s%s' % (b['label'], b['profile'], '在线' if b['online'] else '离线',
                                         (' · 扩展 ' + b['ext']) if b['ext'] else '') for b in bs]
            self.brow_cb['values'] = vals
            cur = pick_browser(m)
            if cur in self._bids:
                self.brow_cb.current(self._bids.index(cur))
            elif vals:
                self.brow_cb.current(0)
            else:
                self.brow_var.set('（没有已保存的直播间浏览器）')
        except Exception:
            pass

    def _on_brow(self, _e=None):
        idx = self.brow_cb.current()
        bids = getattr(self, '_bids', [])
        if not (0 <= idx < len(bids)):
            return
        bid = bids[idx]
        with self.m.lock:
            st = _st(self.m)
            st['settings']['target_browser_id'] = bid
        try:
            self.m.save_snapshot()
        except Exception:
            pass
        self.set_status('目标浏览器已切换（计划监控自动采样 / 采集 / 执行都用这个浏览器）')
        self.refresh_monitor()

    def refresh_monitor(self):
        m = self.m
        try:
            now = _now_ms()
            with m.lock:
                st = _st(m)
                cfg = mon_config(st['settings']['monitor'])
                plans = list(st['monitor']['plans'].values())
                last_sample = int(st.get('lastSampleAt') or 0)
                last_err = st.get('lastSampleErr') or ''
                enabled = bool(cfg.get('enabled', True))
            groups = {}
            counts = {'all': len(plans), 'dead': 0, 'slow': 0, 'pending': 0, 'normal': 0, 'budget': 0, 'gone': 0, 'other': 0}
            for p in plans:
                if p.get('muted') or p.get('replacedBy'):
                    g = 'other'
                elif p.get('gone'):
                    g = 'gone'
                else:
                    s = p.get('st') or 'pending'
                    g = s if s in ('dead', 'slow', 'pending', 'normal') else 'budget'
                groups[p.get('k')] = g
                counts[g] = counts.get(g, 0) + 1
            labels = {'all': '全部', 'dead': '停流', 'slow': '变慢', 'pending': '观察中', 'normal': '正常',
                      'budget': '预算跑完/暂停/结束', 'gone': '已暂停·消失', 'other': '已忽略/已重建'}
            for k, lb in self.mon_cards.items():
                cur = (self.mon_filter == k)
                lb.configure(text='%s %d' % (labels.get(k, k), counts.get(k, 0)),
                             bg=(m.ACCENT if cur else m.SURFACE2), fg=('#FFFFFF' if cur else m.TEXT))
            flt = self.mon_filter or 'all'
            rows = []
            for p in plans:
                if flt == 'all':
                    pass
                elif flt == 'other':
                    if groups.get(p.get('k')) != 'other':
                        continue
                elif groups.get(p.get('k')) != flt:
                    continue
                rows.append(p)
            def _rk(p):
                if p.get('muted') or p.get('replacedBy'):
                    return 9
                if p.get('gone'):
                    return 8
                return mon_rank(p.get('st'))
            rows.sort(key=lambda p: (_rk(p), -(p.get('goneAt') if p.get('gone') else (p.get('lastAt') or 0))))
            tree = self.tree_mon
            sel = tree.selection()
            keep = sel[0] if sel else None
            tree.delete(*tree.get_children())
            self._mon_map = {}
            for i, p in enumerate(rows):
                iid = 'm%d' % i
                self._mon_map[iid] = p.get('k')
                note = p.get('note') or ''
                marks = p.get('marks') or []
                if marks:
                    latest = marks[-1]
                    oc = mon_mark_outcome(p.get('pts') or [], latest, cfg, now)
                    note = (note + ' ｜ 最近动作：' + latest.get('text', '') + ' → ' + oc.get('text', ''))[:300]
                prefix = ''
                if p.get('muted'):
                    prefix += '【已忽略】'
                if p.get('replacedBy'):
                    prefix += '【已重建→新计划】'
                elif p.get('rebuiltAt'):
                    prefix += '【已标记重建】'
                if p.get('gone'):
                    prefix += '【已消失·已暂停】'
                if p.get('delPlan'):
                    prefix += '【待删】'
                roi_v = p.get('lastRoi') if p.get('lastRoi') is not None else p.get('lastRoi1h')
                rm = monitorRemainMin(_numf(p.get('budget'), 0), _numf(p.get('lastCost'), 0), _numf(p.get('speed'), 0))
                vals = (
                    ('已暂停(消失)' if p.get('gone') else mon_status_label(p.get('st'))),
                    p.get('name') or p.get('id') or '',
                    p.get('accountName') or '',
                    mon_speed_text(p.get('speed')),
                    mon_speed_text(p.get('peak')),
                    ('%.2f' % _numf(p.get('lastDelta'), 0)),
                    ('%g' % _numf(p.get('budget'), 0)) if _numf(p.get('budget'), 0) > 0 else '-',
                    ('%g' % p['lastBid']) if p.get('lastBid') is not None else '-',
                    ('%g' % roi_v) if roi_v is not None else '-',
                    monitorDurationText(rm) if rm is not None else '-',
                    prefix + note,
                )
                g = groups.get(p.get('k')) or 'pending'
                tag = g if g in ('dead', 'slow', 'pending', 'normal') else 'gray'
                tree.insert('', 'end', iid=iid, values=vals, tags=(tag,))
            if keep and keep in self._mon_map:
                try:
                    tree.selection_set(keep)
                except Exception:
                    pass
            tip = ('监控%s · 每 %d 秒联动：后台先采样→采样完成后刷新调控页 · 统计窗口 %d 分钟 · 变慢线 峰速×%d%% · 停流 %d 分钟没涨 · 峰速门槛 %g 元/时'
                   % ('已启用' if enabled else '已关闭', cfg['intervalSec'], cfg['windowMin'],
                      _js_round(cfg['slowRatio'] * 100), cfg['deadMin'], cfg['minPeak']))
            if last_sample:
                tip += ' · 上次采样 ' + _fmt_time(last_sample)
            if last_err:
                tip += ' · 上次采样失败：' + last_err[:60]
            self.mon_tip.configure(text=tip)
        except Exception:
            try:
                self.m.write_crash_log('assistant refresh_monitor:\n' + traceback.format_exc())
            except Exception:
                pass

    def set_mon_filter(self, key):
        self.mon_filter = key
        self.refresh_monitor()

    def refresh_records(self):
        m = self.m
        try:
            kw = str(self.rec_kw.get() or '').strip().lower()
            with m.lock:
                st = _st(m)
                recs = [dict(st['records'][rid]) for rid in reversed(st['order']) if rid in st['records']]
            tree = self.tree_rec
            sel = tree.selection()
            keep = sel[0] if sel else None
            tree.delete(*tree.get_children())
            for rec in recs:
                mats = rec.get('materialIds') or []
                hay = ' '.join([str(rec.get('name') or ''), str(rec.get('planId') or ''), str(rec.get('accountName') or ''),
                                ' '.join(mats)]).lower()
                if kw and kw not in hay:
                    continue
                f = rec.get('fields') or {}
                if mats:
                    mtxt = '%d 个：%s' % (len(mats), '，'.join(mats[:2]) + ('…' if len(mats) > 2 else ''))
                elif rec.get('materialCount'):
                    mtxt = '%d 个（未读到素材ID，可点「读取素材ID」）' % rec.get('materialCount')
                else:
                    mtxt = '-'
                vals = (rec.get('accountName') or '', rec.get('name') or '', rec.get('planId') or '-', mtxt,
                        clean_number(f.get('budget')) or '-', clean_number(f.get('bid')) or '-',
                        clean_number(f.get('roi')) or '-', clean_number(f.get('roi1h')) or '-',
                        str(f.get('status') or '-')[:12], '已保护' if rec.get('protected') else '—')
                tag = ('prot',) if rec.get('protected') else ()
                rid = str(rec.get('id'))
                if rid in tree.get_children():
                    rid = rid + ' '
                tree.insert('', 'end', iid=rid, values=vals, tags=tag)
            if keep and tree.exists(keep):
                try:
                    tree.selection_set(keep)
                except Exception:
                    pass
        except Exception:
            try:
                self.m.write_crash_log('assistant refresh_records:\n' + traceback.format_exc())
            except Exception:
                pass

    def _sel_rec_id(self):
        sel = self.tree_rec.selection()
        if not sel:
            return None
        rid = str(sel[0])
        with self.m.lock:
            st = _st(self.m)
            if rid in st['records']:
                return rid
            if rid.rstrip() in st['records']:
                return rid.rstrip()
        return None

    def refresh_search(self):
        try:
            txt = self.search_txt.get('1.0', 'end')
            ids = [x for x in re.split(r'[\s,，;；]+', txt or '') if x.strip()]
            tree = self.tree_search
            tree.delete(*tree.get_children())
            if not ids:
                self.search_info.configure(text='')
                return
            with self.m.lock:
                st = _st(self.m)
                res = search_records(st, ids, 'all' if self.search_all.get() else 'any')
            for i, item in enumerate(res):
                rec = item['record']
                f = rec.get('fields') or {}
                vals = ('，'.join(item['matched'])[:120], rec.get('name') or '', rec.get('accountName') or '',
                        clean_number(f.get('budget')) or '-', clean_number(f.get('roi')) or clean_number(f.get('roi1h')) or '-',
                        clean_number(f.get('bid')) or '-', rec.get('planId') or '-')
                tree.insert('', 'end', iid='s%d' % i, values=vals)
            self.search_info.configure(text='命中 %d 条任务（输入 %d 个素材ID，%s）' % (
                len(res), len(ids), '交集' if self.search_all.get() else '任一命中'))
        except Exception:
            pass

    def act_search(self):
        self.refresh_search()

    def refresh_queue(self):
        try:
            with self.m.lock:
                st = _st(self.m)
                qs = [dict(q) for q in st['queue']]
            tree = self.tree_queue
            sel = tree.selection()
            keep = sel[0] if sel else None
            tree.delete(*tree.get_children())
            st_label = {'pending': '待执行', 'filling': '执行中…', 'filled': '已填写', 'failed': '失败'}
            for q in reversed(qs):
                qid = str(q.get('qid'))
                mode = q.get('mode') or 'cost'
                if mode == 'volume':
                    mtxt = '放量追投'
                else:
                    mtxt = '控成本·' + ('ROI' if q.get('optimize') == 'roi' else '出价') if False else ('控成本ROI' if q.get('optimize') == 'roi' else '控成本出价')
                v = q.get('values') or {}
                vb = []
                if v.get('budget'):
                    vb.append('预算 %s' % v.get('budget'))
                if mode == 'volume':
                    if v.get('duration'):
                        vb.append('时长 %s' % v.get('duration'))
                elif q.get('optimize') == 'roi':
                    if v.get('roi') or v.get('roi1h'):
                        vb.append('ROI %s' % (v.get('roi') or v.get('roi1h')))
                else:
                    if v.get('bid'):
                        vb.append('出价 %s' % v.get('bid'))
                s = q.get('status') or 'pending'
                tag = {'filled': 'ok', 'failed': 'fail', 'filling': 'pending'}.get(s, 'gray')
                vals = (st_label.get(s, s) + ('*' if s == 'filled' else ''), q.get('accountName') or '', q.get('name') or '', mtxt, ' · '.join(vb) or '-',
                        q.get('taskName') or '', _fmt_time(q.get('updatedAt') or q.get('createdAt'), True), q.get('note') or '')
                tree.insert('', 'end', iid=qid, values=vals, tags=(tag,))
            if keep and tree.exists(keep):
                try:
                    tree.selection_set(keep)
                except Exception:
                    pass
        except Exception:
            pass

    def refresh_logs(self):
        try:
            with self.m.lock:
                st = _st(self.m)
                logs = [dict(x) for x in st['logs'][:300]]
            tree = self.tree_logs
            tree.delete(*tree.get_children())
            lv_map = {'ok': '成功', 'info': '信息', 'warn': '提醒', 'error': '错误'}
            for i, x in enumerate(logs):
                lv = x.get('lv') or 'info'
                tag = {'ok': 'ok', 'warn': 'slow', 'error': 'dead'}.get(lv, '')
                tree.insert('', 'end', iid='l%d' % i, values=(_fmt_time(x.get('t')), lv_map.get(lv, lv),
                                                              x.get('title') or '', x.get('detail') or ''), tags=((tag,) if tag else ()))
        except Exception:
            pass

    # ── 计划监控动作 ──
    def _sel_plan(self):
        sel = self.tree_mon.selection()
        key = self._mon_map.get(sel[0]) if sel else None
        if not key:
            self.set_status('先在「计划监控」里选中一条计划', warn=True)
            return None
        with self.m.lock:
            p = _st(self.m)['monitor']['plans'].get(key)
        if p is None:
            self.set_status('这条计划已不在监控列表里，请重新采样', warn=True)
            return None
        return p

    def act_sample(self):
        request_monitor_sample(self.app, self.m, manual=True)

    def act_mark(self):
        p = self._sel_plan()
        if not p:
            return
        dlg = MarkDialog(self, self.m, p.get('name') or p.get('id') or '')
        self.wait_window(dlg)
        if not dlg.result:
            return
        now = _now_ms()
        with self.m.lock:
            p2 = _st(self.m)['monitor']['plans'].get(p.get('k'))
            if p2 is None:
                return
            _push_mark(p2, {'t': now, 'auto': False, 'type': dlg.result['type'], 'label': dlg.result['label'],
                            'note': dlg.result['note'], 'text': dlg.result['text']})
            name = p2.get('name') or ''
        _log(self.m, 'info', '标注动作 · %s' % name, dlg.result['text'])
        self.m.save_snapshot()
        self.refresh_monitor()
        self.refresh_logs()
        self.set_status('已标注动作：%s（%s）→ 之后看消耗有没有重新起来' % (name[:20], dlg.result['text']))

    def act_mute(self):
        p = self._sel_plan()
        if not p:
            return
        with self.m.lock:
            p2 = _st(self.m)['monitor']['plans'].get(p.get('k'))
            if p2 is None:
                return
            p2['muted'] = not bool(p2.get('muted'))
            muted = p2['muted']; name = p2.get('name') or ''
        _log(self.m, 'info', ('忽略计划 · ' if muted else '恢复计划 · ') + name, '忽略后不再对该计划发异常提醒，仍继续采样显示')
        self.m.save_snapshot()
        self.refresh_monitor()
        self.refresh_logs()
        self.set_status(('已忽略：' if muted else '已恢复：') + name[:24])

    def act_delplan(self):
        p = self._sel_plan()
        if not p:
            return
        with self.m.lock:
            p2 = _st(self.m)['monitor']['plans'].get(p.get('k'))
            if p2 is None:
                return
            p2['delPlan'] = not bool(p2.get('delPlan'))
            on = p2['delPlan']; name = p2.get('name') or ''
        _log(self.m, 'info', ('标记待删计划 · ' if on else '取消待删标记 · ') + name)
        self.m.save_snapshot()
        self.refresh_monitor()
        self.refresh_logs()
        self.set_status(('已标记为待删计划：' if on else '已取消待删标记：') + name[:24])

    def act_rebuild(self):
        p = self._sel_plan()
        if not p:
            return
        with self.m.lock:
            st = _st(self.m)
            rid = p.get('recId') or _find_record_id(st, p.get('name') or '', p.get('accountKey') or '', p.get('browserId') or '')
            rec = st['records'].get(rid) if rid else None
        if rec is None:
            messagebox.showinfo('还没有对应的任务记录', '这条计划还没有对应的任务记录。\n\n请先在追投任务列表页点「任务记录 → 采集当前页」采集后再重建。', parent=self)
            return
        q = request_add_queue(self.app, self.m, rid, 'cost', 'auto')
        if q is not None:
            now = _now_ms()
            with self.m.lock:
                p2 = _st(self.m)['monitor']['plans'].get(p.get('k'))
                if p2 is not None:
                    p2['rebuiltAt'] = now
                    _push_mark(p2, {'t': now, 'auto': False, 'type': 'rebuild', 'label': '重建计划',
                                    'text': '重建计划 → 已加入追投队列（控成本·%s）' % ('ROI' if q.get('optimize') == 'roi' else '出价')})
            self.m.save_snapshot()
            self.refresh_monitor()
            _log(self.m, 'info', '重建并加入追投队列 · %s' % (p.get('name') or ''), '只入队、不自动提交；到「追投队列」页执行（页面勾素材 → 点追投 → 填数）')
            self.set_status('已重建并加入追投队列：%s（到「追投队列」页执行）' % (p.get('name') or '')[:24])

    def act_clear_mon(self):
        if not messagebox.askyesno('清空监控', '清空「计划监控」里的全部计划与采样数据？\n（不影响任务记录与追投队列）', parent=self):
            return
        with self.m.lock:
            st = _st(self.m)
            st['monitor'] = {'plans': {}, 'byAcc': {}}
        _log(self.m, 'info', '清空计划监控', '已清空全部监控计划与采样数据')
        self.m.save_snapshot()
        self.refresh_monitor()
        self.refresh_logs()

    def act_export_csv(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension='.csv',
                                           initialfile='计划流速监控_%s.csv' % datetime.now().strftime('%Y%m%d_%H%M'),
                                           filetypes=[('CSV 文件', '*.csv')])
        if not path:
            return
        try:
            with self.m.lock:
                st = _st(self.m)
                n = export_monitor_csv(export_state(st) or st, path)
            self.set_status('已导出 %d 条计划到：%s' % (n, os.path.basename(path)))
        except Exception as e:
            self.set_status('导出失败：' + str(e)[:100], warn=True)

    # ── 任务记录动作 ──
    def act_scan(self):
        request_scan_page(self.app, self.m, manual=True)

    def act_read_sel(self):
        rid = self._sel_rec_id()
        if not rid:
            self.set_status('先在「任务记录」里选中一条记录', warn=True)
            return
        request_materials(self.app, self.m, rec_ids=[rid])

    def act_check_mats(self):
        rid = self._sel_rec_id()
        if not rid:
            self.set_status('先在「任务记录」里选中一条记录', warn=True)
            return
        request_check_materials(self.app, self.m, rid)

    def act_add_queue(self, mode, optimize):
        rid = self._sel_rec_id()
        if not rid:
            self.set_status('先在「任务记录」里选中一条记录', warn=True)
            return
        request_add_queue(self.app, self.m, rid, mode, optimize)

    def act_protect(self):
        rid = self._sel_rec_id()
        if not rid:
            self.set_status('先在「任务记录」里选中一条记录', warn=True)
            return
        with self.m.lock:
            rec = _st(self.m)['records'].get(rid)
            if rec is None:
                return
            rec['protected'] = not bool(rec.get('protected'))
            on = rec['protected']; name = rec.get('name') or ''
        _log(self.m, 'info', ('开启保护 · ' if on else '解除保护 · ') + name)
        self.m.save_snapshot()
        self.refresh_records()
        self.refresh_logs()

    def act_del_record(self):
        rid = self._sel_rec_id()
        if not rid:
            self.set_status('先在「任务记录」里选中一条记录', warn=True)
            return
        with self.m.lock:
            rec = _st(self.m)['records'].get(rid)
            if rec is None:
                return
            if rec.get('protected'):
                name = rec.get('name') or ''
                messagebox.showinfo('已保护', '「%s」已开启保护，需先解除保护再删除。' % name[:30], parent=self)
                return
            name = rec.get('name') or ''
        if not messagebox.askyesno('删除记录', '删除任务记录「%s」？（已生成的追投队列项不受影响）' % name[:40], parent=self):
            return
        with self.m.lock:
            st = _st(self.m)
            st['records'].pop(rid, None)
            st['order'] = [x for x in st['order'] if x != rid]
        _log(self.m, 'info', '删除任务记录 · ' + name)
        self.m.save_snapshot()
        self.refresh_records()
        self.refresh_logs()

    # ── 追投队列动作 ──
    def act_queue_run(self):
        sel = self.tree_queue.selection()
        if not sel:
            self.set_status('先在「追投队列」里选中一条', warn=True)
            return
        request_queue_run(self.app, self.m, str(sel[0]))

    def act_queue_del(self):
        sel = self.tree_queue.selection()
        if not sel:
            return
        qid = str(sel[0])
        with self.m.lock:
            st = _st(self.m)
            st['queue'] = [q for q in st['queue'] if str(q.get('qid')) != qid]
        self.m.save_snapshot()
        self.refresh_queue()

    def act_queue_clear(self):
        with self.m.lock:
            st = _st(self.m)
            st['queue'] = [q for q in st['queue'] if q.get('status') not in ('filled', 'failed')]
        self.m.save_snapshot()
        self.refresh_queue()

    def act_clear_logs(self):
        with self.m.lock:
            _st(self.m)['logs'] = []
        self.m.save_snapshot()
        self.refresh_logs()

    # ── 设置 ──
    def fill_settings(self):
        try:
            with self.m.lock:
                st = _st(self.m)
                cfg = mon_config(st['settings']['monitor'])
                for k in self.set_vars:
                    self.set_vars[k].set(str(cfg.get(k, '')))
                self.sv_enabled.set(bool(cfg.get('enabled', True)))
                self.sv_autoread.set(bool(st['settings'].get('autoReadMaterials', True)))
                self.sv_uncheck.set(bool(st['settings'].get('uncheckExtra', True)))
                self.sv_tpl.set(str(st['settings'].get('taskNameTemplate') or '{plan}'))
        except Exception:
            pass

    def act_save_settings(self):
        raw = {}
        for k, var in self.set_vars.items():
            try:
                raw[k] = float(str(var.get()).strip())
            except ValueError:
                self.set_status('「%s」请输入数字' % k, warn=True)
                return
        raw['enabled'] = bool(self.sv_enabled.get())
        cfg = mon_config(raw)
        with self.m.lock:
            st = _st(self.m)
            st['settings']['monitor'] = cfg
            st['settings']['autoReadMaterials'] = bool(self.sv_autoread.get())
            st['settings']['uncheckExtra'] = bool(self.sv_uncheck.get())
            st['settings']['taskNameTemplate'] = str(self.sv_tpl.get() or '{plan}').strip()[:80] or '{plan}'
        _log(self.m, 'info', '保存追投助手设置', '采样间隔 %ds · 窗口 %d 分 · 变慢线 %d%% · 停流 %d 分 · 峰速门槛 %g' % (
            cfg['intervalSec'], cfg['windowMin'], _js_round(cfg['slowRatio'] * 100), cfg['deadMin'], cfg['minPeak']))
        self.m.save_snapshot()
        self.fill_settings()
        self.refresh_monitor()
        self.refresh_logs()
        self.set_status('设置已保存（监控规则立即生效）')

    # ── 定时刷新界面（后台采样由主界面 tick → auto_tick 驱动） ──
    def _tick(self):
        if not self.alive():
            return
        try:
            self.refresh_monitor()
            self.refresh_queue()
            self.refresh_logs()
        except Exception:
            pass
        self.after(2500, self._tick)


def open_center(app, mod):
    """软件顶部「🛠 追投助手」→ 打开追投助手中心（已打开则切到前面）。"""
    global M
    M = mod
    w = getattr(app, 'asst_win', None)
    try:
        if w is not None and w.alive():
            w.deiconify(); w.lift(); w.focus_force(); w.refresh_all()
            return w
    except Exception:
        pass
    w = AssistantCenterWindow(app, mod)
    app.asst_win = w
    return w
