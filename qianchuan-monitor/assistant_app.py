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
# 小清新界面色板（UI 方法直接引用；open_center 时与 monitor 模块同步）
SURFACE = '#FFFFFF'
LINE = '#D7ECE4'
TEXT = '#1E3D35'
MUTED = '#5D7F76'
DIM = '#8FADA4'


def _sync_theme(mod):
    global SURFACE, LINE, TEXT, MUTED, DIM
    for k in ('SURFACE', 'LINE', 'TEXT', 'MUTED', 'DIM'):
        v = getattr(mod, k, None)
        if isinstance(v, str) and v:
            globals()[k] = v


# ─────────────────────────── 默认配置 / 状态 ───────────────────────────
DEFAULT_MONITOR = {
    'enabled': True, 'intervalSec': 300, 'windowMin': 5, 'slowRatio': 0.3, 'deadMin': 10, 'graceMin': 20,
    'keepMin': 180, 'cooldownMin': 30, 'recoverRatio': 0.45, 'minPeak': 20,
}
DEFAULT_SETTINGS = {
    'monitor': dict(DEFAULT_MONITOR),
    'autoReadMaterials': True, 'uncheckExtra': True,
    'taskNameTemplate': '{plan}', 'target_browser_id': '',
    # v1.15.0：追投助手右上角「目标账号」= 主页某个直播间（账号键 + 浏览器），采样/采集/追投都定位到它
    'target_monitor_key': '', 'target_acct': '',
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
        # v1.15.0：计划原本投放类型（放量 / 控成本追投）、优化目标、追投时长、所属主页直播间
        'modeText': str(p.get('modeText') or '')[:60], 'goalText': str(p.get('goalText') or '')[:60],
        'durationText': str(p.get('durationText') or '')[:60], 'monitorKey': str(p.get('monitorKey') or ''),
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
    st['settings']['target_monitor_key'] = str(sraw.get('target_monitor_key') or '')
    st['settings']['target_acct'] = str(sraw.get('target_acct') or '')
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


PAGE_ACCOUNT_NOISE = {'任务名称', '计划名称', '素材', '素材名称', '状态', '操作', '账户', '计划ID', '任务ID',
                      '调控状态', '投放管理', '追投方式', '计划', '任务'}


def _page_acc_raw(res):
    """桥返回的页面账户（QFDom.detectAccount）：(户ID, 店铺名, key)；表头等噪声名丢弃。"""
    a = (res or {}).get('account') if isinstance((res or {}).get('account'), dict) else {}
    pid = str(a.get('id') or '').strip()
    key = str(a.get('key') or '').strip()
    if not pid and key.startswith('id:'):
        pid = key[3:]
    if not pid and key.startswith('a:'):
        pid = key[2:]
    nm = norm(a.get('name') or '')
    if nm in PAGE_ACCOUNT_NOISE:
        nm = ''
    return pid, nm, key


def _find_monitor_for_page(m, bid, pid='', key=''):
    """调用方需持 m.lock：按 浏览器 + 页面户ID / 账户键 匹配主页「直播间设置」的直播间。"""
    aliases = set()
    if pid:
        aliases.update(['id:' + pid, 'a:' + pid])
    if key:
        aliases.add(key)
    for k, mm in (m.store.get('monitors') or {}).items():
        if not isinstance(mm, dict):
            continue
        if bid and str(mm.get('browser_id') or '') != str(bid):
            continue
        ma = str(mm.get('aavid') or '').strip()
        mac = str(mm.get('acct') or '').strip()
        if (pid and ma == pid) or (mac and mac in aliases):
            return k, mm
    return None


def _migrate_account_names_locked(m, st, bid, new_ak, new_an, old_keys):
    """调用方需持 m.lock：旧记录 / 队列 / 计划里页面上报的账户键（id:xxx / 店铺名）归并到主页直播间账号，
    并同步最新直播间名称（主页改名后这里也立刻跟着变）。"""
    olds = set(x for x in (old_keys or []) if x and x != new_ak)
    for r in st['records'].values():
        if not isinstance(r, dict):
            continue
        a = str(r.get('accountKey') or '')
        same_b = (not bid) or (str(r.get('browserId') or '') in ('', str(bid)))
        if a == new_ak or (a in olds and same_b):
            r['accountKey'] = new_ak
            r['accountName'] = new_an
    for q in st['queue']:
        if not isinstance(q, dict):
            continue
        a = str(q.get('accountKey') or '')
        same_b = (not bid) or (not q.get('browserId')) or (str(q.get('browserId')) == str(bid))
        if a == new_ak or (a in olds and same_b):
            q['accountKey'] = new_ak
            q['accountName'] = new_an
    for p in st['monitor']['plans'].values():
        if not isinstance(p, dict):
            continue
        a = str(p.get('accountKey') or '')
        same_b = (not bid) or (str(p.get('browserId') or '') == str(bid))
        if a == new_ak or (a in olds and same_b):
            p['accountKey'] = new_ak
            p['accountName'] = new_an


def _resolve_page_account_locked(m, res, browser_id, st):
    """调用方需持 m.lock：把页面识别到的账户对应回主页直播间（同浏览器 + 同户ID/账户键）。
    返回 (accountKey, accountName, monitorKey)。找不到对应直播间时退回页面本身（a:<户ID> / name:<店铺名>）。"""
    pid, pnm, pkey = _page_acc_raw(res)
    hit = _find_monitor_for_page(m, browser_id, pid, pkey)
    if hit:
        mk, mm = hit
        try:
            an = (m.mon_display(mm) or '').strip()
        except Exception:
            an = ''
        an = an or pnm or ('账户 ' + (pid[-4:] if pid else str(mk)[-4:]))
        ak = str(mm.get('acct') or '').strip() or ('a:' + pid if pid else pkey or 'unknown')
        ma = str(mm.get('aavid') or '').strip()
        aliases = [pkey]
        if pid:
            aliases += ['id:' + pid, 'a:' + pid]
        if ma:
            aliases += ['id:' + ma, 'a:' + ma]
        _migrate_account_names_locked(m, st, browser_id, ak, an, aliases)
        return ak, an, mk
    if pid:
        return 'a:' + pid, pnm or ('账户 ' + pid[-4:]), ''
    if pnm:
        return 'name:' + pnm, pnm, ''
    return pkey or 'unknown', pnm or '未识别账户', ''


def merge_records(st, res, browser_id='', now_ms=None, acc=None):
    """采集合并：已记录 id 或同账户同名任务跳过（同名不二次收集），只收新增；返回新增记录 id 列表。
    acc=(accountKey, accountName) 时用主页直播间账号（按页面户ID对应），否则用页面识别结果。"""
    now = now_ms or _now_ms()
    records = res.get('records') if isinstance(res.get('records'), list) else []
    if isinstance(acc, (tuple, list)) and len(acc) >= 2 and acc[0]:
        ak, an = str(acc[0]), str(acc[1] or '未识别账户')
    else:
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
                                                   'deliveryMode', 'conversionGoal', 'chaseMode', 'targeting', 'group', 'planId', 'materialsText') if k in fields}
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


def accounts(m):
    """主页已保存的直播间（= 追投助手的「账号」）：名称可改、各自绑定直播间网址、各自勾选监控网页。"""
    out = []
    with m.lock:
        for key, mon in (m.store.get('monitors') or {}).items():
            if not isinstance(mon, dict):
                continue
            bid = str(mon.get('browser_id') or '')
            try:
                label = m.mon_display(mon) or '未命名直播间'
            except Exception:
                label = '未命名直播间'
            try:
                online = bool(m.mon_is_online(mon))
            except Exception:
                online = False
            bind = str(mon.get('bind_url') or '').strip()
            mon_url = str(mon.get('monitor_url') or '').strip()
            out.append({'key': key, 'bid': bid, 'acct': str(mon.get('acct') or ''),
                        'aavid': str(mon.get('aavid') or ''), 'label': label,
                        'profile': str(mon.get('profile_name') or '') or ('浏览器 ' + (bid[-6:] or '-')),
                        'online': online, 'ext': str(mon.get('ext_ver') or ''),
                        'bound_url': bind, 'monitor_url': mon_url, 'url': bind or mon_url,
                        'has_bind': bool(bind), 'ticks': list(mon.get('mon_urls') or [])})
    out.sort(key=lambda x: (0 if x['online'] else 1, x['label']))
    return out


def browsers(m):
    """兼容旧接口：每个浏览器一条（若有多个账号，取排序后的第一个）。"""
    out = []
    seen = set()
    for a in accounts(m):
        bid = a['bid']
        if not bid or bid in seen:
            continue
        seen.add(bid)
        out.append({'bid': bid, 'key': a['key'], 'label': a['label'], 'profile': a['profile'],
                    'online': a['online'], 'ext': a['ext']})
    return out


