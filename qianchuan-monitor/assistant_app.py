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
        # v1.16.0：按直播间（monitor key）的追投计划扫描结果 + 重建 / 暂停任务队列
        'rooms': {}, 'jobs': [], 'jobSeq': 0,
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
    rooms = raw.get('rooms') if isinstance(raw.get('rooms'), dict) else {}
    for mk, rv in rooms.items():
        if not isinstance(rv, dict):
            continue
        rr = {'plans': {}, 'lastScanAt': int(_numf(rv.get('lastScanAt'), 0)), 'lastScanErr': str(rv.get('lastScanErr') or ''),
              'autoScan': rv.get('autoScan', True) is not False, 'scanPendingAt': 0,
              'lastRemoved': [str(x) for x in (rv.get('lastRemoved') or [])][:30]}
        pl = rv.get('plans') if isinstance(rv.get('plans'), dict) else {}
        for pk, p in pl.items():
            if isinstance(p, dict):
                pp = dict(p); pp['k'] = str(pk)
                pp['materials'] = [dict(x) for x in (p.get('materials') or []) if isinstance(x, dict)][:300]
                pp['materialIds'] = [str(x) for x in (p.get('materialIds') or []) if str(x)][:300]
                rr['plans'][str(pk)] = pp
        st['rooms'][str(mk)] = rr
    st['jobs'] = [dict(j) for j in (raw.get('jobs') or []) if isinstance(j, dict)][-200:]
    st['jobSeq'] = int(_numf(raw.get('jobSeq'), 0))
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
        if kind == 'planScan':
            mon_key = str(pend.get('monitor') or '')
            label = str(pend.get('label') or '')
            if ok and res and res.get('ok'):
                info = apply_plan_scan(m, mon_key, res, bool(pend.get('detail')))
                extra = ('，剔除已消失计划 %d 条：%s' % (len(info['removed']), '、'.join(info['removed'][:6]) + (' 等' if len(info['removed']) > 6 else ''))) if info.get('removed') else ''
                _log(m, 'ok', '计划扫描 · %s' % label, '扫描到 %d 条计划%s' % (info['count'], extra))
                if info.get('removed'):
                    _log(m, 'info', '剔除已消失计划 · %s' % label, '、'.join(info['removed'][:10]) + (' 等 %d 条' % len(info['removed']) if len(info['removed']) > 10 else ''))
                if win is not None:
                    try:
                        win.refresh_all()
                        win.set_status('扫描完成：%d 条计划%s%s' % (info['count'], ('，剔除已消失 %d 条' % len(info['removed'])) if info.get('removed') else '', '' if pend.get('detail') else '（快速同步）'))
                    except Exception:
                        pass
            else:
                raw_err = err or ((res or {}).get('error') if isinstance(res, dict) else '') or '扫描失败'
                msg = _scan_err_text(raw_err)
                with m.lock:
                    r2 = _room_state(_st(m), mon_key)
                    r2['lastScanErr'] = msg
                    r2['scanPendingAt'] = 0
                _log(m, 'warn', '计划扫描失败 · %s' % label, msg)
                if win is not None:
                    try:
                        win.refresh_all(); win.set_status('扫描失败：' + msg, warn=True)
                    except Exception:
                        pass
            m.save_snapshot()
            return

        if kind == 'rebuildInvest':
            jid = str(pend.get('jobId') or '')
            mon_key = str(pend.get('monitor') or '')
            plan_key = str(pend.get('planKey') or '')
            plan_name = str(pend.get('label') or '')
            with m.lock:
                st = _st(m)
                job = next((x for x in (st.get('jobs') or []) if x.get('jid') == jid), None)
                if job is not None:
                    plan_name = plan_name or job.get('planName') or ''
                    job['updatedAt'] = now
            ok_done = False
            note = ''
            filled_txt = ''
            if not ok:
                note = _err_text(err, '重建失败')
            elif not res:
                note = '页面没有返回结果'
            elif res.get('aborted'):
                note = str(res.get('reason') or '素材勾选未全部生效，未点追投')
            else:
                r2 = res.get('res') if isinstance(res.get('res'), dict) else None
                if r2 and r2.get('ok') and r2.get('submitClicked'):
                    ok_done = True
                    filled_txt = '；'.join('%s=%s' % (f.get('label'), f.get('actual')) for f in (r2.get('filled') or []))
                else:
                    if r2:
                        note = str(r2.get('error') or '') or ('；'.join(r2.get('warnings') or []) or ('缺失：' + '、'.join(r2.get('missingFields') or []))) or ('填写字段：' + '、'.join(r2.get('missingValues') or []))
                        if r2.get('ok') and not r2.get('submitClicked'):
                            note = '数据已填好但提交未确认（页面没有出现提交成功确认）'
                    note = note or '重建未提交'
            if ok_done:
                with m.lock:
                    st = _st(m)
                    job = next((x for x in (st.get('jobs') or []) if x.get('jid') == jid), None)
                    action = (job or {}).get('action') or 'rebuild'
                    if job is not None:
                        if action == 'rebuild_pause':
                            job['status'] = 'queued'; job['stage'] = 'pause'
                            job['note'] = '重建已提交，接着暂停原计划…'
                        else:
                            job['status'] = 'done'; job['stage'] = 'rebuild'; job['note'] = '已重建并提交'
                    room = _room_state(st, mon_key)
                    pp = (room.get('plans') or {}).get(plan_key)
                    if pp is not None:
                        pp['rebuiltAt'] = now
                        pp['lastMsg'] = '已重建并提交' + (('（%s）' % filled_txt[:80]) if filled_txt else '')
                _log(m, 'ok', '重建计划已提交 · %s' % plan_name, filled_txt or '已在素材页勾选原素材 → 追投 → 填数 → 提交')
                if win is not None:
                    try:
                        win.refresh_plans(); win.set_status('已重建并提交：%s%s' % (plan_name[:20], '，接着暂停原计划…' if action == 'rebuild_pause' else ''))
                    except Exception:
                        pass
            else:
                with m.lock:
                    st = _st(m)
                    job = next((x for x in (st.get('jobs') or []) if x.get('jid') == jid), None)
                    if job is not None:
                        job['status'] = 'failed'; job['note'] = str(note or '重建失败')[:200]; job['updatedAt'] = now
                _log(m, 'warn', '重建计划失败 · %s' % plan_name, str(note or '重建失败')[:240])
                if win is not None:
                    try:
                        win.refresh_plans(); win.set_status('重建失败：%s（%s）' % (plan_name[:16], str(note or '')[:80]), warn=True)
                    except Exception:
                        pass
            m.save_snapshot()
            return

        if kind == 'pausePlans':
            jid = str(pend.get('jobId') or '')
            mon_key = str(pend.get('monitor') or '')
            for name_pl in pend.get('label', '').split('、'):
                pass
            results = (res.get('results') if isinstance(res, dict) and isinstance(res.get('results'), list) else [])
            if not ok or not results:
                msg = _err_text(err or ((res or {}).get('error') if isinstance(res, dict) else ''), '暂停失败')
                with m.lock:
                    st = _st(m)
                    job = next((x for x in (st.get('jobs') or []) if x.get('jid') == jid), None)
                    if job is not None:
                        job['status'] = 'failed'; job['note'] = msg[:200]; job['updatedAt'] = now
                _log(m, 'warn', '暂停计划失败', msg)
                if win is not None:
                    try:
                        win.refresh_plans(); win.set_status('暂停失败：' + msg[:120], warn=True)
                    except Exception:
                        pass
                m.save_snapshot()
                return
            ok_names = []; fail_msgs = []
            with m.lock:
                st = _st(m)
                room = _room_state(st, mon_key)
                plans = room.get('plans') or {}
                for rr in results:
                    nm = str(rr.get('name') or ''); pid = str(rr.get('planId') or rr.get('id') or '')
                    hit = None
                    for pp in plans.values():
                        if (pid and str(pp.get('planId') or '') == pid) or (nm and name_key(pp.get('name') or '') == name_key(nm)):
                            hit = pp; break
                    if rr.get('ok'):
                        if hit is not None:
                            hit['pausedByUser'] = True
                            hit['statusText'] = '已暂停'
                            hit['statusKind'] = 'paused'
                            hit['lastMsg'] = '已在页面暂停' + ('（原本已暂停）' if rr.get('already') else '')
                        ok_names.append(hit.get('name') if hit is not None else (nm or pid))
                    else:
                        fail_msgs.append('%s：%s' % (nm or pid or '计划', rr.get('error') or '暂停失败'))
                job = next((x for x in (st.get('jobs') or []) if x.get('jid') == jid), None)
                if job is not None:
                    if fail_msgs and not ok_names:
                        job['status'] = 'failed'; job['note'] = '；'.join(fail_msgs)[:200]
                    elif fail_msgs:
                        job['status'] = 'failed'; job['note'] = ('已暂停 %d 条；失败：' % len(ok_names)) + '；'.join(fail_msgs)[:160]
                    else:
                        job['status'] = 'done'; job['note'] = '已暂停 %d 条' % len(ok_names)
                    job['updatedAt'] = now
            if ok_names:
                _log(m, 'ok', '暂停计划 · 已暂停 %d 条' % len(ok_names), '、'.join(ok_names[:8]) + (' 等' if len(ok_names) > 8 else ''))
            if fail_msgs:
                _log(m, 'warn', '部分计划暂停失败', '；'.join(fail_msgs[:6]))
            if win is not None:
                try:
                    win.refresh_plans()
                    win.set_status(('已暂停 %d 条计划' % len(ok_names)) + (('；失败：' + '；'.join(fail_msgs[:2])) if fail_msgs else '') if ok_names else ('暂停失败：' + '；'.join(fail_msgs[:2])), warn=not ok_names)
                except Exception:
                    pass
            m.save_snapshot()
            return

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
    """主界面每 1 秒调用：处理重建 / 暂停任务队列（一次只发一条页面指令，按顺序执行）。"""
    try:
        now = time.time()
        job = None
        with m.lock:
            st = m.store.get('assistant')
            if not isinstance(st, dict):
                return
            pend = m.store.get('asst_pending') or {}
            if any(p.get('kind') in ('rebuildInvest', 'pausePlans') and now - p.get('ts', 0) < 150 for p in pend.values()):
                return
            jobs = st.get('jobs') if isinstance(st.get('jobs'), list) else []
            # 超时保护：running 超过 150 秒未回传 → 记为失败，继续后面的
            for j in jobs:
                if j.get('status') == 'running' and now - float(j.get('updatedAt') or 0) / 1000.0 > 150:
                    j['status'] = 'failed'; j['note'] = '页面响应超时（150 秒未回传）'; j['updatedAt'] = _now_ms()
            job = next((j for j in jobs if j.get('status') == 'queued'), None)
            if job is None:
                return
            jid = job.get('jid')
        _start_job(app, m, jid)
    except Exception:
        try:
            m.write_crash_log('assistant auto_tick:\n' + traceback.format_exc())
        except Exception:
            pass