def _target_from_list(accs, want_key, want_acct, want_bid):
    """按设置选目标账号：优先指定直播间（target_monitor_key），其次旧设置 target_browser_id / target_acct。"""
    for a in accs:
        if want_key and a['key'] == want_key and a['online']:
            return a
    for a in accs:
        if want_acct and a['acct'] == want_acct and (not want_bid or a['bid'] == want_bid) and a['online']:
            return a
    for a in accs:
        if want_bid and a['bid'] == want_bid and a['online']:
            return a
    if want_key:
        for a in accs:
            if a['key'] == want_key:
                return a                      # 指定账号当前离线：仍返回它，由调用方提示离线
    for a in accs:
        if a['online']:
            return a
    return accs[0] if accs else None


def target_account(m):
    """当前「目标账号」（主页直播间）：返回 accounts() 里的一项或 None。"""
    try:
        with m.lock:
            st = _st(m)
            s = dict(st['settings'])
    except Exception:
        s = {}
    return _target_from_list(accounts(m), str(s.get('target_monitor_key') or ''),
                             str(s.get('target_acct') or ''), str(s.get('target_browser_id') or ''))


def pick_browser(m):
    """兼容旧接口：默认目标账号所在浏览器（在线时），否则第一个在线账号的浏览器。"""
    t = target_account(m)
    if t and t.get('online') and t.get('bid'):
        return t['bid']
    for a in accounts(m):
        if a.get('online'):
            return a['bid']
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
    rows = res.get('rows') if isinstance(res.get('rows'), list) else []
    with m.lock:
        st = _st(m)
        ak, an, mon_key = _resolve_page_account_locked(m, res, browser_id, st)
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
                                     'browserId': browser_id, 'monitorKey': mon_key,
                                     'firstAt': now, 'pts': [], 'st': 'pending', 'stAt': now})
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
            if mon_key:
                p['monitorKey'] = mon_key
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
            for fld in ('modeText', 'goalText', 'durationText'):
                fv = str(row.get(fld) or '').strip()
                if fv:
                    p[fld] = fv[:60]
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
                        # v1.15.0：同一个浏览器可能有多个直播间账号，各自记住自己的采样标签
                        tkey = pend.get('monitor') or bid
                        st['sampleTab'][tkey] = int(payload.get('tab_id'))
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
                # v1.15.0：按页面上报的户ID对应回主页直播间（账号），记录归到这个直播间名下
                ak0, an0, mk0 = _resolve_page_account_locked(m, res, bid, st)
                merged = merge_records(st, res, bid, now, acc=(ak0, an0))
                st['lastScan'] = {'at': now, 'url': (res.get('page') or {}).get('url'), 'title': (res.get('page') or {}).get('title'),
                                  'headers': res.get('headers') or [], 'parsed': len(res.get('records') or []),
                                  'added': len(merged['added']), 'skipped': len(merged['skipped']),
                                  'account': an0, 'accountKey': ak0, 'error': ''}
                targets = []
                for rid in merged['added']:
                    rec = st['records'][rid]
                    if rec.get('materialCount', 0) > len(rec.get('materialIds') or []):
                        targets.append({'id': rid, 'planId': rec.get('planId') or '', 'name': rec.get('name') or '',
                                        'materialCount': rec.get('materialCount') or 0})
                auto_read = bool(st['settings'].get('autoReadMaterials', True)) and bool(targets)
            _log(m, 'ok', '采集当前页', '账号「%s」解析 %d 条，新增 %d 条，跳过已记录/同名 %d 条；表头：%s' % (
                an0, len(res.get('records') or []), len(merged['added']), len(merged['skipped']),
                ' / '.join(str(x) for x in (res.get('headers') or [])[:8])))
            if win:
                win.refresh_browsers(); win.refresh_records(); win.refresh_monitor()
                win.set_status('采集完成（账号「%s」）：新增 %d 条，跳过 %d 条' % (an0, len(merged['added']), len(merged['skipped'])))
            m.save_snapshot()
            if auto_read:
                _run_materials(m, targets, bid, kind='scanMaterials', max_ms=60000 + 5000 * len(targets),
                               acct=str(pend.get('acct') or ''), mkey=str(pend.get('monitor') or ''))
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
    """对「目标账号」在其勾选的监控网页上后台只读采样（手动 / 自动联动）。"""
    with m.lock:
        st = _st(m)
        enabled = bool(st['settings']['monitor'].get('enabled', True))
        settings = dict(st['settings'])
    if not enabled and not manual:
        return None
    accs = accounts(m)
    tgt = None
    if bid:
        tgt = next((a for a in accs if a['bid'] == str(bid)), None)
    if tgt is None:
        tgt = _target_from_list(accs, str(settings.get('target_monitor_key') or ''),
                                str(settings.get('target_acct') or ''), str(settings.get('target_browser_id') or ''))
    if tgt is not None and not tgt['online']:
        alt = next((a for a in accs if a['online']), None)
        if alt is not None:
            tgt = alt
    if tgt is None or not tgt['online']:
        if manual:
            _log(m, 'warn', '流速采样未发送', '目标账号的浏览器不在线')
            w = _win(app)
            if w:
                w.set_status('目标账号「%s」的浏览器不在线，无法采样' % ((tgt or {}).get('label') or '—'), warn=True)
        return None
    bid = tgt['bid']; label = tgt['label']; mkey = tgt['key']
    with m.lock:
        st = _st(m)
        sp = st.get('sampleTab') or {}
        tab_id = None if manual else (sp.get(mkey) if sp.get(mkey) is not None else sp.get(bid))
        if tab_id is not None:
            tab_id = int(tab_id)
    call_args = {'acct': tgt['acct'], 'monitor': mkey, 'bound_url': tgt['bound_url']}
    if manual:
        call_args['prefer_active'] = True
    rid, msg = enqueue_run(m, 'monitorSample', call_args, browser_id=bid, tab_id=tab_id, kind='monitorSample',
                           meta={'label': label or '', 'monitor': mkey, 'acct': tgt['acct']},
                           manual=manual, max_ms=30000)
    if rid is None:
        if manual:
            _log(m, 'warn', '流速采样未发送', msg)
            w = _win(app)
            if w:
                w.set_status(msg, warn=True)
        return None
    w = _win(app)
    if w and manual:
        w.set_status('已请求在目标账号「%s」勾选的监控网页采样…（后台读取，不切换当前页面）' % (label or ''))
    return rid


def _live_target(m, browser_id=None):
    """取执行指令的目标账号：优先指定浏览器 bd 对应账号，否则当前「目标账号」。离线返回 (tgt, error_msg)。"""
    tgt = None
    if browser_id:
        tgt = next((a for a in accounts(m) if a['bid'] == str(browser_id)), None)
    if tgt is None:
        tgt = target_account(m)
    if tgt is None:
        return None, '没有已保存的直播间账号（请先在主页打开千川调控页让软件识别直播间）'
    if not tgt.get('online'):
        return tgt, '目标账号「%s」的浏览器不在线（请先打开该直播间的浏览器 / 千川页面）' % (tgt.get('label') or '—')
    return tgt, ''


def request_scan_page(app, m, manual=True, browser_id=None):
    tgt, emsg = _live_target(m, browser_id)
    if emsg:
        _log(m, 'warn', '采集未发送', emsg)
        w = _win(app)
        if w:
            w.set_status(emsg, warn=True)
        return None
    bid = tgt['bid']
    args = {'settings': {}, 'prefer_active': True, 'acct': tgt['acct'], 'monitor': tgt['key'], 'bound_url': tgt['bound_url']}
    rid, msg = enqueue_run(m, 'scanPage', args, browser_id=bid, kind='scanPage',
                           meta={'label': tgt['label'], 'monitor': tgt['key'], 'acct': tgt['acct']},
                           manual=manual, max_ms=60000)
    if rid is None:
        _log(m, 'warn', '采集未发送', msg)
        w = _win(app)
        if w:
            w.set_status(msg, warn=True)
        return None
    w = _win(app)
    if w:
        w.set_status('正在读取目标账号「%s」勾选网页上的任务/计划列表…' % (tgt['label'] or ''))
    return rid