def _plan_scan_kind(p):
    q = {'modeText': p.get('modeText') or '', 'goalText': p.get('goalText') or '',
         'lastRoi': p.get('roi'), 'lastRoi1h': p.get('roi1h'), 'lastBid': p.get('bid')}
    return plan_rebuild_kind(q)


def scan_plan_kind(p):
    return _plan_scan_kind(p or {})


def _raw_by_key(raw, *keys):
    for k, v in (raw or {}).items():
        ks = str(k)
        for want in keys:
            if callable(want):
                if want(ks):
                    return v
            elif ks == want or want in ks:
                return v
    return ''


def _plan_from_scan(rec, mat_map, now):
    """把一次扫描到的记录（QFDom.scanPage record）转成新助手计划条目。"""
    rec = rec if isinstance(rec, dict) else {}
    fields = rec.get('fields') if isinstance(rec.get('fields'), dict) else {}
    raw = rec.get('raw') if isinstance(rec.get('raw'), dict) else {}
    name = str(rec.get('name') or fields.get('planName') or '').strip()
    pid = str(rec.get('planId') or fields.get('planId') or '').strip()
    rid = str(rec.get('id') or pid or ('name:' + name))
    k = ('p:' + pid) if pid else ('n:' + name_key(name))
    modeText = str(fields.get('chaseMode') or fields.get('deliveryMode') or '').strip()
    if not modeText:
        mv = _raw_by_key(raw, '追投方式', '追投类型', '投放方式', '投放类型')
        if mv and norm(mv) not in ('-', '--'):
            modeText = norm(mv)
    goalText = str(fields.get('conversionGoal') or '').strip()
    if not goalText:
        gv = _raw_by_key(raw, '优化目标', '转化目标')
        if gv and norm(gv) not in ('-', '--'):
            goalText = norm(gv)
    durText = str(fields.get('duration') or '').strip()
    if not durText:
        dv = _raw_by_key(raw, '追投时长', '调控时长')
        if dv and norm(dv) not in ('-', '--'):
            durText = norm(dv)

    def numf(v, alt_keys=()):
        if v is not None and str(v).strip() not in ('', '-', '--'):
            x = mon_num(v)
            if x is not None:
                return x
        for kk in alt_keys:
            vv = _raw_by_key(raw, kk)
            if vv and norm(vv) not in ('-', '--'):
                x = mon_num(vv)
                if x is not None:
                    return x
        return None
    budget = numf(fields.get('budget'), ('调控预算', '预算'))
    bid = numf(fields.get('bid'), ('出价',))
    roi = numf(fields.get('roi'), ('支付ROI目标', 'ROI目标'))
    roi1h = numf(fields.get('roi1h'), ('1小时净成交ROI目标', '1小时ROI目标'))
    cost = None
    for kk, vv in raw.items():
        ks = str(kk)
        if '消耗' in ks and not any(x in ks.lower() for x in ('roi', '成本', '率', '订单', '成交')):
            cost = mon_num(vv)
            if cost is not None:
                break
    statusText = str(fields.get('status') or '').strip()
    if not statusText:
        sv = _raw_by_key(raw, '状态')
        statusText = norm(sv) if sv else ''
    mm = mat_map.get(rid) or mat_map.get(pid) or mat_map.get(name_key(name)) or {}
    items = []
    for it in (mm.get('items') or []):
        if isinstance(it, dict) and it.get('id'):
            items.append({'id': str(it.get('id')), 'name': str(it.get('name') or '')[:120]})
    ids = [str(x) for x in (mm.get('ids') or rec.get('materialIds') or []) if str(x)]
    if not items and ids:
        items = [{'id': x, 'name': ''} for x in ids]
    if not ids and items:
        ids = [x['id'] for x in items]
    mcount = int(_numf(rec.get('materialCount'), len(ids) or 0))
    return {'k': k, 'id': rid, 'planId': pid, 'name': name or pid or '未命名计划',
            'statusText': statusText[:24], 'statusKind': mon_status_kind(statusText),
            'modeText': modeText[:40], 'goalText': goalText[:40], 'durationText': durText[:60],
            'budget': budget, 'bid': bid, 'roi': roi, 'roi1h': roi1h, 'cost': cost,
            'materialCount': max(mcount, len(ids)), 'materialIds': ids[:300], 'materials': items[:300],
            'materialError': str(mm.get('error') or '')[:120], 'matSource': str(mm.get('source') or ''),
            'updatedAt': now, 'pausedByUser': False, 'rebuiltAt': 0, 'lastMsg': ''}


def apply_plan_scan(m, mon_key, res, detail=True):
    """把一次计划扫描结果写入该直播间：新计划列表替换旧列表，已消失的剔除并记录。"""
    now = _now_ms()
    res = res if isinstance(res, dict) else {}
    recs = res.get('records') if isinstance(res.get('records'), list) else []
    mat_map = {}
    for x in (res.get('materials') or []):
        if not isinstance(x, dict):
            continue
        for kk in (str(x.get('id') or ''), str(x.get('planId') or ''), name_key(x.get('name') or '')):
            if kk:
                mat_map[kk] = x
    new = {}
    for rec in recs:
        try:
            p = _plan_from_scan(rec, mat_map, now)
        except Exception:
            continue
        if not p['planId'] and not p['name']:
            continue
        new[p['k']] = p
    with m.lock:
        st = _st(m)
        room = _room_state(st, mon_key)
        old = room.get('plans') if isinstance(room.get('plans'), dict) else {}
        for k, p in new.items():
            op = old.get(k)
            if op:
                p['pausedByUser'] = bool(op.get('pausedByUser'))
                p['rebuiltAt'] = int(op.get('rebuiltAt') or 0)
                p['lastMsg'] = str(op.get('lastMsg') or '')
        removed = []
        for k, op in old.items():
            if k not in new:
                removed.append(op.get('name') or op.get('id') or str(k))
        room['plans'] = new
        room['lastScanAt'] = now
        room['lastScanErr'] = ''
        room['scanPendingAt'] = 0
        room['lastRemoved'] = removed[:30]
    return {'count': len(new), 'removed': removed}


def _room_state(st, mon_key):
    rooms = st.setdefault('rooms', {})
    r = rooms.get(mon_key)
    if not isinstance(r, dict):
        r = {'plans': {}, 'lastScanAt': 0, 'lastScanErr': '', 'autoScan': True, 'scanPendingAt': 0, 'lastRemoved': []}
        rooms[mon_key] = r
    r.setdefault('plans', {})
    r.setdefault('lastScanAt', 0)
    r.setdefault('lastScanErr', '')
    r.setdefault('autoScan', True)
    r.setdefault('scanPendingAt', 0)
    r.setdefault('lastRemoved', [])
    return r


def room_state(m, mon_key):
    with m.lock:
        return json.loads(json.dumps(_room_state(_st(m), mon_key), ensure_ascii=False))


def _scan_err_text(emsg):
    e = str(emsg or '')
    mp = {'no-bound-monitor-tab': '该直播间还没有绑定调控页（追投页）—— 请在主页卡片「设置」里勾选绑定调控页标签',
          'no-bound-tab': '该直播间还没有绑定任何标签页 —— 请在主页卡片「设置」里勾选绑定',
          'no-material-tab': '该直播间还没有绑定素材页 —— 请在主页卡片「设置」里勾选绑定素材页（素材列表页）',
          'no-account-tab': '该账号没有打开的千川标签页',
          'no-ticked-page': '目标账号勾选的监控网页都未打开',
          'assistant-not-ready': '页面桥还没就绪，请在千川页面按 F5 刷新后再试'}
    if e in mp:
        return mp[e]
    return _err_text(e, '操作失败')


def request_plan_scan(app, m, mon_key, detail=True, manual=True):
    """一键扫描 / 同步 / 自动扫描：在该直播间绑定的「调控页（追投页）」上扫描追投计划（含素材明细）。"""
    with m.lock:
        st = _st(m)
        mon = (m.store.get('monitors') or {}).get(mon_key)
        if not isinstance(mon, dict):
            return None
        room = _room_state(st, mon_key)
        now_ms = _now_ms()
        if room.get('scanPendingAt') and now_ms - int(room.get('scanPendingAt') or 0) < 35000:
            if manual:
                w = _win(app)
                if w:
                    w.set_status('正在扫描中，请稍候…')
            return None
        room['scanPendingAt'] = now_ms
        room['lastScanErr'] = ''
        acct = str(mon.get('acct') or '')
        bid = str(mon.get('browser_id') or '')
        try:
            label = m.mon_display(mon) or ''
        except Exception:
            label = str(mon.get('name') or '')
        bts = m.effective_bound_tabs(mon)
        prim = next((x for x in bts if x.get('kind') == 'monitor'), None)
        tab_id = int(prim['tab_id']) if prim else None
        has_ctrl = bool(prim)
    if not has_ctrl:
        with m.lock:
            _room_state(_st(m), mon_key)['scanPendingAt'] = 0
        if manual:
            msg = '该直播间还没有绑定调控页（追投页）—— 请在主页卡片「设置」里勾选绑定调控页标签后再扫描'
            _log(m, 'warn', '计划扫描未发送', msg)
            w = _win(app)
            if w:
                w.set_status(msg, warn=True)
        return None
    args = {'settings': {}, 'all': True, 'detail': bool(detail), 'timeout': (1400 if detail else 900), 'apiMs': 120,
            'acct': acct, 'monitor': mon_key, 'bound_url': str(mon.get('bind_url') or '')}
    rid, msg = enqueue_run(m, 'scanWithMaterials', args, browser_id=bid, tab_id=tab_id, kind='planScan',
                           meta={'label': label, 'monitor': mon_key, 'acct': acct, 'detail': bool(detail)},
                           manual=manual, max_ms=(180000 if detail else 90000))
    if rid is None:
        with m.lock:
            r2 = _room_state(_st(m), mon_key); r2['scanPendingAt'] = 0; r2['lastScanErr'] = msg
        if manual:
            _log(m, 'warn', '计划扫描未发送', msg)
            w = _win(app)
            if w:
                w.set_status('扫描未发送：' + msg, warn=True)
        return None
    if manual:
        _log(m, 'info', '开始扫描追投计划 · %s' % label,
             '在绑定的调控页 %s 扫描计划%s' % (('#%s' % (next((x.get('tab_no') or '?' if False else ''),) or '')) if False else '', '（含素材明细）' if detail else '（快速同步）'))
        w = _win(app)
        if w:
            w.set_status('正在扫描绑定的调控页（追投页）…%s' % ('包含计划内素材明细，可能需要几十秒' if detail else '快速同步计划列表'))
    return rid