def _run_materials(m, targets, bid, kind='scanMaterials', max_ms=120000, acct='', mkey='', bound=''):
    args = {'settings': {}, 'targets': targets, 'timeout': 1400, 'apiMs': 120}
    if acct:
        args.update({'acct': acct, 'monitor': mkey, 'bound_url': bound})
    rid, msg = enqueue_run(m, 'scanWithMaterials', args, browser_id=bid, kind=kind, manual=True, max_ms=max_ms,
                           meta={'monitor': mkey, 'acct': acct})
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
    tgt, emsg = _live_target(m)
    if emsg:
        _log(m, 'warn', '读取素材ID未发送', emsg)
        w = _win(app)
        if w:
            w.set_status(emsg, warn=True)
        return None
    req = _run_materials(m, targets, tgt['bid'], kind='scanMaterials', max_ms=min(300000, 60000 + 5000 * len(targets)),
                         acct=tgt['acct'], mkey=tgt['key'], bound=tgt['bound_url'])
    w = _win(app)
    if req and w:
        w.set_status('正在目标账号「%s」逐行读取素材ID（%d 条）…' % (tgt['label'], len(targets)))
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
    tgt, emsg = _live_target(m)
    if emsg:
        _log(m, 'warn', '按素材ID勾选素材未发送', emsg)
        w = _win(app)
        if w:
            w.set_status(emsg, warn=True)
        return None
    args = {'targetIds': targets, 'uncheckExtra': uncheck, 'acct': tgt['acct'], 'monitor': tgt['key'], 'bound_url': tgt['bound_url']}
    rid, msg = enqueue_run(m, 'checkMaterials', args, browser_id=tgt['bid'],
                           kind='checkMaterials', meta={'label': name, 'monitor': tgt['key'], 'acct': tgt['acct']},
                           manual=manual, max_ms=min(240000, 60000 + 4000 * len(targets)))
    if rid is None:
        w = _win(app)
        if w:
            w.set_status(msg, warn=True)
        _log(m, 'warn', '按素材ID勾选素材未发送', msg)
        return None
    _log(m, 'info', '按素材ID勾选素材 · 已发送指令', '%s（目标账号：%s，%d 个目标素材ID）' % (name, tgt['label'], len(targets)))
    w = _win(app)
    if w:
        w.set_status('已请求在目标账号「%s」的素材页按素材ID逐个勾选：%s（%d 个）…' % (tgt['label'], name[:24], len(targets)))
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
        targets = list(q.get('materialIds') or (rec or {}).get('materialIds') or [])
        uncheck = bool(st['settings'].get('uncheckExtra', True))
        q_acct = str(q.get('accountKey') or '')
        args = {'targetIds': targets, 'mode': q.get('mode') or 'cost',
                'optimize': q.get('optimize') or ('roi' if (q.get('mode') or 'cost') == 'cost' else ''),
                'values': q.get('values') or {}, 'uncheckExtra': uncheck}
        name = q.get('name') or qid
    # 队列项属于哪个账号就在哪个账号上执行；旧数据映射不到时退回当前目标账号
    accs = accounts(m)
    tgt = None
    if q_acct:
        tgt = next((a for a in accs if a['acct'] == q_acct and a['online']), None)
        if tgt is None and q_acct.startswith(('a:', 'id:')):
            pid = q_acct.split(':', 1)[1]
            tgt = next((a for a in accs if a['aavid'] == pid and a['online']), None)
    if tgt is None:
        tgt, emsg = _live_target(m)
    else:
        emsg = ''
    if emsg or tgt is None:
        msg = emsg or '没有可用的目标账号'
        with m.lock:
            if q is not None:
                q['status'] = 'pending'; q['note'] = msg
        _log(m, 'warn', '追投队列执行未发送', msg)
        w = _win(app)
        if w:
            w.refresh_queue(); w.set_status(msg, warn=True)
        return None
    args.update({'acct': tgt['acct'], 'monitor': tgt['key'], 'bound_url': tgt['bound_url']})
    with m.lock:
        if q is not None:
            q['status'] = 'filling'; q['updatedAt'] = _now_ms(); q['note'] = '正在页面勾选素材 / 填追投弹窗…'
    rid, msg = enqueue_run(m, 'invest', args, browser_id=tgt['bid'], kind='invest',
                           meta={'qid': qid, 'label': name, 'monitor': tgt['key'], 'acct': tgt['acct']},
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
    _log(m, 'info', '追投队列开始执行（不会自动提交）', '%s · 账号 %s · %s' % (
        name, tgt['label'], '放量追投' if args['mode'] == 'volume' else ('控成本·' + ('ROI' if args['optimize'] == 'roi' else '出价'))))
    w = _win(app)
    if w:
        w.refresh_queue()
        w.set_status('已请求在目标账号「%s」执行：%s（自动勾选素材 → 点追投 → 填数；绝不点提交）…' % (tgt['label'], name[:24]))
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
       先让「目标账号」在其勾选的监控网页上后台只读采样追投任务/计划列表页（不切标签、不刷新）；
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
            else:
                st['cyclePending'] = False
        if not enable:
            # 计划监控关闭：依然每 5 分钟刷新一次调控页（原行为）
            try:
                m.request_report(refresh=True)
            except Exception:
                pass
            with m.lock:
                _st(m)['lastRefreshAt'] = now
            return
        tgt = target_account(m)
        accs = accounts(m)
        if tgt is not None and not tgt.get('online'):
            alt = next((a for a in accs if a.get('online')), None)
            if alt is not None:
                tgt = alt
        if tgt is None or not tgt.get('online'):
            with m.lock:
                _st(m)['cyclePending'] = False
            return
        with m.lock:
            st = _st(m)
            sp = st.get('sampleTab') or {}
            tab_id = sp.get(tgt['key']) if sp.get(tgt['key']) is not None else sp.get(tgt['bid'])
            if tab_id is not None:
                tab_id = int(tab_id)
        rid, msg = enqueue_run(m, 'monitorSample',
                               {'acct': tgt['acct'], 'monitor': tgt['key'], 'bound_url': tgt['bound_url']},
                               browser_id=tgt['bid'], tab_id=tab_id, kind='monitorSample',
                               meta={'label': tgt['label'], 'cycle': True, 'monitor': tgt['key'], 'acct': tgt['acct']},
                               manual=False, max_ms=30000)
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



# ─────────────────────────── 计划重建（同名同类型同值）/ 删除（仅监控列表） ───────────────────────────
def plan_rebuild_kind(p):
    """按计划原本的投放类型判断重建方式：(mode, optimize)。
    放量 → volume；控成本 + ROI目标 → cost/roi；控成本 + 出价 → cost/bid。
    优先看页面的「追投方式 / 优化目标」列，没有该列时按采样到的 ROI / 出价数值判断。"""
    p = p or {}
    mt = (str(p.get('modeText') or '') + ' ' + str(p.get('goalText') or '')).lower()

    def has(v):
        return v is not None and clean_number(numstr(v)) != ''
    roi = has(p.get('lastRoi')) or has(p.get('lastRoi1h'))
    bid = has(p.get('lastBid'))
    if '放量' in mt:
        return 'volume', ''
    if '控成本' in mt:
        if 'roi' in mt:
            return 'cost', 'roi'
        if '出价' in mt:
            return 'cost', 'bid'
        if roi and not bid:
            return 'cost', 'roi'
        if bid and not roi:
            return 'cost', 'bid'
        if roi:
            return 'cost', 'roi'
        if bid:
            return 'cost', 'bid'
        return 'cost', 'roi'
    # 没有「追投方式」列：ROI → 控成本ROI；只有出价 → 控成本出价；两者都没有 → 放量
    if roi:
        return 'cost', 'roi'
    if bid:
        return 'cost', 'bid'
    return 'volume', ''


def rebuild_plan(m, key, task_name=None):
    """按计划原本的 放量 / 控成本ROI / 控成本出价 + 原计划名称、原预算 / ROI / 出价 / 时长 生成追投队列项（同名同值）。
    只加入追投队列，不自动执行、不自动提交。返回 (queue_item, err)。"""
    with m.lock:
        st = _st(m)
        p = st['monitor']['plans'].get(key)
        if not p:
            return None, '找不到这条计划（可能已从监控列表删除）'
        mode, opt = plan_rebuild_kind(p)
        budget = _numf(p.get('budget'), 0.0)
        roi = p.get('lastRoi') if p.get('lastRoi') is not None else p.get('lastRoi1h')
        roi1h = p.get('lastRoi1h') if p.get('lastRoi1h') is not None else p.get('lastRoi')
        bid = p.get('lastBid')
        md = re.search(r'\d+(?:\.\d+)?', str(p.get('durationText') or ''))
        duration = md.group(0) if md else ''
        fields = {'budget': numstr(budget) if budget > 0 else '',
                  'bid': numstr(bid) if bid is not None else '',
                  'roi': numstr(roi) if roi is not None else '',
                  'roi1h': numstr(roi1h) if roi1h is not None else '',
                  'duration': duration, 'chaseMode': p.get('modeText') or '', 'goal': p.get('goalText') or ''}
        rec = {'id': 'plan:' + str(key), 'planId': p.get('id') or '', 'name': p.get('name') or '',
               'accountKey': p.get('accountKey') or 'unknown', 'accountName': p.get('accountName') or '',
               'browserId': p.get('browserId') or '', 'fields': fields, 'materialIds': [], 'materialCount': 0}
        q, msg = queue_add(st, rec, mode, opt or 'auto', task_name=task_name or None)
        if q is None:
            return None, msg or '加入追投队列失败'
        rid = _find_record_id(st, p.get('name') or '', p.get('accountKey') or '', p.get('browserId') or '')
        mate = (st['records'].get(rid) or {}).get('materialIds') if rid else []
        if mate:
            q['materialIds'] = list(mate)
        q['source'] = 'rebuild'
        q['planKey'] = str(key)
        now = _now_ms()
        p['rebuiltAt'] = now
        if mode == 'volume':
            kind_txt = '放量'
        else:
            kind_txt = '控成本·' + ('ROI' if opt == 'roi' else '出价')
        _push_mark(p, {'t': now, 'auto': False, 'type': 'rebuild', 'label': '重建计划',
                       'text': '重建计划（%s）→ 已按同名同值加入追投队列' % kind_txt})
        return q, ''


def delete_plans(m, keys):
    """从计划监控列表移除所选计划（只删本机监控记录，不动千川页面、不删任务记录）。返回被移除计划名列表。"""
    removed = []
    with m.lock:
        st = _st(m)
        plans = st['monitor']['plans']
        for k in list(keys or []):
            p = plans.pop(k, None)
            if p is not None:
                removed.append(p.get('name') or p.get('id') or str(k))
    if removed:
        try:
            m.save_snapshot()
        except Exception:
            pass
    return removed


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


HELP_TEXT = '''【追投助手 · 使用说明】

一、目标账号（右上角）
· 追投助手的「账号」就是主页监控卡片里的直播间（每张卡片 = 一个直播间 = 一个千川账号）。
· 右上角「目标账号」下拉列出所有直播间，并显示它绑定的直播间网址（在主页卡片「设置 → 直播间设置」里绑定/修改）。
· 切换目标账号后：计划监控只显示这个账号识别出的计划；「立即采样」「采集当前页」「素材ID」「追投队列执行」
  都只在这个账号的浏览器里执行。
· 计划监控 / 任务记录采集只在直播间设置里「勾选的监控网页」上执行（没勾选或全部勾选 = 这个账号的全部监控页；
  全部取消勾选 = 不采样不改动）；未勾选的网页不会被刷新、采集或修改。
· 账号识别：扩展读取当前页面的千川户ID（右上角 ID / 网址 aavid）并对应回主页直播间，同一浏览器里多个账号
  （多个标签分组 / 多个千川户）会分别归到各自的直播间名下，不会串号；采样 / 采集到的账户列显示直播间名称（可改名）。

二、计划监控
· 每次采样在目标账号勾选的网页上后台只读「追投任务 / 追投计划」列表的消耗、预算、出价、ROI、追投方式、追投时长
  （不切标签、不刷新网页、不点任何按钮、不发请求）；每 5 分钟（默认 300 秒）一轮：
  先采样 → 采样完成后再按原逻辑刷新调控页并采集，采样期间不刷新网页。
· 根据消耗变化算每条计划流速（元/时）、峰速，判定 停流 / 变慢 / 观察中 / 正常 / 预算跑完 / 已暂停 / 审核中 / 已结束。
· 采样时列表里消失的计划自动记为「已暂停·消失」，不再监控 / 告警；重新出现自动恢复。
· 采样时自动比对出价 / ROI / 预算变化并写入动作标注，也可双击或点「标注动作」手动标注，备注里显示动作后效果。

三、勾选与右键（批量操作）
· 计划表格第一列是勾选框「☐ / ☑」：点一下可单独勾选 / 取消；「全选当前」勾选当前列表全部计划，「取消勾选」清空。
· 右键任意一行：弹出菜单「重建所选计划 / 删除所选计划」。
  右键的那一行如果已勾选 → 对全部已勾选的计划批量执行；如果没勾选 → 只对右键这一行执行。
· 重建所选计划：按每条计划原本的类型 —— 放量 / 控成本·ROI / 控成本·出价 —— 用原计划名称、原预算、
  原 ROI 目标或原出价、原追投时长，生成一条同名同值的追投队列项（只加入「追投队列」，不自动执行、不自动提交；
  执行时自动勾选素材 → 点「追投」→ 填数，最后提交仍由你自己点）。
· 删除所选计划：只从本软件的「计划监控」列表移除这些计划（不动千川页面、不删任务记录）；
  若要在千川里删除计划，请用「标记待删」后到千川页面手动处理。

四、任务记录 / 素材搜索
· 「采集当前页」：在目标账号勾选的网页上只读采集追投任务 / 计划列表；按账户分开记录，同名任务只记一次（不同账户同名各记一条）。
· 采集后自动逐行悬停素材列读取素材ID；也可点「读取选中素材ID」；「按素材ID勾选素材（页面）」只勾选不提交。
· 任务记录可按账户筛选 / 搜索；「素材搜索」输入多个素材ID可反查任务（任一命中 / 交集），也支持按账号筛选。

五、追投队列
· 可来自任务记录（控成本·ROI / 控成本·出价 / 放量）或计划监控的「重建所选计划」。
· 「执行选中」会在该队列项所属账号的页面上：勾选素材（只勾目标素材并取消其它）→ 点「追投」→ 填写预算 / ROI / 出价 / 时长 / 任务名，
  绝不点提交 / 下一步 / 发布；核对后请你自己提交。

六、运行日志与设置
· 运行日志只记录本机操作，不上传任何数据；数据保存在本软件 last_state.json。
· 设置页可改流速监控规则（采样间隔、统计窗口、变慢阈值、停流判定、新计划宽限、保留时长、告警冷却、恢复比例、低量门槛）、
  是否自动读素材ID、勾选素材时是否取消非目标已勾选、追投新任务名模板（{plan} {date} {time} {mode}）。
· 主页的直播间卡片：点标题或「✎ 改名」可修改直播间名称（卡片与追投助手目标账号同步显示）；留空恢复默认名称。
· 主页卡片「设置」：绑定直播间网址、查看同一直播间在同一个 / 不同浏览器打开的所有调控网页并逐个勾选、点击跳转。
'''


def _compact_remain(rm):
    """计划监控「剩余」列用的紧凑文字（避免列宽不够被裁切）。"""
    if rm is None:
        return '-'
    try:
        rm = float(rm)
    except Exception:
        return '-'
    if rm < 0:
        rm = 0.0
    if rm < 60:
        return '约%d分' % max(1, _js_round(rm))
    h = int(rm // 60)
    m = _js_round(rm - h * 60)
    if m >= 60:
        h += 1; m = 0
    return ('约%d时%d分' % (h, m)) if m else ('约%d时' % h)


class AssistantCenterWindow(tk.Toplevel):
    """追投助手中心（小清新界面）：计划监控 / 任务记录 / 素材搜索 / 追投队列 / 运行日志 / 设置与说明。"""

    def __init__(self, app, m):
        super().__init__(app)
        self.app = app
        self.m = m
        self._alive = True
        self.mon_filter = 'all'
        self._mon_map = {}
        self._mon_checked = set()
        self._mon_shown = []
        self._acct_list = []
        self._bids = []
        self.mon_scope = 'target'
        self.rec_acct = ''
        self.search_acct = ''
        self.title('追投助手')
        try:
            m.apply_icon(self)
        except Exception:
            pass
        self.configure(bg=m.BG)
        try:
            m._center_popup(self, app, 1280, 880)
        except Exception:
            self.geometry('1280x880+70+40')
        self.minsize(1080, 700)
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
        self._style_ttk()
        head = tk.Frame(self, bg=m.BG)
        head.pack(fill='x', padx=20, pady=(14, 8))
        left = tk.Frame(head, bg=m.BG)
        left.pack(side='left')
        tk.Label(left, text='追投助手', font=(m.F_UI, 16, 'bold'), fg=m.TEXT, bg=m.BG).pack(side='left')
        right = tk.Frame(head, bg=m.BG)
        right.pack(side='right', anchor='n', pady=(4, 0))
        tk.Label(right, text='目标账号', font=(m.F_UI, 9, 'bold'), fg=m.MUTED, bg=m.BG).pack(side='left')
        self.brow_var = tk.StringVar()
        self.brow_cb = ttk.Combobox(right, textvariable=self.brow_var, state='readonly', width=56,
                                    font=(m.F_UI, 9), style='Asst.TCombobox')
        self.brow_cb.pack(side='left', padx=(6, 0))
        self.brow_cb.bind('<<ComboboxSelected>>', self._on_brow)

        # 底部状态栏（先占住，避免被内容挤出）
        bar = tk.Frame(self, bg=m.BG)
        bar.pack(side='bottom', fill='x', padx=20, pady=(0, 10))
        self.status_l = tk.Label(bar, text='就绪', font=(m.F_UI, 9), fg=m.MUTED, bg=m.BG, anchor='w')
        self.status_l.pack(side='left', fill='x', expand=True)
        m._mini_btn(bar, '关闭', self.close).pack(side='right')

        self.nb = ttk.Notebook(self, style='Asst.TNotebook')
        self.nb.pack(fill='both', expand=True, padx=16, pady=(2, 8))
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

    def _style_ttk(self):
        m = self.m
        st = ttk.Style()
        try:
            st.theme_use('clam')
        except Exception:
            pass
        try:
            st.configure('Asst.TNotebook', background=m.BG, borderwidth=0, tabmargins=[0, 0, 0, 0])
            st.configure('Asst.TNotebook.Tab', padding=[16, 8], font=(m.F_UI, 10), background=m.SURFACE2,
                         foreground=m.MUTED, borderwidth=0, focuscolor=m.SURFACE2)
            st.map('Asst.TNotebook.Tab',
                   background=[('selected', m.SURFACE), ('active', m.BRAND_SOFT)],
                   foreground=[('selected', m.BRAND_D), ('active', m.TEXT)],
                   expand=[('selected', [1, 1, 1, 0])])
        except Exception:
            pass
        try:
            st.configure('Asst.Treeview', background=m.SURFACE, fieldbackground=m.SURFACE, foreground=m.TEXT,
                         borderwidth=0, rowheight=34, font=(m.F_UI, 9))
            st.configure('Asst.Treeview.Heading', background=m.BRAND_SOFT, foreground=m.BRAND_D,
                         borderwidth=0, relief='flat', font=(m.F_UI, 9, 'bold'), padding=[4, 6])
            st.map('Asst.Treeview', background=[('selected', m.SELECT_BG)], foreground=[('selected', m.TEXT)])
            st.layout('Asst.Treeview', [('Asst.Treeview.treearea', {'sticky': 'nswe'})])
        except Exception:
            pass
        try:
            st.configure('Asst.Vertical.TScrollbar', background=m.SURFACE2, troughcolor=m.SURFACE,
                         bordercolor=m.SURFACE, arrowcolor=m.MUTED, gripcount=0,
                         lightcolor=m.SURFACE, darkcolor=m.SURFACE)
            st.map('Asst.Vertical.TScrollbar', background=[('active', m.BRAND_SOFT)])
        except Exception:
            pass
        try:
            st.configure('Asst.TCombobox', fieldbackground='#F7FCFA', background=m.BRAND_SOFT,
                         foreground=m.TEXT, arrowcolor=m.BRAND_D, bordercolor=m.LINE,
                         lightcolor=m.LINE, darkcolor=m.LINE, padding=4)
            st.map('Asst.TCombobox', fieldbackground=[('readonly', '#F7FCFA')],
                   foreground=[('readonly', m.TEXT)], selectbackground=[('readonly', '#F7FCFA')],
                   selectforeground=[('readonly', m.TEXT)])
        except Exception:
            pass

    def _style_tree(self, tree):
        m = self.m
        try:
            tree.tag_configure('dead', background='#FFECEC', foreground='#B8434B')
            tree.tag_configure('slow', background='#FFF5E3', foreground='#A8661B')
            tree.tag_configure('normal', background='#E4F6EE', foreground='#1F7A5A')
            tree.tag_configure('pending', background='#E9F2FF', foreground='#3B6FA8')
            tree.tag_configure('gray', background='#F4F8F6', foreground='#6B857D')
            tree.tag_configure('prot', background='#FFF8E1', foreground='#7A5B00')
            tree.tag_configure('fail', background='#FFECEC', foreground='#B8434B')
            tree.tag_configure('ok', background='#E4F6EE', foreground='#1F7A5A')
            tree.tag_configure('even', background='#FBFEFC')
        except Exception:
            pass

    @staticmethod
    def _tree(parent, cols, heads, widths, stretch_col=None, height=14):
        tf = tk.Frame(parent, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        tf.pack(fill='both', expand=True, padx=12, pady=(0, 8))
        tree = ttk.Treeview(tf, columns=cols, show='headings', selectmode='browse', height=height,
                            style='Asst.Treeview')
        for c, h, w in zip(cols, heads, widths):
            tree.heading(c, text=h)
            tree.column(c, width=w, minwidth=(28 if c == 'sel' else 40),
                        anchor=('w' if c in ('name', 'acct', 'note', 'detail', 'task', 'mids', 'mats') else 'center'),
                        stretch=(c == stretch_col))
        sb = ttk.Scrollbar(tf, orient='vertical', command=tree.yview, style='Asst.Vertical.TScrollbar')
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        tree.pack(side='left', fill='both', expand=True)
        return tree

    def _tab(self, title):
        f = tk.Frame(self.nb, bg=SURFACE)
        self.nb.add(f, text=title)
        return f

    def _build_monitor_tab(self):
        m = self.m
        f = self._tab(' 计划监控 ')
        top = tk.Frame(f, bg=SURFACE)
        top.pack(fill='x', padx=12, pady=(12, 6))
        self.mon_cards = {}
        for key, label in (('all', '全部'), ('dead', '停流'), ('slow', '变慢'), ('pending', '观察中'),
                           ('normal', '正常'), ('budget', '预算跑完/暂停'), ('gone', '已暂停·消失'), ('other', '已忽略/已重建')):
            lb = tk.Label(top, text=label, font=(m.F_UI, 9, 'bold'), fg=m.MUTED, bg=m.SURFACE2, padx=11, pady=5, cursor='hand2')
            lb.pack(side='left', padx=(0, 6))
            lb.bind('<Button-1>', lambda e, k=key: self.set_mon_filter(k))
            self.mon_cards[key] = lb
        tk.Label(top, text='显示', font=(m.F_UI, 8), fg=m.DIM, bg=m.SURFACE).pack(side='right', padx=(0, 4))
        self.mon_scope_var = tk.StringVar(value='目标账号')
        self.mon_scope_cb = ttk.Combobox(top, textvariable=self.mon_scope_var, state='readonly', width=9,
                                         values=['目标账号', '全部账号'], font=(m.F_UI, 9), style='Asst.TCombobox')
        self.mon_scope_cb.pack(side='right')
        self.mon_scope_cb.bind('<<ComboboxSelected>>', self._on_mon_scope)

        btns = tk.Frame(f, bg=SURFACE)
        btns.pack(fill='x', padx=12, pady=(0, 6))
        for text, cmd, kw in (
                ('立即采样', self.act_sample, {'primary': True}),
                ('全选当前', self.act_check_all, {}),
                ('取消勾选', self.act_uncheck_all, {}),
                ('重建所选', self.act_rebuild, {}),
                ('删除所选', self.act_delete_plans, {'danger': True}),
                ('标注动作', self.act_mark, {}),
                ('忽略 / 恢复', self.act_mute, {}),
                ('标记待删 / 取消', self.act_delplan, {}),
                ('导出 CSV', self.act_export_csv, {}),
                ('清空监控', self.act_clear_mon, {'danger': True})):
            b = m._mini_btn(btns, text, cmd, **kw)
            b.pack(side='left', padx=(0, 5))
        cols = ('sel', 'st', 'name', 'acct', 'mode', 'speed', 'peak', 'delta', 'budget', 'bid', 'roi', 'remain', 'note')
        heads = ('选', '状态', '计划名称', '账户/直播间', '投放类型', '流速 元/时', '峰速 元/时', '近N分涨', '预算', '出价', 'ROI', '剩余', '备注 / 动作后效果')
        widths = (36, 62, 136, 108, 94, 96, 96, 74, 48, 42, 44, 92, 218)
        self.tree_mon = self._tree(f, cols, heads, widths, stretch_col='note', height=15)
        self.tree_mon.bind('<Button-1>', self._on_mon_click)
        self.tree_mon.bind('<Button-3>', self._on_mon_menu)
        self.tree_mon.bind('<Double-1>', self._on_mon_dbl)
        self.mon_tip = tk.Label(f, text='', font=(m.F_UI, 8), fg=m.DIM, bg=m.SURFACE, anchor='w')
        self.mon_tip.pack(fill='x', padx=12, pady=(0, 4))

    def _build_records_tab(self):
        m = self.m
        f = self._tab(' 任务记录 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=12, pady=(12, 5))
        tk.Label(top, text='搜索', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left')
        self.rec_kw = tk.StringVar()
        ent = tk.Entry(top, textvariable=self.rec_kw, font=(m.F_UI, 9), width=18, bg='#F7FCFA', fg=m.TEXT, relief='flat',
                       highlightthickness=1, highlightbackground=m.LINE, highlightcolor=m.BRAND)
        ent.pack(side='left', padx=(6, 8), ipady=4)
        self.rec_kw.trace_add('write', lambda *a: self.refresh_records())
        tk.Label(top, text='账号', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left')
        self.rec_acct_var = tk.StringVar(value='全部账号')
        self.rec_acct_cb = ttk.Combobox(top, textvariable=self.rec_acct_var, state='readonly', width=14,
                                        font=(m.F_UI, 9), style='Asst.TCombobox')
        self.rec_acct_cb.pack(side='left', padx=(6, 10))
        self.rec_acct_cb.bind('<<ComboboxSelected>>', self._on_rec_acct)
        m._mini_btn(top, '采集当前页', self.act_scan, primary=True).pack(side='left', padx=(0, 5))
        m._mini_btn(top, '读取缺失素材ID', lambda: request_materials(self.app, self.m)).pack(side='left', padx=(0, 5))
        m._mini_btn(top, '读取选中素材ID', self.act_read_sel).pack(side='left', padx=(0, 5))
        m._mini_btn(top, '按素材ID勾选素材（页面）', self.act_check_mats).pack(side='left')
        btns = tk.Frame(f, bg=m.SURFACE)
        btns.pack(fill='x', padx=12, pady=(0, 6))
        tk.Label(btns, text='选中记录 → 加入追投队列：', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left', padx=(0, 4))
        m._mini_btn(btns, '控成本·ROI', lambda: self.act_add_queue('cost', 'roi')).pack(side='left', padx=(0, 5))
        m._mini_btn(btns, '控成本·出价', lambda: self.act_add_queue('cost', 'bid')).pack(side='left', padx=(0, 5))
        m._mini_btn(btns, '放量追投', lambda: self.act_add_queue('volume', '')).pack(side='left', padx=(0, 10))
        m._mini_btn(btns, '保护 / 解除', self.act_protect).pack(side='left', padx=(0, 5))
        m._mini_btn(btns, '删除记录', self.act_del_record, danger=True).pack(side='left')
        cols = ('acct', 'name', 'pid', 'mats', 'budget', 'bid', 'roi', 'roi1h', 'status', 'prot')
        heads = ('账户/直播间', '任务名称', '计划ID', '素材数/素材ID', '预算', '出价', 'ROI', '1hROI', '状态', '保护')
        widths = (108, 194, 112, 214, 54, 48, 48, 56, 74, 58)
        self.tree_rec = self._tree(f, cols, heads, widths, stretch_col='mats', height=15)

    def _build_search_tab(self):
        m = self.m
        f = self._tab(' 素材搜索 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=12, pady=(12, 4))
        tk.Label(top, text='素材ID', font=(m.F_UI, 10, 'bold'), fg=m.TEXT, bg=m.SURFACE).pack(side='left')
        tk.Label(top, text='（多个可用空格 / 逗号 / 换行分隔）', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left', padx=(6, 0))
        self.search_all = tk.BooleanVar(value=False)
        tk.Checkbutton(top, text='交集（任务必须同时包含全部素材ID）', variable=self.search_all, font=(m.F_UI, 9),
                       fg=m.MUTED, bg=m.SURFACE, activebackground=m.SURFACE, selectcolor=m.SURFACE,
                       highlightthickness=0, bd=0).pack(side='left', padx=(12, 0))
        tk.Label(top, text='账号', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE).pack(side='left', padx=(10, 0))
        self.search_acct_var = tk.StringVar(value='全部账号')
        self.search_acct_cb = ttk.Combobox(top, textvariable=self.search_acct_var, state='readonly', width=14,
                                           font=(m.F_UI, 9), style='Asst.TCombobox')
        self.search_acct_cb.pack(side='left', padx=(6, 0))
        self.search_acct_cb.bind('<<ComboboxSelected>>', self._on_search_acct)
        self.search_txt = tk.Text(f, height=4, font=(m.F_UI, 9), bg='#F7FCFA', fg=m.TEXT, relief='flat',
                                  highlightbackground=m.LINE, highlightcolor=m.BRAND, highlightthickness=1, wrap='word')
        self.search_txt.pack(fill='x', padx=12, pady=(6, 6))
        row = tk.Frame(f, bg=m.SURFACE)
        row.pack(fill='x', padx=12, pady=(0, 6))
        m._mini_btn(row, '搜索', self.act_search, primary=True).pack(side='left', padx=(0, 5))
        m._mini_btn(row, '清空', lambda: (self.search_txt.delete('1.0', 'end'), self.refresh_search())).pack(side='left')
        self.search_info = tk.Label(row, text='', font=(m.F_UI, 9), fg=m.MUTED, bg=m.SURFACE)
        self.search_info.pack(side='left', padx=(10, 0))
        cols = ('mids', 'name', 'acct', 'budget', 'roi', 'bid', 'pid')
        heads = ('命中素材ID', '任务名称', '账户/直播间', '预算', 'ROI目标', '出价', '计划ID')
        widths = (224, 244, 130, 62, 62, 56, 134)
        self.tree_search = self._tree(f, cols, heads, widths, stretch_col='name', height=14)

    def _build_queue_tab(self):
        m = self.m
        f = self._tab(' 追投队列 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=12, pady=(12, 6))
        m._mini_btn(top, '执行选中（勾素材 → 点追投 → 填数）', self.act_queue_run, primary=True).pack(side='left', padx=(0, 5))
        m._mini_btn(top, '删除选中', self.act_queue_del).pack(side='left', padx=(0, 5))
        m._mini_btn(top, '清空已完成/失败', self.act_queue_clear).pack(side='left')
        cols = ('st', 'acct', 'name', 'mode', 'vals', 'task', 'time', 'note')
        heads = ('状态', '账户/直播间', '来源任务', '方式', '填写数值', '新任务名', '时间', '结果说明')
        widths = (82, 106, 140, 92, 166, 118, 108, 304)
        self.tree_queue = self._tree(f, cols, heads, widths, stretch_col='note', height=15)

    def _build_logs_tab(self):
        m = self.m
        f = self._tab(' 运行日志 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=12, pady=(12, 6))
        m._mini_btn(top, '清空日志', self.act_clear_logs).pack(side='left')
        cols = ('t', 'lv', 'title', 'detail')
        heads = ('时间', '级别', '操作', '说明')
        widths = (102, 50, 196, 560)
        self.tree_logs = self._tree(f, cols, heads, widths, stretch_col='detail', height=16)

    def _build_settings_tab(self):
        m = self.m
        f = self._tab(' 设置 ')
        top = tk.Frame(f, bg=m.SURFACE)
        top.pack(fill='x', padx=12, pady=(12, 2))
        tk.Label(top, text='计划监控（流速监控）规则', font=(m.F_UI, 11, 'bold'), fg=m.TEXT, bg=m.SURFACE).pack(side='left')
        grid = tk.Frame(f, bg=m.SURFACE)
        grid.pack(anchor='w', padx=12, pady=(8, 2))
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
            tk.Label(grid, text=label, font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE).grid(row=r, column=cb, sticky='w', pady=2, padx=(0 if cb == 0 else 16, 0))
            var = tk.StringVar()
            tk.Entry(grid, textvariable=var, font=(m.F_UI, 9), width=10, bg='#F7FCFA', fg=m.TEXT, relief='flat',
                     highlightthickness=1, highlightbackground=m.LINE, highlightcolor=m.BRAND).grid(row=r, column=cb + 1, sticky='w', padx=(8, 0), ipady=2)
            self.set_vars[key] = var
        chk = tk.Frame(f, bg=m.SURFACE)
        chk.pack(anchor='w', padx=12, pady=(4, 2))
        self.sv_enabled = tk.BooleanVar(value=True)
        self.sv_autoread = tk.BooleanVar(value=True)
        self.sv_uncheck = tk.BooleanVar(value=True)
        for var, text in ((self.sv_enabled, '启用计划监控（按采样间隔在目标账号勾选的监控网页后台只读采样）'),
                          (self.sv_autoread, '采集当前页后自动逐行悬停素材列读取素材ID'),
                          (self.sv_uncheck, '按素材ID勾选素材时取消非目标已勾选素材')):
            tk.Checkbutton(chk, text=text, variable=var, font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE,
                           activebackground=m.SURFACE, selectcolor=m.SURFACE, highlightthickness=0, bd=0).pack(anchor='w', pady=1)
        row = tk.Frame(f, bg=m.SURFACE)
        row.pack(anchor='w', padx=12, pady=(2, 2))
        tk.Label(row, text='追投新任务名模板（可用 {plan} {date} {time} {mode}；默认 {plan} = 与来源任务同名）',
                 font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE).pack(side='left')
        self.sv_tpl = tk.StringVar(value='{plan}')
        tk.Entry(row, textvariable=self.sv_tpl, font=(m.F_UI, 9), width=24, bg='#F7FCFA', fg=m.TEXT, relief='flat',
                 highlightthickness=1, highlightbackground=m.LINE, highlightcolor=m.BRAND).pack(side='left', padx=(8, 0), ipady=2)
        brow = tk.Frame(f, bg=m.SURFACE)
        brow.pack(anchor='w', padx=12, pady=(2, 6))
        m._mini_btn(brow, '保存设置', self.act_save_settings, primary=True).pack(side='left')
        # 说明 / 关于：统一放在设置页底部（其他页只保留操作与状态）
        hh = tk.Frame(f, bg=m.SURFACE)
        hh.pack(fill='x', padx=12, pady=(2, 2))
        tk.Label(hh, text='使用说明（关于 / 操作步骤 / 常见问题）', font=(m.F_UI, 10, 'bold'), fg=m.BRAND_D, bg=m.SURFACE).pack(side='left')
        hwrap = tk.Frame(f, bg=m.SURFACE, highlightbackground=m.LINE, highlightthickness=1)
        hwrap.pack(fill='both', expand=True, padx=12, pady=(2, 8))
        self.help_txt = tk.Text(hwrap, height=9, font=(m.F_UI, 9), bg='#FBFEFC', fg=m.TEXT, relief='flat', bd=0,
                                highlightthickness=0, wrap='word', padx=10, pady=8, spacing1=1, spacing3=1, cursor='arrow')
        hsb = ttk.Scrollbar(hwrap, orient='vertical', command=self.help_txt.yview, style='Asst.Vertical.TScrollbar')
        self.help_txt.configure(yscrollcommand=hsb.set)
        hsb.pack(side='right', fill='y')
        self.help_txt.pack(side='left', fill='both', expand=True)
        self.help_txt.insert('1.0', HELP_TEXT)
        self.help_txt.configure(state='disabled')

    # ── 刷新界面 ──
    def set_status(self, text, warn=False):
        try:
            self.status_l.configure(text=str(text or '')[:220], fg=(self.m.ACCENT_D if warn else self.m.BRAND_D))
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
            accs = accounts(m)
            self._acct_list = accs
            self._bids = [a['key'] for a in accs]
            vals = []
            for a in accs:
                u = a.get('bound_url') or a.get('monitor_url') or ''
                us = re.sub(r'^https?://', '', u)[:70] if u else '未绑定网址'
                tail = (' · 绑定 ' + us) if a.get('has_bind') else (' · ' + us)
                vals.append('%s · %s%s' % (a['label'], '在线' if a['online'] else '离线', tail))
            self.brow_cb['values'] = vals
            keys = [a['key'] for a in accs]
            tgt = target_account(m)
            if tgt and tgt['key'] in keys:
                self.brow_cb.current(keys.index(tgt['key']))
            elif vals:
                self.brow_cb.current(0)
            else:
                self.brow_var.set('（没有已保存的直播间）')
            self._fill_acct_combos()
        except Exception:
            pass

    def _acct_options(self):
        opts = [('', '全部账号')]
        seen = {}
        for a in self._acct_list:
            lb = a['label']
            if lb in seen:
                lb = '%s·%s' % (lb, a['profile'][-6:])
            seen[a['label']] = 1
            opts.append((a['acct'], lb))
        return opts

    def _fill_acct_combos(self):
        opts = self._acct_options()
        keys = [k for k, _ in opts]
        labels = [lb for _, lb in opts]
        for attr, cur_attr, var in (('rec_acct_cb', 'rec_acct', self.rec_acct_var),
                                    ('search_acct_cb', 'search_acct', self.search_acct_var)):
            cb = getattr(self, attr, None)
            if cb is None:
                continue
            cur = getattr(self, cur_attr, '')
            if cur not in keys:
                cur = ''
                setattr(self, cur_attr, '')
            try:
                cb['values'] = labels
                cb.current(keys.index(cur))
                var.set(labels[keys.index(cur)])
            except Exception:
                pass

    def _on_brow(self, _e=None):
        idx = self.brow_cb.current()
        accs = self._acct_list or []
        if not (0 <= idx < len(accs)):
            return
        acc = accs[idx]
        with self.m.lock:
            st = _st(self.m)
            st['settings']['target_monitor_key'] = acc['key']
            st['settings']['target_acct'] = acc['acct']
            st['settings']['target_browser_id'] = acc['bid']
        try:
            self.m.save_snapshot()
        except Exception:
            pass
        self.set_status('目标账号已切换：%s（计划采样 / 采集 / 执行都使用该账号在直播间设置里勾选的网页）' % acc['label'])
        self.refresh_monitor()
        self.refresh_records()
        self.refresh_search()
        self.refresh_queue()

    def _on_mon_scope(self, _e=None):
        self.mon_scope = 'all' if self.mon_scope_var.get() == '全部账号' else 'target'
        self.refresh_monitor()

    def _on_rec_acct(self, _e=None):
        opts = self._acct_options()
        idx = self.rec_acct_cb.current()
        self.rec_acct = opts[idx][0] if 0 <= idx < len(opts) else ''
        self.refresh_records()

    def _on_search_acct(self, _e=None):
        opts = self._acct_options()
        idx = self.search_acct_cb.current()
        self.search_acct = opts[idx][0] if 0 <= idx < len(opts) else ''
        self.refresh_search()

    @staticmethod
    def _mode_text(p):
        try:
            mode, opt = plan_rebuild_kind(p)
        except Exception:
            mode, opt = 'cost', 'roi'
        if mode == 'volume':
            return '放量'
        return '控成本ROI' if opt == 'roi' else '控成本出价'

    def _plan_in_target(self, p, tgt):
        if not tgt:
            return False
        if str(p.get('browserId') or '') != str(tgt.get('bid') or ''):
            return False
        if p.get('monitorKey') and p.get('monitorKey') == tgt.get('key'):
            return True
        ak = str(p.get('accountKey') or '')
        if ak == str(tgt.get('acct') or ''):
            return True
        aa = str(tgt.get('aavid') or '')
        return bool(aa and ak in ('id:' + aa, 'a:' + aa))

    def refresh_monitor(self):
        m = self.m
        try:
            now = _now_ms()
            with m.lock:
                st = _st(m)
                cfg = mon_config(st['settings']['monitor'])
                plans_all = [dict(p) for p in st['monitor']['plans'].values()]
                last_sample = int(st.get('lastSampleAt') or 0)
                last_err = st.get('lastSampleErr') or ''
                enabled = bool(cfg.get('enabled', True))
            tgt = target_account(m)
            self._mon_checked &= set(p.get('k') for p in plans_all)
            plans = plans_all
            if self.mon_scope == 'target':
                plans = [p for p in plans_all if self._plan_in_target(p, tgt)]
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
                      'budget': '预算跑完/暂停', 'gone': '已暂停·消失', 'other': '已忽略/已重建'}
            for k, lb in self.mon_cards.items():
                cur = (self.mon_filter == k)
                lb.configure(text='%s %d' % (labels.get(k, k), counts.get(k, 0)),
                             bg=(m.BRAND if cur else m.SURFACE2), fg=('#FFFFFF' if cur else m.MUTED))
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
            self._mon_shown = []
            for i, p in enumerate(rows):
                iid = 'm%d' % i
                k = p.get('k')
                self._mon_map[iid] = k
                self._mon_shown.append(k)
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
                    ('☑' if k in self._mon_checked else '☐'),
                    ('已暂停(消失)' if p.get('gone') else mon_status_label(p.get('st'))),
                    p.get('name') or p.get('id') or '',
                    p.get('accountName') or '',
                    self._mode_text(p),
                    mon_speed_text(p.get('speed')),
                    mon_speed_text(p.get('peak')),
                    ('%.2f' % _numf(p.get('lastDelta'), 0)),
                    ('%g' % _numf(p.get('budget'), 0)) if _numf(p.get('budget'), 0) > 0 else '-',
                    ('%g' % p['lastBid']) if p.get('lastBid') is not None else '-',
                    ('%g' % roi_v) if roi_v is not None else '-',
                    _compact_remain(rm),
                    prefix + note,
                )
                g = groups.get(k) or 'pending'
                tag = g if g in ('dead', 'slow', 'pending', 'normal') else 'gray'
                tree.insert('', 'end', iid=iid, values=vals, tags=(tag,))
            if keep and keep in self._mon_map:
                try:
                    tree.selection_set(keep)
                except Exception:
                    pass
            tip = ('%s · %ds联动 · %d分窗口 · 慢线%d%% · 停流%d分 · 门槛%g元/时'
                   % ('监控已启用' if enabled else '监控已关闭', cfg['intervalSec'], cfg['windowMin'],
                      _js_round(cfg['slowRatio'] * 100), cfg['deadMin'], cfg['minPeak']))
            if last_sample:
                tip += ' · 上次采样 ' + _fmt_time(last_sample)
            if last_err:
                tip += ' · 上次失败：' + last_err[:40]
            self.mon_tip.configure(text=tip)
        except Exception:
            try:
                self.m.write_crash_log('assistant refresh_monitor:\n' + traceback.format_exc())
            except Exception:
                pass

    def set_mon_filter(self, key):
        self.mon_filter = key
        self.refresh_monitor()

    # ── 勾选 / 右键菜单 ──
    def _on_mon_click(self, e):
        tree = self.tree_mon
        try:
            if tree.identify_region(e.x, e.y) not in ('cell', 'tree'):
                return None
            if tree.identify_column(e.x) != '#1':
                return None
            iid = tree.identify_row(e.y)
            k = self._mon_map.get(iid) if iid else None
            if not k:
                return None
            if k in self._mon_checked:
                self._mon_checked.discard(k)
            else:
                self._mon_checked.add(k)
            vals = list(tree.item(iid, 'values'))
            if vals:
                vals[0] = '☑' if k in self._mon_checked else '☐'
                tree.item(iid, values=vals)
            return 'break'
        except Exception:
            return None

    def _on_mon_dbl(self, e):
        try:
            if self.tree_mon.identify_column(e.x) == '#1':
                return 'break'
        except Exception:
            pass
        self.act_mark()

    def _target_plan_keys(self, click_key=None):
        valid = set(self._mon_shown)
        with self.m.lock:
            valid |= set((_st(self.m)['monitor']['plans'] or {}).keys())
        checked = [k for k in self._mon_shown if k in self._mon_checked and k in valid]
        checked += [k for k in self._mon_checked if k not in self._mon_shown and k in valid]
        if click_key:
            if click_key in self._mon_checked:
                return (checked or [click_key])
            return [click_key]
        return checked

    def _on_mon_menu(self, e):
        tree = self.tree_mon
        iid = tree.identify_row(e.y)
        if not iid:
            return
        try:
            tree.selection_set(iid)
        except Exception:
            pass
        k = self._mon_map.get(iid)
        keys = self._target_plan_keys(k)
        if not keys:
            return
        m = self.m
        menu = tk.Menu(self, tearoff=0, bg='#FFFFFF', fg=m.TEXT, activebackground=m.BRAND_SOFT,
                       activeforeground=m.TEXT, font=(m.F_UI, 9), bd=0, relief='flat')
        menu.add_command(label='重建所选计划（按原类型同名同值 → 追投队列）  [%d]' % len(keys),
                         command=lambda ks=keys: self.act_rebuild(ks))
        menu.add_separator()
        menu.add_command(label='删除所选计划（仅从监控列表移除）  [%d]' % len(keys),
                         command=lambda ks=keys: self.act_delete_plans(ks))
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def act_check_all(self):
        for k in self._mon_shown:
            self._mon_checked.add(k)
        self.refresh_monitor()
        self.set_status('已勾选当前列表 %d 条计划；右键可批量重建 / 删除' % len(self._mon_shown))

    def act_uncheck_all(self):
        self._mon_checked.clear()
        self.refresh_monitor()
        self.set_status('已取消全部勾选')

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
                if self.rec_acct and str(rec.get('accountKey') or '') != self.rec_acct:
                    continue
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
                res = search_records(st, ids, 'all' if self.search_all.get() else 'any', account=self.search_acct)
            for i, item in enumerate(res):
                rec = item['record']
                f = rec.get('fields') or {}
                vals = ('，'.join(item['matched'])[:120], rec.get('name') or '', rec.get('accountName') or '',
                        clean_number(f.get('budget')) or '-', clean_number(f.get('roi')) or clean_number(f.get('roi1h')) or '-',
                        clean_number(f.get('bid')) or '-', rec.get('planId') or '-')
                tree.insert('', 'end', iid='s%d' % i, values=vals)
            self.search_info.configure(text='命中 %d 条任务（输入 %d 个素材ID，%s%s）' % (
                len(res), len(ids), '交集' if self.search_all.get() else '任一命中',
                ('，账号：' + self.search_acct_var.get()) if self.search_acct else ''))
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
                    mtxt = '控成本ROI' if q.get('optimize') == 'roi' else '控成本出价'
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

    def act_rebuild(self, keys=None):
        """重建所选计划：按每条计划原本的 放量 / 控成本ROI / 控成本出价 + 原计划名称、原值 加入追投队列。"""
        if keys is None:
            keys = self._target_plan_keys()
        elif isinstance(keys, str):
            keys = [keys]
        keys = list(keys or [])
        if not keys:
            self.set_status('先勾选要重建的计划（第一列 ☐ → ☑），或右键某一行选「重建所选计划」', warn=True)
            return []
        ok = []
        errs = []
        for k in keys:
            q, msg = rebuild_plan(self.m, k)
            if q is not None:
                ok.append(q)
            else:
                errs.append(msg or '重建失败')
        if ok:
            names = '、'.join('%s（%s）' % ((q.get('name') or '')[:16], '放量' if q.get('mode') == 'volume' else ('控成本·' + ('ROI' if q.get('optimize') == 'roi' else '出价'))) for q in ok[:6])
            _log(self.m, 'info', '按原类型重建计划 · 已加入追投队列 %d 条' % len(ok),
                 names + (' 等' if len(ok) > 6 else '') + '；同名同值（预算 / ROI 或出价 / 时长），只入队，到「追投队列」执行（不会自动提交）')
            self.m.save_snapshot()
        if errs:
            _log(self.m, 'warn', '部分计划重建未加入队列', '；'.join(errs[:6]))
        self.refresh_monitor()
        self.refresh_queue()
        self.refresh_logs()
        if ok and not errs:
            self.set_status('已按原类型同名重建 %d 条计划并加入追投队列（到「追投队列」页执行，绝不自动提交）' % len(ok))
        elif ok:
            self.set_status('已重建 %d 条并加入队列；%d 条未加入：%s' % (len(ok), len(errs), errs[0][:80]), warn=True)
        else:
            self.set_status('重建未加入队列：' + (errs[0] if errs else '失败')[:140], warn=True)
        return ok

    def act_delete_plans(self, keys=None):
        """删除所选计划：仅从本软件「计划监控」列表移除，不动千川页面、不删任务记录。"""
        if keys is None:
            keys = self._target_plan_keys()
        elif isinstance(keys, str):
            keys = [keys]
        keys = list(keys or [])
        if not keys:
            self.set_status('先勾选要删除的计划（第一列 ☐ → ☑），或右键某一行选「删除所选计划」', warn=True)
            return []
        names = []
        with self.m.lock:
            plans = _st(self.m)['monitor']['plans']
            for k in keys:
                p = plans.get(k)
                if p:
                    names.append(p.get('name') or p.get('id') or str(k))
        if not names:
            self.set_status('所选计划已不在监控列表里', warn=True)
            return []
        sample = '、'.join(x[:18] for x in names[:5]) + (' 等' if len(names) > 5 else '')
        if not messagebox.askyesno('删除所选计划',
                                   '从「计划监控」列表移除所选 %d 条计划？\n%s\n\n只删除本软件的监控记录：不动千川页面、不删任务记录（任务记录可在「任务记录」页单独删除）。' % (len(names), sample),
                                   parent=self):
            return []
        removed = delete_plans(self.m, keys)
        for k in keys:
            self._mon_checked.discard(k)
        if removed:
            _log(self.m, 'info', '删除计划（仅从监控列表移除）', '、'.join(removed[:8]) + (' 等 %d 条' % len(removed) if len(removed) > 8 else ''))
        self.refresh_monitor()
        self.refresh_logs()
        self.set_status('已从计划监控列表移除 %d 条计划（未改动千川页面）' % len(removed))
        return removed

    def act_clear_mon(self):
        if not messagebox.askyesno('清空监控', '清空「计划监控」里的全部计划与采样数据？\n（不影响任务记录与追投队列）', parent=self):
            return
        with self.m.lock:
            st = _st(self.m)
            st['monitor'] = {'plans': {}, 'byAcc': {}}
        self._mon_checked.clear()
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
            self.refresh_browsers()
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
    _sync_theme(mod)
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