def on_monitor_report(m, mon_key):
    """监控页刷新并上报后：自动扫描该直播间的追投计划（剔除已消失计划）。"""
    try:
        with m.lock:
            st = m.store.get('assistant')
            if not isinstance(st, dict):
                return
            room = _room_state(st, mon_key)
            if room.get('autoScan', True) is False:
                return
            pend = int(room.get('scanPendingAt') or 0)
            if pend and _now_ms() - pend < 45000:
                return
            mon = (m.store.get('monitors') or {}).get(mon_key)
            if not isinstance(mon, dict) or not m.mon_is_online(mon):
                return
            if not any(x.get('kind') == 'monitor' for x in m.effective_bound_tabs(mon)):
                return
        request_plan_scan(None, m, mon_key, detail=False, manual=False)
    except Exception:
        try:
            m.write_crash_log('on_monitor_report:\n' + traceback.format_exc())
        except Exception:
            pass


def queue_jobs(m, mon_key, plan_keys, action):
    """把重建 / 重建并暂停 / 暂停 加入任务队列（一次只执行一条，不并发点页面）。返回新增任务数。"""
    action = action if action in ('rebuild', 'rebuild_pause', 'pause') else 'rebuild'
    added = 0
    with m.lock:
        st = _st(m)
        room = _room_state(st, mon_key)
        plans = room.get('plans') or {}
        jobs = st.setdefault('jobs', [])
        for k in list(plan_keys or []):
            p = plans.get(k)
            if not p:
                continue
            if any(j.get('monKey') == mon_key and j.get('planKey') == k and j.get('action') == action
                   and j.get('status') in ('queued', 'running') for j in jobs):
                continue
            st['jobSeq'] = int(st.get('jobSeq') or 0) + 1
            jobs.append({'jid': 'j%d' % st['jobSeq'], 'monKey': mon_key, 'planKey': k, 'planName': p.get('name') or '',
                         'action': action, 'stage': '', 'status': 'queued', 'note': '', 'createdAt': _now_ms(), 'updatedAt': _now_ms()})
            added += 1
        jobs[:] = jobs[-200:]
    if added:
        try:
            m.save_snapshot()
        except Exception:
            pass
    return added


def _job_fail(m, jid, note, win=None):
    with m.lock:
        st = _st(m)
        j = next((x for x in (st.get('jobs') or []) if x.get('jid') == jid), None)
        if j:
            j['status'] = 'failed'; j['note'] = str(note or '失败')[:200]; j['updatedAt'] = _now_ms()
        return dict(j or {})


def _start_job(app, m, jid):
    """发起队列里第一条待执行任务（由 auto_tick 调用）。"""
    with m.lock:
        st = _st(m)
        jobs = st.get('jobs') or []
        job = next((j for j in jobs if j.get('jid') == jid), None)
        if job is None or job.get('status') != 'queued':
            return
        mon_key = str(job.get('monKey') or '')
        mon = (m.store.get('monitors') or {}).get(mon_key)
        if not isinstance(mon, dict):
            job['status'] = 'failed'; job['note'] = '直播间已不存在'; job['updatedAt'] = _now_ms(); return
        if not m.mon_is_online(mon):
            job['status'] = 'failed'; job['note'] = '该直播间浏览器不在线'; job['updatedAt'] = _now_ms(); return
        room = _room_state(st, mon_key)
        p = (room.get('plans') or {}).get(job.get('planKey'))
        if not p:
            job['status'] = 'failed'; job['note'] = '计划已不在列表中'; job['updatedAt'] = _now_ms(); return
        action = job.get('action') or 'rebuild'
        stage = job.get('stage') or ''
        acct = str(mon.get('acct') or '')
        label = m.mon_display(mon) or ''
        bts = m.effective_bound_tabs(mon)
        if action == 'pause' or (action == 'rebuild_pause' and stage == 'pause'):
            prim = next((x for x in bts if x.get('kind') == 'monitor'), None)
            if not prim:
                job['status'] = 'failed'; job['note'] = '还没有绑定调控页，无法暂停计划'; job['updatedAt'] = _now_ms(); return
            tab_id = int(prim['tab_id'])
            targets = [{'id': p.get('id') or '', 'planId': p.get('planId') or '', 'name': p.get('name') or ''}]
            job['status'] = 'running'; job['stage'] = 'pause'; job['updatedAt'] = _now_ms()
            fn = 'pausePlans'; args = {'targets': targets, 'monitor': mon_key, 'acct': acct}
            kind = 'pausePlans'; max_ms = 60000
        else:
            bmat = [x for x in bts if x.get('kind') == 'material']
            if not bmat:
                job['status'] = 'failed'; job['note'] = '还没有绑定素材页 —— 请在主页卡片「设置」里勾选绑定素材页（素材列表页）'; job['updatedAt'] = _now_ms(); return
            tab_id = int(bmat[0]['tab_id'])
            ids = list(p.get('materialIds') or [])
            if not ids:
                job['status'] = 'failed'; job['note'] = '该计划没有读到素材ID，请先点「一键扫描（含素材明细）」再重建'; job['updatedAt'] = _now_ms(); return
            mode, opt = _plan_scan_kind(p)
            fields = {'budget': numstr(p.get('budget')) if p.get('budget') is not None else '',
                      'bid': numstr(p.get('bid')) if p.get('bid') is not None else '',
                      'roi': numstr(p.get('roi')) if p.get('roi') is not None else '',
                      'roi1h': numstr(p.get('roi1h')) if p.get('roi1h') is not None else ''}
            md = re.search(r'\d+(?:\.\d+)?', str(p.get('durationText') or ''))
            fields['duration'] = md.group(0) if md else ''
            rec = {'name': p.get('name') or '', 'fields': fields}
            built = build_invest(rec, mode, opt or 'auto', template=None, task_name=p.get('name') or None)
            if mode == 'cost' and built['optimize'] == 'bid' and not built['values'].get('bid'):
                job['status'] = 'failed'; job['note'] = '缺少出价数值，无法重建'; job['updatedAt'] = _now_ms(); return
            if mode == 'cost' and built['optimize'] == 'roi' and not (built['values'].get('roi') or built['values'].get('roi1h')):
                job['status'] = 'failed'; job['note'] = '缺少 ROI 目标数值，无法重建'; job['updatedAt'] = _now_ms(); return
            job['status'] = 'running'; job['stage'] = 'rebuild'; job['updatedAt'] = _now_ms()
            fn = 'invest'; kind = 'rebuildInvest'; max_ms = 240000
            args = {'targetIds': ids, 'mode': mode, 'optimize': built['optimize'],
                    'values': built['values'], 'uncheckExtra': True, 'submit': True,
                    'monitor': mon_key, 'acct': acct, 'bound_url': str(mon.get('bind_url') or '')}
            job['note'] = '正在素材页勾选素材 → 追投 → 填数 → 提交…'
    rid, msg = enqueue_run(m, fn, args, browser_id=str(mon.get('browser_id') or ''), tab_id=tab_id, kind=kind,
                           meta={'jobId': jid, 'monitor': mon_key, 'acct': acct, 'label': label,
                                 'planKey': job.get('planKey')}, manual=True, max_ms=max_ms)
    if rid is None:
        _job_fail(m, jid, '发送指令失败：' + msg)
        _log(m, 'warn', '追投任务未发送 · %s' % (job.get('planName') or ''), msg)
    else:
        _log(m, 'info', ('暂停计划' if kind == 'pausePlans' else '重建计划') + ' · 开始执行',
             '%s（直播间 %s）' % (job.get('planName') or '', label))
    try:
        m.save_snapshot()
    except Exception:
        pass
    w = _win(app)
    if w is not None:
        try:
            w.refresh_plans()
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


def _job_active_for(jobs, plan_key):
    for j in jobs:
        if j.get('planKey') == plan_key and j.get('status') in ('queued', 'running'):
            return j
    return None


class AssistantCenterWindow(tk.Toplevel):
    """v1.16.0 追投助手（单直播间简化版）：从主页直播间卡片点击进入。
    一键扫描绑定的调控页（追投页）计划（含计划内素材明细）、计划列表右键重建 / 重建并暂停、
    自动扫描（监控页刷新后）、手动同步、勾选批量重建 / 批量暂停。"""

    def __init__(self, app, m, mon_key):
        super().__init__(app)
        self.app = app
        self.m = m
        self.mon_key = str(mon_key or '')
        self._alive = True
        self._checked = set()
        self._row_map = {}
        self._sel_key = ''
        self._plans_cache = {}
        self.title('追投助手')
        try:
            m.apply_icon(self)
        except Exception:
            pass
        self.configure(bg=m.BG)
        try:
            m._center_popup(self, app, 1120, 780)
        except Exception:
            self.geometry('1120x780+80+50')
        self.minsize(960, 680)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self._build()
        self.refresh_all()
        self.after(1500, self._tick)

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

    # ── 界面 ──
    def _build(self):
        m = self.m
        head = tk.Frame(self, bg=m.BG)
        head.pack(fill='x', padx=20, pady=(14, 4))
        left = tk.Frame(head, bg=m.BG)
        left.pack(side='left')
        tk.Label(left, text='追投助手', font=(m.F_UI, 16, 'bold'), fg=m.TEXT, bg=m.BG).pack(side='left')
        self.room_var = tk.StringVar(value='')
        self.room_l = tk.Label(left, textvariable=self.room_var, font=(m.F_UI, 13, 'bold'), fg=m.BRAND_D, bg=m.BG)
        self.room_l.pack(side='left', padx=(12, 0))
        right = tk.Frame(head, bg=m.BG)
        right.pack(side='right')
        m._mini_btn(right, '一键扫描（含素材明细）', self.act_scan, primary=True).pack(side='left', padx=(0, 6))
        m._mini_btn(right, '同步计划页面', self.act_sync).pack(side='left', padx=(0, 6))
        m._mini_btn(right, '关闭', self.close).pack(side='left')

        self.info_var = tk.StringVar(value='')
        tk.Label(self, textvariable=self.info_var, font=(m.F_UI, 9), fg=m.MUTED, bg=m.BG,
                 justify='left', anchor='w', wraplength=1050).pack(fill='x', padx=20, pady=(2, 6))

        body = tk.Frame(self, bg=m.SURFACE, highlightbackground=m.LINE, highlightthickness=1)
        body.pack(fill='both', expand=True, padx=16, pady=(0, 8))

        bar = tk.Frame(body, bg=m.SURFACE)
        bar.pack(fill='x', padx=12, pady=(10, 6))
        self.auto_var = tk.BooleanVar(value=True)
        self.auto_cb = tk.Checkbutton(bar, text='自动扫描（监控页刷新后自动扫描并剔除已消失计划）', variable=self.auto_var,
                                      command=self._on_auto, font=(m.F_UI, 9), fg=m.TEXT, bg=m.SURFACE,
                                      activebackground=m.SURFACE, selectcolor=m.SURFACE, highlightthickness=0, bd=0)
        self.auto_cb.pack(side='left')
        m._mini_btn(bar, '批量暂停', self.act_pause_batch, danger=True).pack(side='right', padx=(6, 0))
        self.batch_rebuild_btn = m._mini_btn(bar, '批量重建', self.act_rebuild_batch)
        self.batch_rebuild_btn.pack(side='right', padx=(6, 0))
        m._mini_btn(bar, '取消勾选', self.act_uncheck_all).pack(side='right', padx=(6, 0))
        m._mini_btn(bar, '全选', self.act_check_all).pack(side='right', padx=(6, 0))

        cols = ('sel', 'st', 'name', 'mode', 'budget', 'goal', 'cost', 'mats', 'mat_detail', 'time')
        heads = ('选', '状态', '计划名称', '投放类型', '预算', '出价/ROI', '消耗', '素材数', '素材明细', '更新时间')
        widths = (36, 74, 130, 104, 54, 96, 56, 62, 236, 112)
        tf = tk.Frame(body, bg=m.SURFACE)
        tf.pack(fill='both', expand=True, padx=12, pady=(0, 6))
        self.tree = ttk.Treeview(tf, columns=cols, show='headings', selectmode='browse', height=13, style='Asst.Treeview')
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=(28 if c == 'sel' else 40),
                             anchor=('w' if c in ('name', 'mat_detail') else 'center'),
                             stretch=(c == 'mat_detail'))
        sb = ttk.Scrollbar(tf, orient='vertical', command=self.tree.yview, style='Asst.Vertical.TScrollbar')
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.tag_configure('paused', background='#F1F6F4', foreground='#6B857D')
        self.tree.tag_configure('prot', background='#FFF8E1', foreground='#7A5B00')
        self.tree.tag_configure('slow', background='#FFF5E3', foreground='#A8661B')
        self.tree.bind('<Button-1>', self._on_click)
        self.tree.bind('<Button-3>', self._on_menu)
        self.tree.bind('<<TreeviewSelect>>', self._on_select)

        det = tk.Frame(body, bg=m.SURFACE)
        det.pack(fill='x', padx=12, pady=(0, 8))
        tk.Label(det, text='计划素材明细（选中一条计划查看；右键可重建 / 重建并暂停 / 暂停）',
                 font=(m.F_UI, 9, 'bold'), fg=m.BRAND_D, bg=m.SURFACE).pack(anchor='w')
        dwrap = tk.Frame(det, bg=m.SURFACE, highlightbackground=m.LINE, highlightthickness=1)
        dwrap.pack(fill='x', pady=(3, 0))
        self.detail_txt = tk.Text(dwrap, height=4, font=(m.F_UI, 9), bg='#FBFEFC', fg=m.TEXT, relief='flat',
                                  bd=0, highlightthickness=0, wrap='word', padx=8, pady=6, cursor='arrow')
        dsb = ttk.Scrollbar(dwrap, orient='vertical', command=self.detail_txt.yview, style='Asst.Vertical.TScrollbar')
        self.detail_txt.configure(yscrollcommand=dsb.set)
        dsb.pack(side='right', fill='y')
        self.detail_txt.pack(side='left', fill='both', expand=True)
        self.detail_txt.configure(state='disabled')

        bar2 = tk.Frame(self, bg=m.BG)
        bar2.pack(side='bottom', fill='x', padx=20, pady=(0, 8))
        self.status_l = tk.Label(bar2, text='就绪', font=(m.F_UI, 9), fg=m.MUTED, bg=m.BG, anchor='w')
        self.status_l.pack(side='left', fill='x', expand=True)
        self.tip_l = tk.Label(bar2, text='', font=(m.F_UI, 8), fg=m.DIM, bg=m.BG, anchor='e')
        self.tip_l.pack(side='right')

    def set_status(self, text, warn=False):
        try:
            self.status_l.configure(text=str(text or '')[:200], fg=(self.m.ACCENT_D if warn else self.m.BRAND_D))
        except Exception:
            pass

    # ── 刷新 ──
    def refresh_all(self):
        self.refresh_info()
        self.refresh_plans()

    def refresh_info(self):
        m = self.m
        try:
            with m.lock:
                mon = (m.store.get('monitors') or {}).get(self.mon_key)
                if not isinstance(mon, dict):
                    self.room_var.set('直播间不存在')
                    self.info_var.set('该直播间已删除')
                    return
                label = m.mon_display(mon); auto = m.mon_auto_name(mon)
                bts = m.effective_bound_tabs(mon)
                bid = str(mon.get('browser_id') or '')
                lay = ((m.store.get('tab_layout') or {}).get(bid) or {}).get('tabs') or []
                tno = {int(t.get('id') or 0): int(t.get('tab_no') or 0) for t in lay}
                if int(mon.get('tab_no') or 0) and int(mon.get('primary_tab_id') or 0) not in tno:
                    tno[int(mon.get('primary_tab_id') or 0)] = int(mon.get('tab_no') or 0)
                room = _room_state(_st(m), self.mon_key)
                auto_scan = bool(room.get('autoScan', True))
            self.room_var.set(label)
            self.title('追投助手 · %s' % label)
            parts = []
            ctrl = [b for b in bts if b.get('kind') == 'monitor']
            mats = [b for b in bts if b.get('kind') == 'material']
            others = [b for b in bts if b.get('kind') not in ('monitor', 'material')]
            def _fmt(lst, ktxt):
                out = []
                for b in lst[:4]:
                    tn = tno.get(int(b.get('tab_id') or 0), 0)
                    out.append(('#%d' % tn) if tn else (ktxt or '已绑定'))
                return '、'.join(out) if out else '（未绑定）'
            parts.append('调控页：' + (_fmt(ctrl, '调控页') if ctrl else '未绑定 —— 请在主页卡片「设置」里绑定调控页标签'))
            parts.append('素材页：' + (_fmt(mats, '素材页') if mats else '未绑定 —— 重建前请在主页卡片「设置」里绑定素材页'))
            if others:
                parts.append('其他绑定页：%d 个' % len(others))
            info = '自动识别：%s ｜ ' % (auto or '—') + ' ｜ '.join(parts) + ' ｜ 未绑定标签页受保护（不刷新、不采集、不改动）'
            self.info_var.set(info)
            if not self.auto_var.get() and auto_scan:
                self.auto_var.set(True)
            elif self.auto_var.get() and not auto_scan:
                self.auto_var.set(False)
        except Exception:
            pass

    def refresh_plans(self):
        m = self.m
        try:
            with m.lock:
                st = _st(m)
                room = _room_state(st, self.mon_key)
                plans = [json.loads(json.dumps(p, ensure_ascii=False)) for p in (room.get('plans') or {}).values()]
                last = int(room.get('lastScanAt') or 0)
                err = str(room.get('lastScanErr') or '')
                removed = list(room.get('lastRemoved') or [])
                jobs = [dict(j) for j in (st.get('jobs') or []) if j.get('monKey') == self.mon_key]
            self._plans_cache = {p.get('k'): p for p in plans}
            self._checked &= set(self._plans_cache.keys())
            tree = self.tree
            sel = tree.selection()
            keep = sel[0] if sel else None
            tree.delete(*tree.get_children())
            self._row_map = {}
            for i, p in enumerate(plans):
                iid = 'p%d' % i
                k = p.get('k')
                self._row_map[iid] = k
                paused = bool(p.get('pausedByUser')) or p.get('statusKind') == 'paused' or ('暂停' in str(p.get('statusText') or ''))
                ended = p.get('statusKind') == 'ended' or ('结束' in str(p.get('statusText') or ''))
                review = p.get('statusKind') == 'review' or ('审核' in str(p.get('statusText') or ''))
                if paused:
                    st_txt = '已暂停'
                elif ended:
                    st_txt = '已结束'
                elif review:
                    st_txt = '审核中'
                elif str(p.get('statusText') or ''):
                    st_txt = str(p.get('statusText'))[:8]
                else:
                    st_txt = '—'
                jb = _job_active_for(jobs, k)
                if jb is not None:
                    act = jb.get('action') or ''
                    if jb.get('status') == 'running':
                        st_txt = '暂停中…' if (act == 'pause' or jb.get('stage') == 'pause') else '重建中…'
                    else:
                        st_txt = '待暂停' if (act == 'pause' or jb.get('stage') == 'pause') else '待重建'
                mode, opt = _plan_scan_kind(p)
                if mode == 'volume':
                    mode_txt = '放量'
                else:
                    mode_txt = '控成本ROI' if opt == 'roi' else '控成本出价'
                goal = ''
                if mode == 'volume':
                    _dt = str(p.get('durationText') or '').strip()
                    _tok = _dt.split(' ')[0] if _dt else ''
                    goal = ('时长 %s' % _tok) if _tok else '-'
                elif opt == 'roi':
                    rv = p.get('roi') if p.get('roi') is not None else p.get('roi1h')
                    goal = ('ROI %g' % rv) if rv is not None else 'ROI -'
                else:
                    goal = ('出价 %g' % p.get('bid')) if p.get('bid') is not None else '出价 -'
                items = p.get('materials') or []
                ids = p.get('materialIds') or []
                if items:
                    bits = []
                    for it in items[:12]:
                        nm = str(it.get('name') or '').strip()
                        mid = str(it.get('id') or '')
                        bits.append((nm[:16] + ' · ' + mid[-8:]) if nm else ('ID ' + mid))
                    if len(items) > 12:
                        bits.append('…共%d个' % len(items))
                    mat_detail = '；'.join(bits)
                elif ids:
                    mat_detail = ('ID：' + '，'.join(ids[:8])) + ((' …共%d个' % len(ids)) if len(ids) > 8 else '')
                elif p.get('materialError'):
                    mat_detail = '未读到素材：' + str(p.get('materialError'))[:60]
                else:
                    mat_detail = '-'
                mc = p.get('materialCount') or len(ids) or len(items) or 0
                vals = ('☑' if k in self._checked else '☐', st_txt[:6], p.get('name') or p.get('planId') or '',
                        mode_txt, (('%g' % p.get('budget')) if p.get('budget') is not None else '-'), goal,
                        (('%.2f' % p.get('cost')) if p.get('cost') is not None else '-'), str(mc),
                        mat_detail, _fmt_time(p.get('updatedAt'), True))
                if paused or ended:
                    tag = 'paused'
                elif jb is not None:
                    tag = 'slow'
                elif p.get('rebuiltAt'):
                    tag = 'prot'
                else:
                    tag = ''
                tree.insert('', 'end', iid=iid, values=vals, tags=((tag,) if tag else ()))
            if keep and tree.exists(keep):
                try:
                    tree.selection_set(keep)
                except Exception:
                    pass
            self._sel_key = self._row_map.get(keep or '') or ''
            self._show_detail(self._sel_key)
            tip = ('上次扫描 %s' % _fmt_time(last, True)) if last else '尚未扫描'
            if err:
                tip += ' · 上次失败：' + err[:36]
            if removed:
                tip += ' · 上次剔除 %d 条已消失' % len(removed)
            active_n = len([j for j in jobs if j.get('status') in ('queued', 'running')])
            if active_n:
                tip += ' · 队列中 %d 条' % active_n
            self.tip_l.configure(text=tip)
            self.batch_rebuild_btn.configure(text='批量重建 (%d)' % len(self._checked))
        except Exception:
            try:
                self.m.write_crash_log('assistant1160 refresh_plans:\n' + traceback.format_exc())
            except Exception:
                pass

    def _show_detail(self, key):
        try:
            p = self._plans_cache.get(key) if key else None
            self.detail_txt.configure(state='normal')
            self.detail_txt.delete('1.0', 'end')
            if not p:
                self.detail_txt.insert('1.0', '选中上方一条计划查看它的详细素材；右键计划可「重建该计划 / 重建并暂停 / 暂停该计划」。')
            else:
                mode, opt = _plan_scan_kind(p)
                kind = '放量' if mode == 'volume' else ('控成本ROI' if opt == 'roi' else '控成本出价')
                head = '计划：%s ｜ 类型：%s ｜ 预算：%s ｜ %s ｜ 状态：%s ｜ 素材 %d 个' % (
                    p.get('name') or '', kind,
                    ('%g' % p.get('budget')) if p.get('budget') is not None else '-',
                    ('ROI %g' % (p.get('roi') if p.get('roi') is not None else p.get('roi1h'))) if (mode == 'cost' and opt == 'roi') else
                    (('出价 %g' % p.get('bid')) if p.get('bid') is not None else ('时长 ' + str(p.get('durationText') or '-'))),
                    p.get('statusText') or ('已暂停' if p.get('pausedByUser') else '—'),
                    len(p.get('materialIds') or []) or len(p.get('materials') or []))
                lines = [head]
                items = p.get('materials') or []
                ids = p.get('materialIds') or []
                if items:
                    for i, it in enumerate(items[:60]):
                        nm = str(it.get('name') or '').strip()
                        lines.append('%d. %s%s' % (i + 1, nm or '（无名称）', '  ID: ' + str(it.get('id') or '')))
                elif ids:
                    lines.append('素材ID：' + '，'.join(ids[:60]))
                else:
                    lines.append('（未读到素材明细：' + str(p.get('materialError') or '请点「一键扫描（含素材明细）」') + '）')
                if p.get('lastMsg'):
                    lines.append('最近操作：' + str(p.get('lastMsg')))
                self.detail_txt.insert('1.0', '\n'.join(lines))
            self.detail_txt.configure(state='disabled')
        except Exception:
            pass

    # ── 勾选 / 右键 ──
    def _on_click(self, e):
        tree = self.tree
        try:
            if tree.identify_region(e.x, e.y) not in ('cell', 'tree'):
                return None
            if tree.identify_column(e.x) != '#1':
                return None
            iid = tree.identify_row(e.y)
            k = self._row_map.get(iid) if iid else None
            if not k:
                return None
            if k in self._checked:
                self._checked.discard(k)
            else:
                self._checked.add(k)
            vals = list(tree.item(iid, 'values'))
            if vals:
                vals[0] = '☑' if k in self._checked else '☐'
                tree.item(iid, values=vals)
            self.batch_rebuild_btn.configure(text='批量重建 (%d)' % len(self._checked))
            return 'break'
        except Exception:
            return None

    def _on_select(self, _e=None):
        try:
            sel = self.tree.selection()
            self._sel_key = self._row_map.get(sel[0]) if sel else ''
            self._show_detail(self._sel_key)
        except Exception:
            pass

    def _ordered_checked(self):
        order = []
        for k in self._row_map.values():
            if k in self._checked and k in self._plans_cache and k not in order:
                order.append(k)
        for k in self._plans_cache:
            if k in self._checked and k not in order:
                order.append(k)
        return order

    def _target_keys(self, click_key=None):
        if click_key:
            if click_key in self._checked:
                return self._ordered_checked()
            return [click_key]
        return self._ordered_checked()

    def _on_menu(self, e):
        tree = self.tree
        iid = tree.identify_row(e.y)
        if not iid:
            return
        try:
            tree.selection_set(iid)
        except Exception:
            pass
        k = self._row_map.get(iid)
        keys = self._target_keys(k)
        if not keys:
            return
        m = self.m
        menu = tk.Menu(self, tearoff=0, bg='#FFFFFF', fg=m.TEXT, activebackground=m.BRAND_SOFT,
                       activeforeground=m.TEXT, font=(m.F_UI, 9), bd=0, relief='flat')
        menu.add_command(label='重建该计划（原素材 + 原类型 + 原名同值 → 自动提交）  [%d]' % len(keys),
                         command=lambda ks=keys: self.act_rebuild(ks, False))
        menu.add_command(label='重建并暂停原计划（先重建提交，再在页面暂停原计划）  [%d]' % len(keys),
                         command=lambda ks=keys: self.act_rebuild(ks, True))
        menu.add_separator()
        menu.add_command(label='暂停该计划（在调控页点击暂停，不重建）  [%d]' % len(keys),
                         command=lambda ks=keys: self.act_pause(ks))
        menu.add_separator()
        menu.add_command(label='查看素材明细', command=lambda kk=k: self._show_detail(kk))
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def act_check_all(self):
        self._checked = set(self._plans_cache.keys())
        self.refresh_plans()
        self.set_status('已勾选全部 %d 条计划；可点「批量重建 / 批量暂停」，或右键单条操作' % len(self._checked))

    def act_uncheck_all(self):
        self._checked.clear()
        self.refresh_plans()
        self.set_status('已取消勾选')

    def _on_auto(self):
        try:
            with self.m.lock:
                r = _room_state(_st(self.m), self.mon_key)
                r['autoScan'] = bool(self.auto_var.get())
            self.m.save_snapshot()
            self.set_status('自动扫描：%s（监控页刷新并上报后自动扫描计划，剔除已消失计划）' % ('开启' if self.auto_var.get() else '关闭'))
        except Exception:
            pass

    # ── 扫描 ──
    def act_scan(self):
        rid = request_plan_scan(self.app, self.m, self.mon_key, detail=True, manual=True)
        if rid:
            self.set_status('正在扫描绑定的调控页（追投页）…包含计划内详细素材，可能需要几十秒，请稍候')
        else:
            self.refresh_all()

    def act_sync(self):
        rid = request_plan_scan(self.app, self.m, self.mon_key, detail=False, manual=True)
        if rid:
            self.set_status('正在快速同步计划页面（不读素材明细）…')
        else:
            self.refresh_all()

    # ── 批量 / 右键操作 ──
    def act_rebuild_batch(self):
        self.act_rebuild(None, False)

    def act_pause_batch(self):
        self.act_pause(None)

    def _names(self, keys):
        return '、'.join((self._plans_cache.get(k) or {}).get('name') or k for k in keys[:6]) + (' 等' if len(keys) > 6 else '')

    def act_rebuild(self, keys=None, pause=False):
        m = self.m
        if isinstance(keys, str):
            keys = [keys]
        keys = [k for k in (keys if keys is not None else self._target_keys()) if k in self._plans_cache]
        if not keys:
            self.set_status('先勾选计划（第一列 ☐ → ☑）或右键某一行选择「重建该计划 / 重建并暂停」', warn=True)
            return 0
        msg = ('将在绑定的「素材页」用每条计划自己的素材与参数（原类型 放量/控成本ROI/控成本出价、原计划名称、原预算/ROI或出价/时长）'
               '自动勾选素材 → 点追投 → 填数 → 提交创建新计划：\n%s（共 %d 条）\n\n' % (self._names(keys), len(keys)))
        if pause:
            msg += '重建提交成功后，会接着在绑定的「调控页」把原计划暂停（重建并暂停）。\n'
            msg += '若某条重建失败，不会暂停对应的原计划。\n'
        msg += '\n确定继续吗？'
        if not messagebox.askyesno('重建并暂停' if pause else '重建计划', msg, parent=self):
            return 0
        n = queue_jobs(m, self.mon_key, keys, 'rebuild_pause' if pause else 'rebuild')
        if n:
            _log(m, 'info', '加入重建队列 · %s' % ('重建并暂停' if pause else '重建'), '%s（%d 条）' % (self._names(keys), n))
            self.set_status('已加入队列 %d 条（%s），将按顺序在页面执行；可点素材页/调控页查看进度…'
                            % (n, '重建并暂停' if pause else '重建'))
        else:
            self.set_status('这些计划已经在队列里了（待执行 / 执行中）', warn=True)
        self.refresh_plans()
        return n

    def act_pause(self, keys=None):
        m = self.m
        if isinstance(keys, str):
            keys = [keys]
        keys = [k for k in (keys if keys is not None else self._target_keys()) if k in self._plans_cache]
        if not keys:
            self.set_status('先勾选要暂停的计划，或右键某一行选择「暂停该计划」', warn=True)
            return 0
        if not messagebox.askyesno('暂停计划',
                                   '将在绑定的「调控页」点击暂停所选计划（共 %d 条）：\n%s\n\n只点计划行内的暂停按钮 / 开关，找不到会回报失败，不会误点其他按钮。\n确定继续吗？'
                                   % (len(keys), self._names(keys)), parent=self):
            return 0
        n = queue_jobs(m, self.mon_key, keys, 'pause')
        if n:
            _log(m, 'info', '加入暂停队列', '%s（%d 条）' % (self._names(keys), n))
            self.set_status('已加入队列：暂停 %d 条计划，将按顺序在调控页执行…' % n)
        else:
            self.set_status('这些计划已经在暂停 / 重建队列里了', warn=True)
        self.refresh_plans()
        return n

    # ── 定时刷新 ──
    def _tick(self):
        if not self.alive():
            return
        try:
            self.refresh_info()
            self.refresh_plans()
        except Exception:
            pass
        self.after(2000, self._tick)


def open_center(app, mod, mon_key=None):
    """主页直播间卡片点击 → 打开该直播间的追投助手（已打开则切到前面；切换直播间会重建窗口）。"""
    global M
    M = mod
    _sync_theme(mod)
    if not mon_key:
        try:
            with mod.lock:
                now = time.time()
                online = [k for k, mm in (mod.store.get('monitors') or {}).items() if isinstance(mm, dict) and mod.mon_is_online(mm, now)]
                mon_key = (online or list((mod.store.get('monitors') or {}).keys()) or [''])[0]
        except Exception:
            mon_key = ''
    if not mon_key:
        return None
    w = getattr(app, 'asst_win', None)
    try:
        if w is not None and w.alive():
            if getattr(w, 'mon_key', None) == mon_key:
                w.deiconify(); w.lift(); w.focus_force(); w.refresh_all()
                return w
            w.close()
    except Exception:
        pass
    w = AssistantCenterWindow(app, mod, mon_key)
    app.asst_win = w
    return w
