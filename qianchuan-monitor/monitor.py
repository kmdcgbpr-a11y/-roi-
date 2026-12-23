# -*- coding: utf-8 -*-
"""
千川调控预算监控软件  (本机运行，零第三方依赖)
数据由同目录 extension/ 下的 Chrome 扩展每 5 分钟推送一次（每轮先把监控页 F5 刷新再读取）。
预警规则（按「追投消耗 / 调控预算」占比）：
  · ≥ 50% → 橙色预警，仅在软件内高亮提示；
  · ≥ 70% → 红色预警，全屏红色光晕提醒并自动把浏览器切到调控页。
"""
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

import assistant_app   # 追投助手中心（同事的千川追投批量助手已集成到软件内）

try:
    import ctypes
    import ctypes.wintypes as wt
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

try:
    import winsound
except ImportError:
    winsound = None

PORT = 8765
DEFAULT_ORANGE_PCT = 50.0   # 未命中任何档位规则时的默认占比：消耗占预算 ≥ 50% 橙色预警（仅软件内）
DEFAULT_RED_PCT = 70.0      # 未命中任何档位规则时的默认占比：消耗占预算 ≥ 70% 红色预警（全屏提醒）
# 默认档位规则的兼容常量（旧快照 / 旧版扩展兜底用；实际规则以 store['rules'] 为准）
TIER_SMALL_BUDGET = 200.0       # 预算 < 200 元：按占比，≥40% 橙 / ≥50% 红
TIER_SMALL_ORANGE_PCT = 40.0
TIER_SMALL_RED_PCT = 50.0
TIER_MID_BUDGET = 1000.0        # 预算 > 1000 元：按剩余预算，<500 橙 / <300 红
TIER_MID_ORANGE_LEFT = 500.0
TIER_MID_RED_LEFT = 300.0
TIER_HIGH_BUDGET = 2000.0       # 预算 > 2000 元：按剩余预算，<800 橙 / <500 红
TIER_HIGH_ORANGE_LEFT = 800.0
TIER_HIGH_RED_LEFT = 500.0
DEFAULT_DEDUP_MIN = 5
DEFAULT_ROI_ORANGE = 1.5   # 调控支付ROI ≤ 该值 → 橙色预警（仅软件内），独立于预算档位规则
DEFAULT_ROI_RED = 1.0      # 调控支付ROI ≤ 该值 → 红色预警（全屏），独立于预算档位规则
# ── 流速监测 · 推荐重建（多规则自定义 + 当天全天数据）──
DEFAULT_FLOW_RULES = [
    {'id': 'flow-default', 'enabled': True, 'win_min': 15.0, 'min_cost': 0.0, 'min_v': 0.5,
     'kind': 'pct', 'value': 40.0, 'rounds': 3},
]
FLOW_TAG_COLOR = '#5B3DB5'   # 「推荐重建」行文字色（紫）
FLOW_TAG_BG = '#F3EFFF'      # 「推荐重建」行底色
FLOW_DAY_KEEP = 720          # 每个任务每天最多保留的样本点数（当天全天数据，每任务整天的（时间, 消耗）记录）
FLOW_SAMPLE_MERGE = 45       # 距上一个样本不足 45 秒的上报不新增点（消耗变了就更新最后一点）
FLOW_WIN_TOL = 0.4           # 找「环比窗口边界」样本的容差：max(120 秒, 窗口×0.4)，上限 600 秒
FLOW_DISPLAY_WIN = 300       # 预警列表「流速」列：最近 5 分钟平均流速（元/分钟）

# ── 音效设置（按键点击音效 + 红/橙预警提示音，可自定义 WAV）──────────────
DEFAULT_SOUND_CFG = {
    'click': True,          # 软件内按键点击音效
    'red_on': True,         # 红色预警提示音
    'red_file': '',         # '' = 系统默认提示音；否则为自定义 .wav 文件路径
    'orange_on': False,     # 橙色预警提示音
    'orange_file': '',
}
DEFAULT_ALERT_FX = {
    'red_ring': True,       # 红色预警：全屏红色光晕提醒（屏幕四周）
    'red_popup': True,      # 红色预警：软件弹窗提醒（顶部提醒条 + 命中清单）
    'red_focus': True,      # 红色预警：自动切到命中任务的浏览器（置前 + 定位调控页）
    'orange_popup': False,  # 橙色预警：软件弹窗提醒（默认只在软件内列表高亮）
}
STALE_SECONDS = 360  # 旧版扩展兜底：超过 6 分钟没收到上报视为掉线
# 新版扩展（1.9.8+）每轮开始 F5 刷新前会先发一个「本轮开始」心跳：
# 到点后 ROUND_START_SLACK 秒还没收到本轮开始心跳 → 视为浏览器已关闭 / 扩展未运行；
# 收到本轮开始心跳后最多再等 ROUND_GRACE_SECONDS 秒的新上报（F5 刷新 + 页面加载耗时）。
ROUND_START_SLACK = 20
ROUND_GRACE_SECONDS = 75
MIN_VER_STRICT_FRESH = (1, 9, 8)   # 从该版本起按「每轮必须反馈新数据」判定在线，不再沿用旧数据
QIANCHUAN_HOME = 'https://qianchuan.jinritemai.com/'
MONITOR_TTL = 7200   # 超过 2 小时没上报的直播间监控从列表清理
SCAN_PERIOD_MIN = 5  # 扩展每 5 分钟采集一次（每轮先 F5 刷新监控页再读取）

# ── 设计令牌（v1.15.0 小清新：薄荷绿 + 奶白） ────────────────────────────────
BG       = '#F3FAF7'   # 窗口底：浅薄荷奶白
SURFACE  = '#FFFFFF'   # 卡片：纯白
SURFACE2 = '#E8F5F0'   # 内嵌 / 输入框 / 按钮：浅薄荷
LINE     = '#D7ECE4'   # 细分隔线
TEXT     = '#1E3D35'   # 主文字：深墨绿
MUTED    = '#5D7F76'   # 次文字
DIM      = '#8FADA4'   # 弱文字
ACCENT   = '#E5484D'   # 预警强调红（红色预警 / 危险操作）
ACCENT_D = '#C62B31'   # 深红
GREEN    = '#2E9E7E'
AMBER    = '#C58A2A'
ORANGE   = '#DF6E0D'   # 橙色预警主色
ORANGE_D = '#A94B00'   # 橙色预警深文字
ORANGE_BG = '#FFF1E0'  # 橙色预警行底
# 小清新品牌色（按钮 / 标题装饰 / 选中态 / 直播中标签）：薄荷绿，不用于红色预警
BRAND      = '#3AAE9B'
BRAND_D    = '#237E70'
BRAND_L    = '#57C0AE'
BRAND_SOFT = '#E1F4EE'
SELECT_BG  = '#DDF3EC'
# 预警：全屏红色边框闪烁，中间保持白色
ALERT_BORDER  = '#E5484D'
ALERT_BORDER2 = '#FF7A7E'
ALERT_BG      = '#FFFFFF'
ALERT_LINE    = '#E5E9EF'
ALERT_SOFT    = '#8A94A2'

F_UI  = 'Microsoft YaHei'
F_NUM = 'Segoe UI'

store = {
    'last_ts': 0,          # 所有直播间中最近一次上报时间
    'monitors': {},        # 每个浏览器 / 直播间 独立监控：key -> {...}
    'rows': [],            # 所有直播间的调控任务合集
    'hits': [],            # 红色预警任务（消耗占比 ≥ 红色阈值）
    'orange': [],          # 橙色预警任务（橙色阈值 ≤ 占比 < 红色阈值）
    'plans': [],           # 所有直播间发现计划（按 id 去重）
    'tab_count': 0,
    'page_errors': [],
    'warn_orange': DEFAULT_ORANGE_PCT,
    'warn_red': DEFAULT_RED_PCT,
    # 自定义预算档位规则：[{id, min, min_inc, max, max_inc, mode('pct'|'remain'), orange, red}]
    # min/max 为 None 表示不限；多条规则同时匹配时优先「范围更窄」的那条
    'rules': [],
    # 调控支付ROI 预警规则（独立于预算档位规则）：
    # [{id, enabled, min_cost, kind('value'|'drop'), orange, red}]
    #  · min_cost：消耗前提（调控消耗 > min_cost 才判该规则，0 = 不限制）
    #  · kind='value'：调控支付ROI ≤ 阈值 → 预警（red ≤ orange）
    #  · kind='drop' ：调控支付ROI 比上一轮下降 ≥ 阈值% → 预警（0 < orange < red）
    'roi_rules': [],
    # 流速监测 · 推荐重建：多规则列表 [{id, enabled, win_min, min_cost, min_v, kind, value, rounds}]
    'flow_rules': [dict(x) for x in DEFAULT_FLOW_RULES],
    'rebuilds': [],          # 本轮「流速异常 → 推荐重建」的任务列表（每次 rebuild_aggregates 重算）
    'sound_cfg': dict(DEFAULT_SOUND_CFG),   # 音效设置：按键点击音效 / 红橙预警提示音（可自定义 WAV）
    'alert_fx': dict(DEFAULT_ALERT_FX),     # 预警效果设置：全屏红色提醒 / 软件弹窗提醒 / 自动切浏览器 / 橙色弹窗
    'dedup_min': DEFAULT_DEDUP_MIN,
    'paused': False,
    'auto_check_update': True,   # 每次启动自动检测 GitHub 是否有新版本
    'commands': [],
    'cmd_seq': 0,
    'last_focus': '',
    'acks': {},          # seq -> 扩展回报的定位结果
    'ext_reload_seq': {},  # browser_id -> 最近一次「自动更新扩展」下发的重载指令 seq
    'last_auto_warn': 0,  # 自动切换未确认提示的最近一次时间
    'deleted': [],       # 已删除的账号记录（忽略其上报；可在「＋ 添加账号」里恢复）
    'assistant': assistant_app.default_state(),   # 追投助手中心：计划监控 / 任务记录 / 素材搜索 / 追投队列 / 日志 / 设置
    'asst_pending': {},  # 已发出、等待扩展页面桥回传的指令（运行时）
    'asst_seq': 0,
    'tab_layout': {},    # v1.16.0：各浏览器当前千川标签页顺序（扩展移动/增删标签时上报）
}
lock = threading.Lock()
ui_queue = queue.Queue()
if getattr(sys, 'frozen', False):
    # 打包成 exe 后：数据文件放 exe 同级目录，随包资源在 _MEIPASS 临时目录
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, '_MEIPASS', BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = BASE_DIR
SNAP_PATH = os.path.join(BASE_DIR, 'last_state.json')
EXT_DIR = os.path.join(BASE_DIR, 'extension')
EXPECTED_EXT_VER = '1.16.0'   # 兜底版本号；实际以同目录 extension/manifest.json 为准


def ext_expected_version():
    """软件配套的扩展版本号：优先读同目录 extension/manifest.json（与扩展同步升级）。"""
    try:
        with open(os.path.join(EXT_DIR, 'manifest.json'), 'r', encoding='utf-8') as f:
            v = str(json.load(f).get('version') or '').strip()
        if v:
            return v
    except Exception:
        pass
    return EXPECTED_EXT_VER


# ── 版本与 GitHub 更新检测 ──────────────────────────────────────────
APP_VERSION = '1.16.0'   # 软件版本（GitHub Release 的 tag 与之对应，如 v1.11.0）
GITHUB_REPO = 'kmdcgbpr-a11y/-roi-'
GITHUB_RELEASES_URL = 'https://github.com/%s/releases' % GITHUB_REPO
GITHUB_LATEST_API = 'https://api.github.com/repos/%s/releases/latest' % GITHUB_REPO
GITHUB_LATEST_PAGE = 'https://github.com/%s/releases/latest' % GITHUB_REPO
UPDATE_FETCH_TIMEOUT = 8   # 检测更新时网络超时（秒）

# 版本检测结果（后台线程写，界面读；读写都在 lock 里）
update_info = {
    'checking': False,     # 是否正在检测
    'checked_at': 0.0,     # 最近一次检测完成时间
    'ok': None,            # None=未检测 / True=成功 / False=失败
    'error': '',
    'tag': '',             # 最新 Release 的 tag，如 v1.10.5
    'ver': None,           # tag 解析出的版本元组 (1, 10, 5)
    'name': '',            # Release 标题
    'html_url': '',        # Release 页面地址
    'body': '',            # Release 更新说明
    'published_at': '',
    'assets': [],          # [{'name', 'size', 'url'}]
    'zip_url': '',         # 发布包 zip 的下载地址
    'source': '',          # 'api'（GitHub API）/ 'page'（发布页跳转）
}


def parse_version(s):
    """从 'v1.10.5' 这样的标签里取出版本元组 (1, 10, 5)；识别不了返回 None。"""
    m = re.search(r'(\d+)\.(\d+)\.(\d+)', str(s or ''))
    if not m:
        return None
    try:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _short_err(e):
    s = str(e).strip() or e.__class__.__name__
    return s if len(s) <= 120 else s[:120] + '…'


def _pick_update_zip(assets):
    """从 Release 附件里挑出 Windows 发布包 zip 的下载地址；没有返回 ''。"""
    cands = []
    for a in (assets or []):
        if not isinstance(a, dict):
            continue
        name = str(a.get('name') or '')
        url = str(a.get('url') or a.get('browser_download_url') or '')
        if url and name.lower().endswith('.zip'):
            cands.append((0 if 'monitor' in name.lower() else 1, name, url))
    if not cands:
        return ''
    cands.sort()
    return cands[0][2]


def _assets_from_release_html(html, seg, tag):
    """从发布页 HTML 里提取附件链接（相对路径补全成 github.com 绝对地址）；seg 是 URL 里的 tag 片段。"""
    assets, seen = [], set()
    pat = r'href="([^"]*/releases/download/' + re.escape(seg or tag) + r'/([^"]+))"'
    for mm in re.finditer(pat, html or ''):
        href, tail = mm.group(1), mm.group(2)
        name = unquote(tail.split('?')[0].split('#')[0]).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        if href.startswith('http'):
            url = href
        elif href.startswith('/'):
            url = 'https://github.com' + href
        else:
            url = 'https://github.com/' + href
        assets.append({'name': name, 'size': 0, 'url': url})
    return assets


def fetch_latest_release(timeout=UPDATE_FETCH_TIMEOUT):
    """查询 GitHub 仓库的最新 Release（只在后台线程调用；只用标准库，自动走系统代理）。
    先走 GitHub API；被限流 / 连不上时退回 releases/latest 页面（跟随 302 拿 tag）。
    成功返回 {'ok': True, tag, ver, name, html_url, body, published_at, assets, zip_url, source}；
    失败返回 {'ok': False, 'error': '原因'}。"""
    ua = 'QianchuanMonitor/%s (Windows; update check)' % APP_VERSION
    errs = []
    # 1) GitHub API：信息最全（版本号 / 说明 / 附件下载地址）
    try:
        req = urllib.request.Request(GITHUB_LATEST_API, headers={
            'User-Agent': ua, 'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8', 'ignore'))
        tag = str(data.get('tag_name') or '').strip()
        ver = parse_version(tag)
        if tag and ver:
            assets = []
            for a in (data.get('assets') or []):
                if isinstance(a, dict) and a.get('browser_download_url'):
                    try:
                        sz = int(a.get('size') or 0)
                    except (TypeError, ValueError):
                        sz = 0
                    assets.append({'name': str(a.get('name') or ''), 'size': sz,
                                   'url': str(a.get('browser_download_url'))})
            return {'ok': True, 'tag': tag, 'ver': ver,
                    'name': str(data.get('name') or tag),
                    'html_url': str(data.get('html_url') or GITHUB_RELEASES_URL),
                    'body': str(data.get('body') or ''),
                    'published_at': str(data.get('published_at') or ''),
                    'assets': assets, 'zip_url': _pick_update_zip(assets), 'source': 'api'}
        errs.append('API 返回里没有版本号')
    except Exception as e:
        errs.append('API %s' % _short_err(e))
    # 2) 退回发布页：.../releases/latest 会 302 到 .../releases/tag/<tag>
    try:
        req = urllib.request.Request(GITHUB_LATEST_PAGE, headers={'User-Agent': ua})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final = resp.geturl() or ''
            html = resp.read().decode('utf-8', 'ignore')
        m = re.search(r'/releases/tag/([^/?#]+)', final)
        seg = m.group(1) if m else ''
        tag = unquote(seg) if seg else ''
        ver = parse_version(tag)
        if tag and ver:
            assets = _assets_from_release_html(html, seg, tag)
            if not assets:
                # 新版 GitHub 发布页的附件列表是异步片段：单独取一次 expanded_assets（失败也不影响版本判断）
                try:
                    eu = 'https://github.com/%s/releases/expanded_assets/%s' % (GITHUB_REPO, seg)
                    req2 = urllib.request.Request(eu, headers={'User-Agent': ua})
                    with urllib.request.urlopen(req2, timeout=timeout) as r2:
                        assets = _assets_from_release_html(
                            r2.read().decode('utf-8', 'ignore'), seg, tag)
                except Exception:
                    assets = []
            return {'ok': True, 'tag': tag, 'ver': ver, 'name': tag,
                    'html_url': final or GITHUB_RELEASES_URL, 'body': '',
                    'published_at': '', 'assets': assets,
                    'zip_url': _pick_update_zip(assets), 'source': 'page'}
        errs.append('发布页里没有版本号')
    except Exception as e:
        errs.append('发布页 %s' % _short_err(e))
    return {'ok': False, 'error': '；'.join(errs) or '网络不可用'}


def start_update_check(manual=False):
    """后台线程检测 GitHub 是否有新版本；完成后把 ('update_checked', {'manual': manual}) 放进 ui_queue。
    已经在检测中时返回 False（不重复起线程）。"""
    with lock:
        if update_info.get('checking'):
            return False
        update_info['checking'] = True

    def _worker():
        try:
            res = fetch_latest_release()
        except Exception:
            res = {'ok': False, 'error': '检测异常'}
            write_crash_log('update check:\n' + traceback.format_exc())
        with lock:
            update_info['checking'] = False
            update_info['checked_at'] = time.time()
            if res.get('ok'):
                update_info['ok'] = True
                update_info['error'] = ''
                for k in ('tag', 'ver', 'name', 'html_url', 'body', 'published_at',
                          'assets', 'zip_url', 'source'):
                    update_info[k] = res.get(k)
            else:
                update_info['ok'] = False
                update_info['error'] = str(res.get('error') or '网络错误')
        try:
            ui_queue.put(('update_checked', {'manual': bool(manual)}))
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True, name='qc-update-check').start()
    return True


def get_update_info():
    """update_info 的快照（拷一份，避免界面读的时候后台线程正在改）。"""
    with lock:
        d = dict(update_info)
        d['assets'] = [dict(a) for a in (d.get('assets') or []) if isinstance(a, dict)]
    return d


def update_state():
    """当前版本检测状态：(state, 文案)。state ∈ idle / checking / error / latest / newer。"""
    with lock:
        info = dict(update_info)
    cur = parse_version(APP_VERSION) or (0, 0, 0)
    cur_txt = 'v' + APP_VERSION
    if info.get('checking'):
        return 'checking', '正在检测 GitHub 最新版本…'
    if not info.get('checked_at'):
        return 'idle', '尚未检测'
    if not info.get('ok'):
        return 'error', '检测失败：%s' % (info.get('error') or '网络错误')
    tag = info.get('tag') or ''
    ver = info.get('ver') or parse_version(tag)
    if ver and ver > cur:
        return 'newer', '发现新版本 %s（当前 %s）' % (tag or ('v%d.%d.%d' % ver), cur_txt)
    extra = ('，GitHub 最新 %s' % tag) if (tag and tag != cur_txt) else ''
    return 'latest', '已是最新版本（当前 %s%s）' % (cur_txt, extra)


def apply_icon(win):
    try:
        p = os.path.join(RES_DIR, 'app.ico')
        if os.path.exists(p):
            win.iconbitmap(p)
    except Exception:
        pass


def log(msg):
    ui_queue.put(('log', '[%s] %s' % (datetime.now().strftime('%H:%M:%S'), msg)))


def write_crash_log(text):
    """把异常写到同目录 monitor_error.log，便于事后排查（窗口被关/闪退时尤其有用）。"""
    try:
        path = os.path.join(BASE_DIR, 'monitor_error.log')
        with open(path, 'a', encoding='utf-8') as f:
            f.write('[%s]\n%s\n' % (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), text))
    except Exception:
        pass


def sanitize_sound_cfg(raw):
    d = dict(DEFAULT_SOUND_CFG)
    if not isinstance(raw, dict):
        return d
    for k in ('click', 'red_on', 'orange_on'):
        if k in raw:
            d[k] = bool(raw.get(k))
    for k in ('red_file', 'orange_file'):
        v = str(raw.get(k) or '').strip()[:500]
        d[k] = v if (v and os.path.isfile(v)) else ''
    return d


def sanitize_alert_fx(raw):
    d = dict(DEFAULT_ALERT_FX)
    if isinstance(raw, dict):
        for k in d:
            if k in raw:
                d[k] = bool(raw.get(k))
    return d


def _win_sound_play(path, kind='red'):
    """播放提示音：path 存在→WAV（异步）；否则系统默认提示音。"""
    if winsound is None:
        return False
    try:
        if path and os.path.isfile(path):
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        winsound.MessageBeep(winsound.MB_ICONHAND if kind == 'red' else winsound.MB_ICONEXCLAMATION)
        return True
    except Exception:
        return False


def _safe_beep(freq, ms):
    try:
        winsound.Beep(int(freq), int(ms))
    except Exception:
        pass


def play_click_sound():
    """软件内按键点击音效（轻短滴声，后台线程不阻塞界面；可在「设置 → 音效设置」关闭）。"""
    try:
        with lock:
            cfg = store.get('sound_cfg') or DEFAULT_SOUND_CFG
            on = bool(cfg.get('click', True))
        if not on or winsound is None:
            return
        threading.Thread(target=_safe_beep, args=(1040, 26), daemon=True).start()
    except Exception:
        pass


def play_alert_sound(level):
    """预警提示音：level='red' / 'orange'；按音效设置播放（可自定义 WAV，后台线程）。"""
    try:
        with lock:
            cfg = sanitize_sound_cfg(store.get('sound_cfg'))
        if level == 'orange':
            if not cfg.get('orange_on'):
                return
            path = cfg.get('orange_file') or ''
        else:
            if not cfg.get('red_on'):
                return
            path = cfg.get('red_file') or ''
        threading.Thread(target=_win_sound_play, args=(path, level), daemon=True).start()
    except Exception:
        pass


def alert_fx_now():
    with lock:
        return sanitize_alert_fx(store.get('alert_fx'))


def new_monitor(key, ts=0):
    """单个浏览器 / 直播间 的独立监控状态。"""
    return {
        'key': key,
        'browser_id': '',
        'acct': '',            # 浏览器内的账号分组键：a:<户ID> / g:<标签分组> / 空（旧版整浏览器一个账号）
        'group_title': '',     # 该账号所在标签分组名（扩展有 tabGroups 权限时上报）
        'aavid': '',
        'name': '',            # 千川户名
        'balance': None,
        'daily': '',
        'mode': '',
        'lives': [],           # [{name, status, roomId}]（本轮检测到的直播间；未检测到就清空）
        'ident_name': '',      # 直播间展示名（仅作账号标识；离线清空数据后标题仍用这个名字）
        'round_ts': 0,         # 本轮开始 F5 刷新 / 采集的时间（扩展每轮开始时上报的心跳）
        'rows': [],
        'hits': [],            # 红色
        'orange': [],          # 橙色
        'plans': [],
        'tab_count': 0,
        'page_errors': [],
        'pages': [],
        'last_ts': ts,
        'last_auto_note': '',
        'last_empty_note': '',
        'last_account_note': '',
        'last_orange_key': '',
        'last_alert_at': 0,
        'last_alert_key': '',
        'hl_key': '',          # 最近一次下发到页面的红色名单（用于解除时清高亮 / 名单变化时同步）
        'monitor_url': '',     # 最近一次监控页（投放管理→调控）的地址，供「开始监控」自动打开
        'monitor_title': '',
        'ua': '',              # 浏览器 UA（用于判断该启动 Chrome 还是 Edge）
        'profile_dir': '',     # 该账号所在的 Chrome 个人资料目录（如 Profile 3）；开始监控时用对应身份打开
        'profile_name': '',    # 该个人资料的显示名（如 双星趣动）
        'added_ts': ts,        # 首次添加（发现）并保存该账号的时间
        'open_ts': 0,          # 最近一次点「开始监控」的时间（等待页面打开）
        'alert_paused': False, # 单独暂停该直播间的预警（仍继续监控、采集）
        'mon_paused': False,   # 单独暂停该直播间的监控（扩展停止采集上报）
        'plan_types': None,  # 该账号的 控成本计划 / 放量计划 条数（扩展未提供时为 None）
        'ext_ver': '',       # 该浏览器里正在运行的扩展版本（扩展 1.9.8+ 上报，旧版为空）
        'ext_ver_ts': 0,     # 最近一次收到该版本号上报的时间
        'flow_day': {'date': '', 'samples': {}},   # 当天全天流速样本：{date:'YYYY-MM-DD', samples:{任务: [[ts,cost],...]}}
        'last_flow_key': '', # 上一轮推荐重建的任务名单签名（变了才写日志，避免每轮重复刷）
        'alias': '',         # v1.15.0：用户自定义的直播间名称（可留空 = 用自动识别的直播间名）
        'bind_url': '',      # 「直播间设置」绑定的直播间网址（开始监控优先打开它；点「开始监控」时自动绑定本次启动网址）
        'mon_urls': [],      # 旧版勾选监控网页（兼容保留；新版本以 bind_tabs 为准）
        # v1.16.0：直播间按浏览器标签页识别 + 绑定标签页（调控页 / 素材页均可绑定；未绑定标签页保护，不刷新不采集不改动）
        'bind_tabs': None,   # None=旧数据未迁移；[]=明确不绑定任何标签；[{tab_id,url,title,kind:'monitor'|'material'|'other'}]
        'primary_tab_id': 0, # 该直播间的主调控页标签 id（识别与编号依据）
        'tab_no': 0,         # 该标签在浏览器窗口里的顺序号（1 开始；移动标签页时扩展上报布局自动更新）
        'tab_win': 0,        # 标签所在窗口 id
    }


def _ident_name(m):
    return (str(m.get('ident_name') or '').strip()
            or str(m.get('name') or '').strip())


def live_label(m):
    """直播间展示名：优先本轮在投直播间名，离线/未检测到时退回账号标识名，其次千川户名。"""
    names = [str(lv.get('name') or '').strip() for lv in (m.get('lives') or [])]
    names = [n for n in names if n]
    if names:
        return '、'.join(names)
    return _ident_name(m)


def mon_auto_name(m):
    """自动识别名称（直播间名 / 户名），用于副标题显示。"""
    names = [str(lv.get('name') or '').strip() for lv in (m.get('lives') or [])]
    names = [n for n in names if n]
    if names:
        return '、'.join(names[:2])
    return _ident_name(m) or str(m.get('name') or '').strip() or ''


def mon_display(m):
    """v1.16.0：直播间按浏览器标签页识别，标题显示数字编号（移动标签页编号自动变化）；
    用户改名（alias）时显示「名称 #N」，始终保留数字编号。"""
    alias = str(m.get('alias') or '').strip()
    try:
        tab_no = int(m.get('tab_no') or 0)
    except (TypeError, ValueError):
        tab_no = 0
    if alias:
        return ('%s #%d' % (alias[:20], tab_no)) if tab_no else alias[:24]
    if tab_no:
        return '直播间 #%d' % tab_no
    auto = mon_auto_name(m)
    return auto or '未识别直播间'


def pick_single_live(lives):
    """一个浏览器只对应一个直播间：只保留一条（优先带「直播中」状态的，其次第一条），
    避免旧扩展或旧快照把两个直播间名拼在一起显示。"""
    out = []
    for lv in (lives or []):
        if not isinstance(lv, dict):
            continue
        nm = str(lv.get('name') or '').strip()
        if not nm:
            continue
        out.append({'name': nm[:40], 'status': str(lv.get('status') or '')[:12],
                    'roomId': str(lv.get('roomId') or '')})
    if not out:
        return []
    for lv in out:
        if ('直播中' in lv['status']) or ('正在直播' in lv['status']):
            return [lv]
    return [out[0]]


def rebuild_aggregates():
    """把各直播间监控合并成总表/总预警（调用方需已持 lock）。"""
    rows, hits, orange, plans, rebuilds = [], [], [], [], []
    plans_seen = set()
    tab_count = 0
    last_ts = 0
    for key, m in store['monitors'].items():
        live = live_label(m)
        acct = str(m.get('name') or '')
        bid = str(m.get('browser_id') or '')
        for r in m.get('rows') or []:
            r['monitor'] = key
            r['account'] = acct
            r['live'] = live
            r['browser_id'] = bid
        # 暂停监控的直播间：任务行也不计入总表（恢复监控后重新采集再显示）
        if not m.get('mon_paused'):
            rows.extend(m.get('rows') or [])
            for r in (m.get('rows') or []):
                if r.get('rebuild'):
                    rebuilds.append(r)
        # 单个直播间暂停预警 / 暂停监控时：该间的红色、橙色命中不计入总预警（其他直播间不受影响）
        if not (m.get('alert_paused') or m.get('mon_paused')):
            hits.extend(m.get('hits') or [])
            orange.extend(m.get('orange') or [])
        tab_count += int(m.get('tab_count') or 0)
        last_ts = max(last_ts, float(m.get('last_ts') or 0))
        for pl in m.get('plans') or []:
            pid = (pl or {}).get('id') if isinstance(pl, dict) else None
            k = (key, pid) if pid else None
            if k is None or k not in plans_seen:
                if k is not None:
                    plans_seen.add(k)
                plans.append(pl)
    hits.sort(key=lambda x: -(x.get('pct') or 0.0))
    orange.sort(key=lambda x: -(x.get('pct') or 0.0))
    rebuilds.sort(key=lambda x: -(x.get('flow_drop') or 0.0))
    store['rows'] = rows
    store['hits'] = hits
    store['orange'] = orange
    store['plans'] = plans
    store['rebuilds'] = rebuilds
    store['tab_count'] = tab_count
    store['last_ts'] = last_ts


def load_snapshot():
    """启动时先载入上次各直播间的户信息 / 直播间，打开窗口即可看到（不等扩展上报）。"""
    loaded_rules = False
    with lock:
        store['rules'] = []
        store['warn_orange'] = DEFAULT_ORANGE_PCT
        store['warn_red'] = DEFAULT_RED_PCT
        store['flow_rules'] = [dict(x) for x in DEFAULT_FLOW_RULES]
        store['sound_cfg'] = dict(DEFAULT_SOUND_CFG)
        store['alert_fx'] = dict(DEFAULT_ALERT_FX)
    try:
        with open(SNAP_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        with lock:
            if isinstance(data.get('monitors'), list):
                for item in data['monitors']:
                    if not isinstance(item, dict):
                        continue
                    key = str(item.get('key') or '').strip()
                    if not key:
                        continue
                    m = new_monitor(key, float(item.get('ts') or data.get('ts') or 0))
                    for fld in ('browser_id', 'acct', 'group_title', 'aavid', 'name', 'daily', 'mode',
                                'monitor_url', 'monitor_title', 'ua',
                                'profile_dir', 'profile_name', 'ext_ver', 'ident_name'):
                        m[fld] = str(item.get(fld) or '')
                    try:
                        m['ext_ver_ts'] = float(item.get('ext_ver_ts') or 0)
                    except (TypeError, ValueError):
                        m['ext_ver_ts'] = 0
                    m['balance'] = item.get('balance')
                    try:
                        m['added_ts'] = float(item.get('added_ts') or item.get('ts') or 0)
                    except (TypeError, ValueError):
                        m['added_ts'] = m.get('last_ts') or 0
                    m['open_ts'] = 0
                    m['alert_paused'] = bool(item.get('alert_paused'))
                    m['mon_paused'] = bool(item.get('mon_paused'))
                    pt = item.get('plan_types')
                    m['plan_types'] = ({'cost': int(pt.get('cost') or 0),
                                        'volume': int(pt.get('volume') or 0)}
                                       if isinstance(pt, dict) else None)
                    lvs = item.get('lives')
                    if isinstance(lvs, list):
                        m['lives'] = pick_single_live(lvs)
                    if not m.get('ident_name') and m.get('lives'):
                        m['ident_name'] = m['lives'][0].get('name') or ''
                    _rpm = item.get('roi_prev_map')
                    if isinstance(_rpm, dict):
                        try:
                            m['roi_prev_map'] = {str(k): float(v) for k, v in _rpm.items()
                                                 if isinstance(v, (int, float))}
                        except (TypeError, ValueError):
                            m['roi_prev_map'] = {}
                    _fd = item.get('flow_day')
                    if isinstance(_fd, dict):
                        try:
                            _sm = {}
                            for _fk, _fpts in (_fd.get('samples') or {}).items():
                                if not isinstance(_fpts, list):
                                    continue
                                _arr = []
                                for _p in _fpts[-FLOW_DAY_KEEP:]:
                                    if isinstance(_p, (list, tuple)) and len(_p) >= 2:
                                        _arr.append([float(_p[0]), float(_p[1])])
                                if _arr:
                                    _sm[str(_fk)] = _arr
                            m['flow_day'] = {'date': str(_fd.get('date') or ''), 'samples': _sm}
                        except (TypeError, ValueError):
                            m['flow_day'] = {'date': '', 'samples': {}}
                    if item.get('alias'):
                        m['alias'] = str(item.get('alias'))[:40]
                    _bt = item.get('bind_tabs')
                    if isinstance(_bt, list):
                        _btc = []
                        for _b in _bt[:20]:
                            if isinstance(_b, dict) and _b.get('tab_id') is not None:
                                try:
                                    _btc.append({'tab_id': int(_b.get('tab_id')), 'url': str(_b.get('url') or '')[:400],
                                                 'title': str(_b.get('title') or '')[:80],
                                                 'kind': ('monitor' if _b.get('kind') == 'monitor' else ('material' if _b.get('kind') == 'material' else 'other'))})
                                except (TypeError, ValueError):
                                    pass
                        m['bind_tabs'] = _btc
                    try:
                        m['primary_tab_id'] = int(item.get('primary_tab_id') or 0)
                    except (TypeError, ValueError):
                        m['primary_tab_id'] = 0
                    try:
                        m['tab_no'] = int(item.get('tab_no') or 0)
                        m['tab_win'] = int(item.get('tab_win') or 0)
                    except (TypeError, ValueError):
                        m['tab_no'] = 0; m['tab_win'] = 0
                    if item.get('tab_layout') and isinstance(item.get('tab_layout'), dict):
                        store['tab_layout'] = item.get('tab_layout')
                    if item.get('bind_url'):
                        m['bind_url'] = str(item.get('bind_url'))[:800]
                    _mu = item.get('mon_urls')
                    if isinstance(_mu, list):
                        m['mon_urls'] = [str(x)[:500] for x in _mu[:30] if x]
                    store['monitors'][key] = m
            elif isinstance(data.get('account'), dict) and data.get('account'):
                # 兼容旧版单直播间快照
                acc = data['account']
                key = 'a:' + (str(acc.get('aavid') or '') or 'legacy')
                m = new_monitor(key, float(data.get('ts') or 0))
                for fld in ('aavid', 'name', 'daily', 'mode'):
                    m[fld] = str(acc.get(fld) or '')
                m['balance'] = acc.get('balance')
                lvs = data.get('lives')
                if isinstance(lvs, list):
                    m['lives'] = pick_single_live(lvs)
                store['monitors'][key] = m
            # 记住上次用过的阈值 / 重复间隔，避免重启后悄悄回到默认值
            cfg = data.get('config') if isinstance(data.get('config'), dict) else {}
            try:
                o = float(cfg.get('warn_orange'))
                r = float(cfg.get('warn_red'))
                if 0 < o < r <= 100:
                    store['warn_orange'] = o
                    store['warn_red'] = r
            except (TypeError, ValueError):
                pass
            try:
                dd = float(cfg.get('dedup_min'))
                if dd >= 0.5:
                    store['dedup_min'] = dd
            except (TypeError, ValueError):
                pass
            if 'auto_check_update' in cfg:
                store['auto_check_update'] = bool(cfg.get('auto_check_update'))
            # 调控支付ROI 预警规则（独立于预算档位规则）
            store['roi_rules'] = sanitize_roi_rules(cfg.get('roi_rules'))
            if not store['roi_rules'] and cfg.get('roi_warn_enabled'):
                # 兼容上一版单一阈值配置：转成一条「调控支付ROI ≤ 阈值」规则
                try:
                    _o = float(cfg.get('roi_warn_orange'))
                    _r = float(cfg.get('roi_warn_red'))
                    if 0 < _r <= _o:
                        store['roi_rules'] = sanitize_roi_rules([
                            {'id': 'roi-legacy', 'enabled': True, 'min_cost': 0,
                             'kind': 'value', 'orange': _o, 'red': _r}])
                except (TypeError, ValueError):
                    pass
            # 流速推荐重建规则（多规则自定义；旧版单一 flow_cfg 自动迁移成一条「环比下降比例」规则）
            if 'flow_rules' in cfg:
                store['flow_rules'] = sanitize_flow_rules(cfg.get('flow_rules'))
            elif isinstance(cfg.get('flow_cfg'), dict):
                _old = cfg.get('flow_cfg') or {}
                try:
                    _wm = max(1.0, float(_old.get('rounds') or 3) * 5.0)
                    _mv = float(_old.get('min_base') or 0)
                    _dp = float(_old.get('drop_pct') or 40.0)
                    store['flow_rules'] = sanitize_flow_rules([{
                        'id': 'flow-default', 'enabled': bool(_old.get('enabled', True)),
                        'win_min': _wm, 'min_cost': 0.0, 'min_v': _mv,
                        'kind': 'pct', 'value': _dp, 'rounds': 3}])
                except (TypeError, ValueError):
                    store['flow_rules'] = [dict(x) for x in DEFAULT_FLOW_RULES]
            else:
                store['flow_rules'] = [dict(x) for x in DEFAULT_FLOW_RULES]
            store['sound_cfg'] = sanitize_sound_cfg(cfg.get('sound_cfg'))
            store['alert_fx'] = sanitize_alert_fx(cfg.get('alert_fx'))
            if 'rules' in cfg:
                rs = sanitize_rules(cfg.get('rules'))
                try:
                    rules_ver = int(cfg.get('rules_version') or 1)
                except (TypeError, ValueError):
                    rules_ver = 1
                if rules_ver < 2:
                    # 旧版快照：默认规则（未命中时按占比阈值）还没存进列表，迁移成可编辑的兜底规则
                    rs = [x for x in rs if x.get('id') != BASE_RULE_ID]
                    rs.append(new_base_rule(store['warn_orange'], store['warn_red']))
                store['rules'] = rs
                loaded_rules = True
            else:
                # 旧版快照完全没有 rules：用当前阈值的默认档位
                store['rules'] = default_rules()
                loaded_rules = True
            sync_warn_from_base()
            dl = data.get('deleted')
            if isinstance(dl, list):
                store['deleted'] = [dict(d) for d in dl if isinstance(d, dict)][-100:]
            store['assistant'] = assistant_app.normalize_state(data.get('assistant'))
            rebuild_aggregates()
    except Exception:
        pass
    if not loaded_rules:
        with lock:
            store['rules'] = default_rules()
            sync_warn_from_base()


def save_snapshot():
    try:
        with lock:
            items = []
            for key, m in store['monitors'].items():
                items.append({
                    'key': key,
                    'browser_id': m.get('browser_id') or '',
                    'acct': m.get('acct') or '',
                    'group_title': m.get('group_title') or '',
                    'aavid': m.get('aavid') or '',
                    'name': m.get('name') or '',
                    'balance': m.get('balance'),
                    'daily': m.get('daily') or '',
                    'mode': m.get('mode') or '',
                    'lives': m.get('lives') or [],
                    'ident_name': m.get('ident_name') or '',
                    'monitor_url': m.get('monitor_url') or '',
                    'monitor_title': m.get('monitor_title') or '',
                    'ua': m.get('ua') or '',
                    'profile_dir': m.get('profile_dir') or '',
                    'profile_name': m.get('profile_name') or '',
                    'alert_paused': bool(m.get('alert_paused')),
                    'mon_paused': bool(m.get('mon_paused')),
                    'plan_types': (dict(m.get('plan_types')) if isinstance(m.get('plan_types'), dict) else None),
                    'ext_ver': m.get('ext_ver') or '',
                    'ext_ver_ts': m.get('ext_ver_ts') or 0,
                    'alias': m.get('alias') or '',
                    'bind_tabs': (list(m.get('bind_tabs')) if isinstance(m.get('bind_tabs'), list) else None),
                    'primary_tab_id': int(m.get('primary_tab_id') or 0),
                    'tab_no': int(m.get('tab_no') or 0),
                    'tab_win': int(m.get('tab_win') or 0),
                    'bind_url': m.get('bind_url') or '',
                    'mon_urls': list(m.get('mon_urls') or []),
                    'added_ts': m.get('added_ts') or m.get('last_ts') or 0,
                    'ts': m.get('last_ts') or 0,
                    'roi_prev_map': ({str(k): v for k, v in (m.get('roi_prev_map') or {}).items()
                                      if isinstance(v, (int, float))}
                                     if isinstance(m.get('roi_prev_map'), dict) else {}),
                    'flow_day': ({'date': str((m.get('flow_day') or {}).get('date') or ''),
                                   'samples': {str(k): [[round(float(p[0]), 3), round(float(p[1]), 4)]
                                                        for p in (v or [])[-FLOW_DAY_KEEP:]
                                                        if isinstance(p, (list, tuple)) and len(p) >= 2]
                                               for k, v in ((m.get('flow_day') or {}).get('samples') or {}).items()}}
                                  if isinstance(m.get('flow_day'), dict) else {'date': '', 'samples': {}}),
                })
            deleted = [dict(d) for d in (store.get('deleted') or [])][-100:]
            data = {'monitors': items, 'deleted': deleted, 'ts': time.time(),
                    'assistant': assistant_app.export_state(store.get('assistant')),
                    'tab_layout': store.get('tab_layout') or {},
                    'config': {'warn_orange': store['warn_orange'],
                               'warn_red': store['warn_red'],
                               'dedup_min': store['dedup_min'],
                               'auto_check_update': bool(store.get('auto_check_update', True)),
                               'rules_version': 2,
                               'rules': [dict(r) for r in (store.get('rules') or [])],
                               'roi_rules': [dict(r) for r in (store.get('roi_rules') or [])],
                               'flow_rules': sanitize_flow_rules(store.get('flow_rules')),
                               'sound_cfg': sanitize_sound_cfg(store.get('sound_cfg')),
                               'alert_fx': sanitize_alert_fx(store.get('alert_fx'))}}
        tmp = SNAP_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, SNAP_PATH)
    except Exception:
        pass


def request_report(refresh=False):
    """登记一条「立即上报」指令：扩展 1 秒内轮询到后会立刻采集一次。
    refresh=True：先 F5 刷新监控页再读取（手动「立即刷新」用，保证数据最新）。"""
    with lock:
        store['cmd_seq'] += 1
        store['commands'].append({'seq': store['cmd_seq'], 'action': 'report',
                                  'refresh': bool(refresh), 'ts': time.time()})
        store['commands'] = store['commands'][-30:]


def _pick_tab_from_mon(mon):
    """从一个监控条目里挑出「正在监控的那张调控页」标签 tab_id。"""
    if not mon:
        return None
    cands = [p for p in (mon.get('pages') or [])
             if p.get('monitor') and p.get('tab_id') is not None]
    if not cands:
        return None
    # 优先：有任务行的非详情页；其次有任务行；再其次任意监控页
    cands.sort(key=lambda p: (0 if p.get('detail') else 2) + (1 if (p.get('rows') or 0) > 0 else 0),
               reverse=True)
    return cands[0].get('tab_id')


def _pick_monitor_tab(row):
    """挑出该直播间「正在监控的那张调控计划列表页」标签，随指令发给扩展，
    让扩展直接激活这个标签（而不是同浏览器里其他千川页）。
    调用方需已持 lock。"""
    key = row.get('monitor') or ''
    mon = store['monitors'].get(key)
    if mon is None and row.get('browser_id'):
        for m in store['monitors'].values():
            if m.get('browser_id') == row.get('browser_id'):
                mon = m
                break
    return _pick_tab_from_mon(mon)


def enqueue_command(row, action='focus', maximized=True):
    """登记一条「跳转千川 + 高亮标记」指令，供扩展轮询取走。
    maximized=True：扩展定位到调控页面后把浏览器窗口保持「最大化」（普通最大化，不按 F11 全屏）。"""
    with lock:
        store['cmd_seq'] += 1
        same = [r for r in store['hits'] if r.get('monitor') == row.get('monitor')]
        if not same and row.get('name'):
            same = [row]
        _m0 = store['monitors'].get(row.get('monitor') or '') or {}
        cmd = {
            'seq': store['cmd_seq'],
            'action': action,
            'ts': time.time(),
            'fullscreen': False,
            'maximized': bool(maximized),
            # 多浏览器时只让命中任务所在的那个浏览器实例执行（扩展按 browserId 过滤）
            'browserId': row.get('browser_id') or '',
            'monitor': row.get('monitor') or '',
            'acct': _m0.get('acct') or '',   # 同浏览器多账号：扩展据此定位到该账号的调控页标签
            # 直接告诉扩展要切到哪个标签：就是正在监控的那个调控计划列表标签
            'tab_id': _pick_monitor_tab(row),
            # 兜底：万一该浏览器的千川标签都不在调控页（停在素材/追投任务页），扩展用它新开调控页再定位
            'monitor_url': (monitor_entry_url(_m0) if _m0 else ''),
            'room': row.get('live') or row.get('account') or '',
            'id': row.get('id', ''),
            'name': row.get('name', ''),
            'plan': row.get('plan', ''),
            'budget': row.get('budget'),
            'cost': row.get('cost'),
            'balance': row.get('balance'),
            'pct': row.get('pct'),
            'threshold': store['warn_red'],
            'red_pct': store['warn_red'],
            'orange_pct': store['warn_orange'],
            # 预算档位规则参数：扩展在页面里按同一套规则判断「加预算后是否已不属于红色」
            'rules': rule_payload(),
            # 一并带上该直播间全部红色命中任务，供页面横幅列出并圈选
            'hits': [{k: r.get(k) for k in ('id', 'name', 'budget', 'cost', 'balance', 'pct', 'plan', 'ptype', 'rule_tag', 'roi', 'roi_prev')}
                     for r in same[:20]],
        }
        store['commands'].append(cmd)
        # 保留最近 5 分钟 / 最多 30 条，避免无限增长
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
        store['last_focus'] = row.get('name') or row.get('id') or ''
    return cmd


def enqueue_clear(browser_id='', monitor_key=''):
    """红色预警解除（预算加上去 / 阈值调高）后：只通知页面清掉圈选与横幅，
    不切标签、不抢窗口、不全屏。"""
    with lock:
        store['cmd_seq'] += 1
        cmd = {
            'seq': store['cmd_seq'], 'action': 'clear', 'ts': time.time(),
            'fullscreen': False,
            'browserId': browser_id or '', 'monitor': monitor_key or '',
            'hits': [],
        }
        store['commands'].append(cmd)
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return cmd


def enqueue_sync(browser_id='', monitor_key='', hits=None, red_pct=None, orange_pct=None):
    """红色名单减少（部分任务加了预算、仍有其他命中）时：同步页面横幅与圈选，
    同样不切标签、不抢窗口、不全屏，也不重新刷新页面。"""
    with lock:
        store['cmd_seq'] += 1
        cmd = {
            'seq': store['cmd_seq'], 'action': 'sync', 'ts': time.time(),
            'fullscreen': False,
            'browserId': browser_id or '', 'monitor': monitor_key or '',
            'threshold': store['warn_red'], 'red_pct': store['warn_red'],
            'orange_pct': store['warn_orange'],
            'rules': rule_payload(orange_pct, red_pct),
            'hits': [{k: r.get(k) for k in ('id', 'name', 'budget', 'cost', 'balance', 'pct', 'plan', 'ptype', 'rule_tag', 'roi', 'roi_prev')}
                     for r in (hits or [])[:20]],
        }
        store['commands'].append(cmd)
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return cmd


def enqueue_open(mon, url, exact=False):
    """点击「开始监控」/ 绑定网址后跳转：让该账号所在浏览器的扩展打开（或激活）网址标签。
    exact=True（绑定网址后跳转）：只找同一网址的标签，没有就新开这个网址，不替换成别的调控页。"""
    with lock:
        store['cmd_seq'] += 1
        cmd = {
            'seq': store['cmd_seq'], 'action': 'open', 'ts': time.time(),
            'fullscreen': False, 'maximized': True,
            'browserId': mon.get('browser_id') or '',
            'monitor': mon.get('key') or '',
            'aavid': mon.get('aavid') or '',
            'name': mon.get('name') or '',
            'url': url,
            'exact_url': bool(exact),
            'tab_id': _pick_tab_from_mon(mon),
        }
        store['commands'].append(cmd)
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return cmd


def enqueue_activate(tab_id, browser_id='', monitor_key='', url='', name=''):
    """直播间设置里点某张被标记的监控网页：只让该网页所在浏览器的扩展切到那个标签并置前（不刷新、不改动页面）。"""
    with lock:
        store['cmd_seq'] += 1
        cmd = {
            'seq': store['cmd_seq'], 'action': 'activate', 'ts': time.time(),
            'fullscreen': False, 'maximized': False,
            'browserId': browser_id or '',
            'monitor': monitor_key or '',
            'name': name or '',
            'url': url or '',
            'tab_id': tab_id,
        }
        store['commands'].append(cmd)
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return cmd


def enqueue_assistant(action, browser_id, name=''):
    """软件「🛠 追投助手」入口：让指定浏览器的扩展打开追投工作台（assistant_open）或打开 / 收起页面追投面板（assistant_toggle）。
    追投助手（原同事的「千川追投批量助手」）已合并进扩展；它的数据存在各自浏览器的扩展存储里，所以按浏览器下发。"""
    with lock:
        store['cmd_seq'] += 1
        cmd = {
            'seq': store['cmd_seq'], 'action': action, 'ts': time.time(),
            'fullscreen': False, 'maximized': False,
            'browserId': browser_id or '',
            'name': name or '',
        }
        store['commands'].append(cmd)
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return cmd


def enqueue_monitor_pause(monitor_key, paused):
    """单个直播间 暂停 / 恢复监控：通知对应浏览器的扩展停止 / 恢复采集上报。"""
    with lock:
        mon = store['monitors'].get(monitor_key) or {}
        bid = mon.get('browser_id') or ''
        if not bid and str(monitor_key).startswith('b:'):
            bid = str(monitor_key).split(':')[1]
        store['cmd_seq'] += 1
        cmd = {
            'seq': store['cmd_seq'],
            'action': 'pause_monitor' if paused else 'resume_monitor',
            'ts': time.time(),
            'fullscreen': False,
            'browserId': bid,
            'monitor': monitor_key,
            'acct': mon.get('acct') or '',   # 按账号单独暂停（同一浏览器里别的账号照常采集）
            'name': mon_display(mon) if mon else '',
        }
        store['commands'].append(cmd)
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return cmd


def enqueue_extension_reload(only_bids=None):
    """软件顶部「自动更新扩展」：给在线浏览器的扩展登记一条重载指令；
    扩展 1 秒内轮询到后会执行 chrome.runtime.reload()，从磁盘重新加载最新扩展文件。
    only_bids 不为 None 时只通知这些浏览器（离线浏览器跳过，避免把它重新打开）。"""
    allow = set(only_bids) if only_bids is not None else None
    with lock:
        bids = []
        for m in store['monitors'].values():
            b = str(m.get('browser_id') or '').strip()
            if b and b not in bids and (allow is None or b in allow):
                bids.append(b)
        seqs = {}
        for b in bids:
            store['cmd_seq'] += 1
            seqs[b] = store['cmd_seq']
            store['commands'].append({
                'seq': store['cmd_seq'], 'action': 'reload_extension', 'ts': time.time(),
                'fullscreen': False, 'browserId': b, 'name': '',
            })
        store['ext_reload_seq'] = seqs
        store['commands'] = [c for c in store['commands']
                             if time.time() - c['ts'] < 300][-30:]
    return bids


def _ver_tuple(s):
    parts = re.findall(r'\d+', str(s or ''))[:3]
    while len(parts) < 3:
        parts.append('0')
    try:
        return tuple(int(x) for x in parts)
    except Exception:
        return (0, 0, 0)


def _strict_round_fresh(m):
    """该浏览器扩展是否支持「每轮开始时先上报本轮开始心跳」（1.9.8+）。"""
    return _ver_tuple(m.get('ext_ver') or '') >= MIN_VER_STRICT_FRESH


def mon_deadline(m):
    """该账号本轮数据最晚有效时间：过了这个时间还没收到新数据，就视为未检测到（不沿用旧数据）。"""
    ts = float(m.get('last_ts') or 0)
    if not ts:
        return 0.0
    if not _strict_round_fresh(m):
        return ts + STALE_SECONDS
    d = ts + SCAN_PERIOD_MIN * 60 + ROUND_START_SLACK
    rts = float(m.get('round_ts') or 0)
    if rts > ts:
        d = max(d, rts + ROUND_GRACE_SECONDS)
    return d


def mon_is_online(m, now=None):
    now = time.time() if now is None else now
    ts = float(m.get('last_ts') or 0)
    return bool(ts) and now <= mon_deadline(m)


def mon_is_refreshing(m, now=None):
    """本轮已开始刷新（收到本轮心跳）但新数据还没到：卡片显示「本轮刷新中」。"""
    now = time.time() if now is None else now
    ts = float(m.get('last_ts') or 0)
    rts = float(m.get('round_ts') or 0)
    return bool(rts > ts and now - rts < ROUND_GRACE_SECONDS and mon_is_online(m, now))


def mon_has_monitor_page(m):
    return any(p.get('monitor') for p in (m.get('pages') or []))


def _today_monitor_url(u):
    """把保存的监控页地址里的日期范围 dr= 改成今天（避免第二天打开看到旧日期数据）。"""
    try:
        today = datetime.now().strftime('%Y-%m-%d')
        if re.search(r'([?&]dr=)[^&#]*', u):
            return re.sub(r'([?&]dr=)[^&#]*',
                          lambda m: m.group(1) + today + '%2C' + today, u)
    except Exception:
        pass
    return u


def page_url_key(u):
    """页面 URL 比对键：域名+路径+|aavid|adId（忽略日期等其它参数；扩展端 pageUrlKey 同算法）。"""
    try:
        p = urlparse(str(u or '').strip())
        q = parse_qs(p.query or '')
        aavid = (q.get('aavid') or [''])[0]
        adid = (q.get('adId') or [''])[0]
        path = (p.path or '/').rstrip('/') or '/'
        return '%s%s|%s|%s' % ((p.netloc or '').lower(), path, aavid, adid)
    except Exception:
        return str(u or '')[:300]


def monitor_entry_url(m):
    """账号「开始监控」要打开的地址：优先「直播间设置」绑定的直播间网址，其次上次监控页（日期改今天），否则按户ID进入投放管理。"""
    b = str(m.get('bind_url') or '').strip()
    if b.lower().startswith('http://') or b.lower().startswith('https://'):
        return _today_monitor_url(b) if 'qianchuan.jinritemai.com' in b else b
    u = str(m.get('monitor_url') or '').strip()
    if u.startswith('http') and 'qianchuan.jinritemai.com' in u:
        return _today_monitor_url(u)
    aavid = str(m.get('aavid') or '').strip()
    if aavid:
        return 'https://qianchuan.jinritemai.com/uni-prom?aavid=%s' % aavid
    return QIANCHUAN_HOME


def _is_deleted_account(bid, aavid, acct=''):
    """该上报是否属于已被用户删除的账号（忽略其上报，直到在「添加账号」里恢复）。
    同一浏览器里别的千川户 / 别的标签分组（不同户ID 或不同 acct）不算，仍按新账号保存。
    调用方需已持 lock。"""
    bid = str(bid or '')
    aavid = str(aavid or '')
    acct = str(acct or '')
    for d in store.get('deleted') or []:
        db = str(d.get('browser_id') or '')
        da = str(d.get('aavid') or '')
        dc = str(d.get('acct') or '')
        if aavid and da and aavid == da and (not bid or not db or bid == db):
            return True
        if acct and dc and acct == dc and (not bid or not db or bid == db):
            return True
        # 老记录既没户ID 也没账号分组键：按浏览器整体忽略（旧版单账号时的语义）
        if bid and db and bid == db and not (aavid and da) and not (acct and dc) and (not acct or not dc):
            return True
    return False


def prune_stale_runtime(now=None):
    """本轮没检测到新数据（超过本轮有效时间仍没有新上报）的账号：清空所有旧运行数据
    （任务、命中、余额/日预算/投放模式、直播间/直播状态、计划条数等），只保留账号标识
    （直播间名、千川户名、户ID、监控页地址），卡片显示「离线 · 未检测到新数据」。
    等浏览器重新打开并上报后，会自动显示新数据。调用方需已持 lock。"""
    now = time.time() if now is None else now
    changed = False
    for m in store['monitors'].values():
        ts = float(m.get('last_ts') or 0)
        if ts and not mon_is_online(m, now):
            if (m.get('rows') or m.get('hits') or m.get('orange') or m.get('plans')
                    or m.get('pages') or m.get('tab_count') or m.get('hl_key')
                    or m.get('last_alert_key') or m.get('last_alert_at')
                    or m.get('last_orange_key') or m.get('last_empty_note')
                    or m.get('lives') or m.get('plan_types') is not None
                    or m.get('balance') is not None or m.get('daily') or m.get('mode')):
                m['rows'] = []
                m['hits'] = []
                m['orange'] = []
                m['plans'] = []
                m['pages'] = []
                m['tab_count'] = 0
                m['page_errors'] = []
                m['hl_key'] = ''
                m['last_alert_key'] = ''
                m['last_alert_at'] = 0
                m['last_orange_key'] = ''
                m['last_empty_note'] = ''
                # 本次没有检测到：旧余额 / 日预算 / 模式 / 直播间状态 / 计划条数全部清空，不再沿用上一轮
                m['balance'] = None
                m['daily'] = ''
                m['mode'] = ''
                m['lives'] = []
                m['plan_types'] = None
                m['last_account_note'] = ''
                m['round_ts'] = 0
                changed = True
    return changed


def process_round(payload):
    """扩展每轮开始（先 F5 刷新再采集）时发来的轻量心跳：记录本轮开始时间。
    同一浏览器里可能有多个账号（多个标签分组）：心跳按 browser_id 记到该浏览器下所有「此刻还在线」的
    账号上（已经离线的账号不会被同浏览器别的心跳带成在线）。到点还没收到某账号本轮上报 =
    该账号的标签分组被关掉 / 浏览器关闭，不再沿用上一轮旧数据。"""
    bid = str(payload.get('browserId') or '').strip()
    if not bid:
        return
    now = time.time()
    with lock:
        for m in store['monitors'].values():
            if str(m.get('browser_id') or '') != bid:
                continue
            if not mon_is_online(m, now):
                continue
            m['round_ts'] = now


def _reg_app_path(exe_name):
    paths = []
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            sub = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\%s' % exe_name
            try:
                with winreg.OpenKey(root, sub) as k:
                    v = winreg.QueryValue(k, None)
                    if v:
                        paths.append(os.path.expandvars(str(v).strip().strip('"')))
            except Exception:
                pass
    except Exception:
        pass
    return paths


BROWSER_USER_DATA = {
    'chrome': r'%LOCALAPPDATA%\Google\Chrome\User Data',
    'edge': r'%LOCALAPPDATA%\Microsoft\Edge\User Data',
    'brave': r'%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data',
}
_PROFILE_CACHE = {}   # browser_id -> (kind, profile_dir, profile_name)
_PROFILE_SUFFIX = ('官方旗舰店', '旗舰店', '专卖店', '品牌店', '官方店', '店铺', '小店', '店')


def _browser_kind(ua=''):
    low = (ua or '').lower()
    if 'edg/' in low or 'edge/' in low:
        return 'edge'
    if 'brave' in low:
        return 'brave'
    return 'chrome'


def _norm_prof(s):
    s = re.sub(r'[\s\-_·•|（）()\[\]【】]+', '', str(s or ''))
    for suf in _PROFILE_SUFFIX:
        if s.endswith(suf) and len(s) > len(suf):
            s = s[:-len(suf)]
            break
    return s.lower()


def _read_local_state_profiles(user_data):
    """读取浏览器 User Data\\Local State 里的全部个人资料：{目录名: {name, shortcut}}。"""
    out = {}
    try:
        with open(os.path.join(user_data, 'Local State'), 'r', encoding='utf-8') as f:
            j = json.load(f)
    except Exception:
        return out
    ic = ((j.get('profile') or {}).get('info_cache') or {})
    if not isinstance(ic, dict):
        return out
    for d, v in ic.items():
        if not isinstance(v, dict):
            continue
        if not os.path.isdir(os.path.join(user_data, d)):
            continue
        out[d] = {'name': str(v.get('name') or '').strip(),
                  'shortcut': str(v.get('shortcut_name') or '').strip()}
    return out


def _profile_dir_by_storage(user_data, browser_id):
    """扩展把 qcBrowserId 存在 chrome.storage.local（位于该个人资料目录下的 LevelDB），
    扫描各个人资料的扩展本地存储，反查这个 browserId 属于哪个个人资料目录（如 Profile 3）。"""
    bid = str(browser_id or '').strip()
    if not bid:
        return ''
    needle = bid.encode('utf-8', 'ignore')
    try:
        names = os.listdir(user_data)
    except Exception:
        return ''
    cands = []
    for d in names:
        les = os.path.join(user_data, d, 'Local Extension Settings')
        if os.path.isdir(les):
            try:
                mt = os.path.getmtime(les)
            except Exception:
                mt = 0
            cands.append((mt, d, les))
    cands.sort(reverse=True)          # 最近用过的个人资料优先，命中即返回
    for _mt, d, les in cands:
        try:
            exts = os.listdir(les)
        except Exception:
            continue
        for ext in exts:
            ed = os.path.join(les, ext)
            try:
                files = os.listdir(ed)
            except Exception:
                continue
            for fn in files:
                if not (fn.endswith('.log') or fn.endswith('.ldb') or fn.endswith('.sst')):
                    continue
                p = os.path.join(ed, fn)
                try:
                    if os.path.getsize(p) > 24 * 1024 * 1024:
                        continue
                    with open(p, 'rb') as fh:
                        if needle in fh.read():
                            return d
                except Exception:
                    continue
    return ''


def _profile_dir_by_name(profs, hints):
    """兜底：按个人资料名称（Chrome 右上角头像菜单里的名字）与直播间名 / 千川户名匹配。"""
    hs = []
    for h in (hints or []):
        n = _norm_prof(h)
        if len(n) >= 2 and n not in hs:
            hs.append(n)
    if not hs:
        return ''
    best, best_score, second = '', 0, 0
    for d, v in profs.items():
        pnames = [_norm_prof(v.get('name')), _norm_prof(v.get('shortcut'))]
        m = re.search(r'[（(]([^（）()]+)[)）]', v.get('shortcut') or '')
        if m:
            pnames.append(_norm_prof(m.group(1)))
        pnames = [x for x in pnames if len(x) >= 2]
        sc = 0
        for pn in pnames:
            for h in hs:
                if pn == h:
                    sc = max(sc, 100 + len(pn))
                elif len(pn) >= 3 and len(h) >= 3 and (pn in h or h in pn):
                    sc = max(sc, 60 + min(len(pn), len(h)))
                else:
                    a = {pn[i:i + 2] for i in range(len(pn) - 1)}
                    b = {h[i:i + 2] for i in range(len(h) - 1)}
                    if a and b:
                        dice = 2.0 * len(a & b) / (len(a) + len(b))
                        if dice >= 0.75:
                            sc = max(sc, int(dice * 50))
        if sc > best_score:
            best, second, best_score = d, best_score, sc
        elif sc > second:
            second = sc
    if best and best_score >= 40 and best_score - second >= 8:
        return best
    return ''


def resolve_browser_profile(browser_id='', ua='', hints=None):
    """找出该账号浏览器对应的 Chrome 个人资料（多开 Profile）。
    返回 (kind, profile_dir, profile_name)；找不到返回 ('', '', '')。"""
    bid = str(browser_id or '').strip()
    if bid and bid in _PROFILE_CACHE:
        return _PROFILE_CACHE[bid]
    kind = _browser_kind(ua)
    ud = os.path.expandvars(BROWSER_USER_DATA.get(kind, ''))
    if not ud or not os.path.isdir(ud):
        return ('', '', '')
    profs = _read_local_state_profiles(ud)
    if not profs:
        return ('', '', '')
    d = ''
    try:
        d = _profile_dir_by_storage(ud, bid)
    except Exception:
        d = ''
    if not d:
        d = _profile_dir_by_name(profs, hints)
    if not d:
        return ('', '', '')
    res = (kind, d, (profs.get(d) or {}).get('name') or d)
    if bid:
        _PROFILE_CACHE[bid] = res
    return res


def _qc_browser_id_in_storage(storage_root):
    """在某个 Chrome 个人资料的 Local Extension Settings 里找本扩展写在 chrome.storage.local 的
    qcBrowserId（= 该个人资料里扩展的 browserId）。找到返回它的值，否则返回 ''。"""
    try:
        exts = os.listdir(storage_root)
    except Exception:
        return ''
    for ext in exts:
        ed = os.path.join(storage_root, ext)
        try:
            files = os.listdir(ed)
        except Exception:
            continue
        for fn in files:
            if not (fn.endswith('.log') or fn.endswith('.ldb') or fn.endswith('.sst')):
                continue
            p = os.path.join(ed, fn)
            try:
                if os.path.getsize(p) > 24 * 1024 * 1024:
                    continue
                with open(p, 'rb') as fh:
                    blob = fh.read()
            except Exception:
                continue
            i = blob.find(b'qcBrowserId')
            if i < 0:
                continue
            seg = blob[i:i + 160].decode('utf-8', 'ignore')
            m = re.search(r'"(b[0-9a-z]{4,40})"', seg)
            if m:
                return m.group(1)
    return ''


def scan_extension_browsers():
    """扫描本机 Chrome / Edge / Brave 的所有个人资料：找出装了本扩展（有 qcBrowserId）的个人资料。
    返回 [{kind, browser, profile_dir, profile_name, browser_id}]（每个个人资料一条）。"""
    kind_name = {'chrome': 'Chrome', 'edge': 'Edge', 'brave': 'Brave'}
    out = []
    for kind, tpl in BROWSER_USER_DATA.items():
        ud = os.path.expandvars(tpl or '')
        if not ud or not os.path.isdir(ud):
            continue
        profs = _read_local_state_profiles(ud)
        try:
            dirs = os.listdir(ud)
        except Exception:
            continue
        for d in dirs:
            les = os.path.join(ud, d, 'Local Extension Settings')
            if not os.path.isdir(les):
                continue
            bid = _qc_browser_id_in_storage(les)
            if not bid:
                continue
            out.append({'kind': kind, 'browser': kind_name.get(kind, kind),
                        'profile_dir': d,
                        'profile_name': (profs.get(d) or {}).get('name') or d,
                        'browser_id': bid})
    return out


def profile_dir_exists_locally(profile_dir):
    """这个 Chrome 个人资料目录在本机是否存在（存档可能来自别的电脑）。"""
    d = str(profile_dir or '').strip()
    if not d:
        return False
    for tpl in BROWSER_USER_DATA.values():
        ud = os.path.expandvars(tpl or '')
        if ud and os.path.isdir(os.path.join(ud, d)):
            return True
    return False


def _find_browser_exe(ua=''):
    """按上次上报的 UA 优先找 Chrome / Edge（用于账号浏览器没开时自动启动）。"""
    order = {'edge': ['edge', 'chrome'],
             'brave': ['brave', 'chrome', 'edge']}.get(_browser_kind(ua), ['chrome', 'edge'])
    meta = {
        'chrome': ('chrome.exe', [
            r'%ProgramFiles%\Google\Chrome\Application\chrome.exe',
            r'%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe',
            r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe']),
        'edge': ('msedge.exe', [
            r'%ProgramFiles%\Microsoft\Edge\Application\msedge.exe',
            r'%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe']),
        'brave': ('brave.exe', [
            r'%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe',
            r'%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe',
            r'%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe']),
    }
    for name in order:
        exe_name, paths = meta[name]
        for c in _reg_app_path(exe_name) + [os.path.expandvars(p) for p in paths]:
            if c and os.path.isfile(c):
                return c, name
    return '', ''


def open_url_in_browser(url, ua='', browser_id='', hints=None, profile_dir=''):
    """兜底：启动 / 唤醒对应浏览器，并用该账号自己的浏览器个人资料（多开 Profile）打开 url。
    返回 (ok, 说明)。"""
    exe, name = _find_browser_exe(ua)
    if not exe:
        return False, '未找到 Chrome / Edge 浏览器'
    pdir = str(profile_dir or '').strip()
    pname = ''
    # 存档里的个人资料目录可能是别的电脑的（例如发送给同事的存档）：本机没有这个个人资料就不能用，
    # 否则 Chrome 会拿这个目录名新建一个空白个人资料窗口（看起来像「新建了一个浏览器登录」）
    if pdir and not profile_dir_exists_locally(pdir):
        pdir = ''
    if not pdir and (browser_id or hints):
        try:
            kind, pdir, pname = resolve_browser_profile(browser_id, ua, hints)
        except Exception:
            pdir, pname = '', ''
    try:
        flags = (0x00000008 | 0x00000200) if os.name == 'nt' else 0  # DETACHED | NEW_GROUP
        args = [exe]
        if pdir:
            # 关键：指定个人资料，否则 Chrome 只会用默认 / 上次使用的那个身份打开
            args.append('--profile-directory=%s' % pdir)
        args.append(url)
        subprocess.Popen(args, close_fds=True, creationflags=flags)
        label = {'chrome': 'Chrome', 'edge': 'Edge', 'brave': 'Brave'}.get(name, name)
        if pdir:
            return True, '%s 个人资料「%s」(%s)' % (label, pname or pdir, pdir)
        return True, '%s（%s）' % (label, exe)
    except Exception as e:
        return False, str(e)


BROWSER_HINTS = ('Google Chrome', 'Microsoft Edge', 'Chromium', 'Brave', 'Vivaldi',
                 'Opera', '360', 'QQ浏览器', 'QQBrowser', '夸克', 'Quark', '搜狗', 'Sogou')
FOCUS_KW = (('投放管理', 120), ('调控', 100), ('千川', 90), ('计划', 18), ('广告', 8))


def _is_browser_title(title):
    t = (title or '').strip()
    return any(h in t for h in BROWSER_HINTS) or t.endswith('浏览器')


def list_browser_windows():
    """枚举所有 Chromium 系浏览器顶层窗口（Chrome/Edge/360 等），按 Z 序从上到下。
    排除 WorkBuddy / 飞书 / QQ宠物 这类同样用 Chrome_WidgetWin 的套壳应用。"""
    u = ctypes.windll.user32
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    out = []

    def each(h, _):
        if not u.IsWindowVisible(h):
            return True
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, cls, 128)
        if 'Chrome_WidgetWin' not in cls.value:
            return True
        n = u.GetWindowTextLengthW(h)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        title = buf.value
        if not _is_browser_title(title):
            return True
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        rect = wt.RECT()
        u.GetWindowRect(h, ctypes.byref(rect))
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        out.append({'hwnd': h, 'title': title, 'pid': pid.value,
                    'minimized': bool(u.IsIconic(h)), 'area': area})
        return True

    u.EnumWindows(CB(each), 0)
    return out


def _window_score(w):
    s = 0
    for kw, wt_ in FOCUS_KW:
        if kw in w['title']:
            s += wt_
    if 'Google Chrome' in w['title']:
        s += 6
    if not w['minimized']:
        s += 2
    return s


def _activate_window(hwnd):
    """把指定顶层窗口恢复、取消最小化并真正拉到前台（跨进程/解锁前台锁）。"""
    u = ctypes.windll.user32
    h = wt.HWND(hwnd)
    # 仅最小化时恢复：全屏/最大化窗口保持原状态，避免把浏览器全屏还原成小窗
    if u.IsIconic(h):
        u.ShowWindow(h, 9)                      # SW_RESTORE
    # 轻敲一次 ALT，解除系统的前台锁（不改变任何应用状态）
    u.keybd_event(0x12, 0, 0, 0)
    u.keybd_event(0x12, 0, 2, 0)
    try:
        u.SwitchToThisWindow(h, True)
    except Exception:
        pass
    fg = u.GetForegroundWindow()
    tid_fg = u.GetWindowThreadProcessId(fg, 0) if fg else 0
    tid_me = ctypes.windll.kernel32.GetCurrentThreadId()
    attached = False
    if tid_fg and tid_fg != tid_me:
        attached = bool(u.AttachThreadInput(tid_me, tid_fg, True))
    u.BringWindowToTop(h)
    u.SetForegroundWindow(h)
    if attached:
        u.AttachThreadInput(tid_me, tid_fg, False)
    if u.GetForegroundWindow() != hwnd:
        # 兜底：只有还没到前台才短暂 TOPMOST 再还原；正常情况不碰窗口层级/状态，
        # 以免把 Chrome 的全屏（F11）顶掉变成最大化/窗口模式
        try:
            flags = 0x0001 | 0x0002 | 0x0040            # NOSIZE | NOMOVE | SHOWWINDOW
            u.SetWindowPos(h, wt.HWND(-1), 0, 0, 0, 0, flags)   # TOPMOST
            u.SetWindowPos(h, wt.HWND(-2), 0, 0, 0, 0, 0x0001 | 0x0002)  # NOTOPMOST
            u.SwitchToThisWindow(h, True)
            u.SetForegroundWindow(h)
        except Exception:
            pass
    return u.GetForegroundWindow() == hwnd


def focus_chrome():
    """把千川所在的浏览器窗口拉到前台。
    返回 (是否置前成功, 窗口标题, 标题是否命中千川关键词)。"""
    try:
        wins = list_browser_windows()
        if not wins:
            return False, '', False
        # 分数高者优先；同分时保持 Z 序（更靠上的窗口优先）
        idx, w = max(enumerate(wins), key=lambda p: (_window_score(p[1]), -p[0]))
        matched = _window_score(w) >= 18
        ok = _activate_window(w['hwnd'])
        return ok, w['title'], matched
    except Exception:
        return False, '', False


def _already_running():
    """双击第二次时检测到已运行的实例（端口 8765 有响应）。"""
    try:
        import urllib.request
        with urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=1.2) as r:
            return b'"ok"' in r.read()
    except Exception:
        return False


def bring_window_by_title(keyword):
    """按标题关键词找到窗口并置前（用于重复启动时唤起已运行实例）。"""
    try:
        u = ctypes.windll.user32
        CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        hit = []

        def each(h, _):
            if not u.IsWindowVisible(h):
                return True
            n = u.GetWindowTextLengthW(h)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, buf, n + 1)
            if keyword in buf.value:
                hit.append(h)
                return False
            return True

        u.EnumWindows(CB(each), 0)
        if hit:
            return _activate_window(hit[0])
    except Exception:
        pass
    return False


def _wait_ack(seq, timeout=3.2):
    """等扩展对某条指令的确认；返回 ack 字典或 None。"""
    end = time.time() + timeout
    while time.time() < end:
        with lock:
            a = store['acks'].get(str(seq))
        if a:
            return a
        time.sleep(0.15)
    with lock:
        return store['acks'].get(str(seq))


def _ext_online():
    """本机扩展最近是否有上报（判断扩展是否已加载 / 在线）。"""
    with lock:
        ts = store['last_ts']
    return bool(ts) and (time.time() - ts <= STALE_SECONDS)


def _auto_focus_browser(seq, label):
    """红色预警触发：由命中任务所在直播间的扩展完成「切到监控的调控计划列表 → 保持最大化 →
    圈选命中任务」。这里不再用系统 API 去拉浏览器窗口/改窗口层级：那会把浏览器窗口状态
    弄乱，多开浏览器时还可能把别的直播间窗口拉到前面。
    只有确认扩展不在线（没装 / 已停用）时，才退回把浏览器窗口置前。"""
    if _wait_ack(seq, 3.2):
        return                      # 扩展已确认：/ack 里已写日志（含是否全屏）
    if not _ext_online():
        ok, win, matched = focus_chrome()
        if win:
            log('已自动切到浏览器窗口：%s%s' % (win[:48], '' if ok else '（置前未确认，可能被系统拦截）'))
        else:
            log('未能自动切到浏览器：未找到已打开的 Chrome / Edge 窗口（请先打开千川后台）')
    _watch_auto_jump(seq, label)


def _watch_auto_jump(seq, label):
    """触发后 9 秒仍没有扩展的圈选确认：提示一次（3 分钟内不重复刷屏）。"""
    time.sleep(9.0)
    with lock:
        if store['acks'].get(str(seq)):
            return
        now = time.time()
        if now - store.get('last_auto_warn', 0) < 180:
            return
        store['last_auto_warn'] = now
    log('自动切换未确认（%s）：扩展未回报「已切到调控计划列表并最大化」；'
        '若未自动切换/最大化，请到 chrome://extensions 点本扩展的刷新图标（更新到最新版），并在调控页按 F5' % label)


def _watch_jump(seq, label):
    """等待扩展确认定位；扩展在线就交给扩展切标签并保持最大化（不切 F11 全屏），
    扩展不在线时才退回把浏览器窗口置前并提示。"""
    if _wait_ack(seq, 3.2):
        return                      # 扩展已确认：/ack 里已写日志（含是否全屏）
    with lock:
        last_ts = store['last_ts']
    now = time.time()
    if not last_ts:
        log('跳转提示：扩展从未上报数据——请运行「1_先安装扩展.bat」加载扩展；当前只置前浏览器窗口，无法自动切到调控页并圈选任务')
        focus_chrome()
        return
    if now - last_ts > STALE_SECONDS:
        log('跳转提示：扩展已 %d 秒无上报（可能被刷新/停用）——请到 chrome://extensions 刷新扩展后重试；当前只置前浏览器窗口'
            % int(now - last_ts))
        focus_chrome()
        return
    # 扩展在线但还没确认（页面可能正在刷新/注入脚本）：再等一会儿
    if not _wait_ack(seq, 5.0):
        log('跳转提示：扩展 8 秒内未确认圈选（%s）——请确认千川后台标签仍打开且停在投放管理页' % label)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _plan_type_counts(pages_info, rows=None):
    """统计单个账号（浏览器）当前在监控的追投计划条数：只数调控表里的追投计划
    （扩展已跳过主计划），按「追投方式」列分类：控成本追投 → 控成本计划，放量追投 → 放量计划。
    页面没有「追投方式」列（旧版扩展 / 非调控页）时返回 None（界面显示「—」）。"""
    has_col = any(isinstance(p.get('plan_types'), dict) for p in (pages_info or []))
    if not has_col:
        return None
    cost = volume = 0
    for r in (rows or []):
        t = str((r or {}).get('ptype') or '')
        if '控成本' in t:
            cost += 1
        elif '放量' in t:
            volume += 1
    if rows is None:
        # 没有行数据时按页面计数兜底（此刻通常为 0 条调控中任务）
        for p in (pages_info or []):
            pt = p.get('plan_types')
            if not isinstance(pt, dict):
                continue
            try:
                cost = max(cost, int(pt.get('cost') or 0))
                volume = max(volume, int(pt.get('volume') or 0))
            except (TypeError, ValueError):
                pass
    return {'cost': cost, 'volume': volume}


def fmt_age(sec):
    """把秒数格式化成「x 秒 / x 分 x 秒 / x 小时 x 分」。"""
    sec = int(max(0, sec))
    if sec < 60:
        return '%d 秒' % sec
    if sec < 3600:
        return '%d 分 %d 秒' % (sec // 60, sec % 60)
    if sec < 86400:
        return '%d 小时 %d 分' % (sec // 3600, (sec % 3600) // 60)
    return '%d 天' % (sec // 86400)


def describe_pages(pages):
    if not pages:
        return '没有检测到千川标签页（请确认已打开千川后台并启用扩展）'
    mon = sum(1 for p in pages if p.get('monitor'))
    det = sum(1 for p in pages if p.get('detail'))
    other = len(pages) - det - mon
    parts = []
    if mon:
        parts.append('调控监控页 %d 个' % mon)
    if det:
        parts.append('计划详情页 %d 个（仅当前停在「调控」子标签才采集）' % det)
    if other:
        parts.append('其他千川页 %d 个' % other)
    s = '共 %d 个千川标签：%s。' % (len(pages), '，'.join(parts))
    if not mon:
        s += ('没找到停在「调控」子标签且能读到任务表的页面：请把专门看调控的标签切回「调控」，'
              '并到 chrome://extensions 点本扩展的刷新图标（更新到最新版）后在该页按 F5。')
    else:
        s += '调控页表格可能还没加载完，稍等或在该页点一次「刷新」按钮。'
    return s


BASE_RULE_ID = 'base'   # 默认规则（未命中其他规则时生效）：同样是规则列表里的一条，可编辑/删除


def default_rules(orange_pct=None, red_pct=None):
    """默认的预算档位规则（与旧版硬编码档位完全等价）：
      · 预算 < 200：占比 ≥40% 橙 / ≥50% 红；
      · 预算 > 2000：余额 <800 橙 / <500 红（优先于 >1000 档）；
      · 预算 > 1000：余额 <500 橙 / <300 红；
      · 默认规则（全部预算兜底，id='base'）：按消耗占比（初始 50% 橙 / 70% 红，以 store 为准），
        同时在规则管理里可像其他规则一样编辑或删除。"""
    o = float(store['warn_orange'] if orange_pct is None else orange_pct)
    r = float(store['warn_red'] if red_pct is None else red_pct)
    return [
        {'id': 'small', 'min': None, 'min_inc': False, 'max': TIER_SMALL_BUDGET,
         'max_inc': False, 'mode': 'pct',
         'orange': TIER_SMALL_ORANGE_PCT, 'red': TIER_SMALL_RED_PCT},
        {'id': 'high', 'min': TIER_HIGH_BUDGET, 'min_inc': False, 'max': None,
         'max_inc': False, 'mode': 'remain',
         'orange': TIER_HIGH_ORANGE_LEFT, 'red': TIER_HIGH_RED_LEFT},
        {'id': 'mid', 'min': TIER_MID_BUDGET, 'min_inc': False, 'max': None,
         'max_inc': False, 'mode': 'remain',
         'orange': TIER_MID_ORANGE_LEFT, 'red': TIER_MID_RED_LEFT},
        {'id': BASE_RULE_ID, 'min': None, 'min_inc': False, 'max': None,
         'max_inc': False, 'mode': 'pct', 'orange': o, 'red': r},
    ]


def get_base_rule(rules=None):
    """取「默认规则」条目（id='base'）；被删除后返回 None。"""
    rs = store['rules'] if rules is None else rules
    for rl in rs or []:
        if isinstance(rl, dict) and rl.get('id') == BASE_RULE_ID:
            return rl
    return None


def sync_warn_from_base(rules=None):
    """默认规则是占比方式时，把它的阈值同步到 warn_orange / warn_red（旧协议与状态接口兼容用）。"""
    rl = get_base_rule(rules)
    if not rl or rl.get('mode') == 'remain':
        return
    try:
        o, r = float(rl.get('orange')), float(rl.get('red'))
        if 0 < o < r <= 100:
            store['warn_orange'], store['warn_red'] = o, r
    except (TypeError, ValueError):
        pass


def new_base_rule(orange_pct=None, red_pct=None):
    """新建一条「默认规则」：全部预算、按消耗占比。"""
    o = float(store['warn_orange'] if orange_pct is None else orange_pct)
    r = float(store['warn_red'] if red_pct is None else red_pct)
    if not (0 < o < r <= 100):
        o, r = 50.0, 75.0
    return {'id': BASE_RULE_ID, 'min': None, 'min_inc': False, 'max': None,
            'max_inc': False, 'mode': 'pct', 'orange': o, 'red': r}


def new_rule_id(used=None):
    """生成不重复的规则 id。"""
    used = set(used or ())
    base = 'r%d' % int(time.time() * 1000)
    rid = base
    n = 0
    while rid in used:
        n += 1
        rid = base + '_%d' % n
    return rid


def _num_or_none(v):
    if v is None or v == '':
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return x


def normalize_rule(d):
    """校验并规范化一条规则；非法返回 None。mode: 'pct' 按占比 / 'remain' 按剩余预算。"""
    if not isinstance(d, dict):
        return None
    mode = 'remain' if str(d.get('mode')) in ('remain', 'left', 'balance') else 'pct'
    mn = _num_or_none(d.get('min'))
    mx = _num_or_none(d.get('max'))
    if d.get('min') not in (None, '') and mn is None:
        return None
    if d.get('max') not in (None, '') and mx is None:
        return None
    if mn is not None and mn < 0:
        return None
    if mx is not None and mx < 0:
        return None
    if mn is not None and mx is not None and mn >= mx:
        return None
    o = _num_or_none(d.get('orange'))
    r = _num_or_none(d.get('red'))
    if o is None or r is None:
        return None
    if mode == 'pct':
        if not (0 < o < r <= 100):
            return None
    else:
        if not (0 <= r < o):
            return None
    rid = str(d.get('id') or '').strip()[:40] or new_rule_id()
    return {
        'id': rid,
        'min': mn,
        'min_inc': bool(d.get('min_inc')) if mn is not None else False,
        'max': mx,
        'max_inc': bool(d.get('max_inc')) if mx is not None else False,
        'mode': mode,
        'orange': o,
        'red': r,
    }


def sanitize_rules(raw):
    """清洗规则列表（去重 id、丢弃非法项）；不是列表时返回空列表。"""
    out = []
    if not isinstance(raw, list):
        return out
    seen = set()
    for item in raw[:40]:
        rl = normalize_rule(item)
        if rl is None:
            continue
        if rl['id'] in seen:
            rl['id'] = new_rule_id(seen)
        seen.add(rl['id'])
        out.append(rl)
    return out


def new_roi_rule_id(existing=None):
    used = set(existing or [])
    base = 'roi-%d' % int(time.time() * 1000)
    rid = base
    n = 1
    while rid in used:
        n += 1
        rid = '%s-%d' % (base, n)
    return rid


def normalize_roi_rule(d):
    """校验并规整一条 调控支付ROI 预警规则；非法返回 None。
    {id, enabled, min_cost, kind('value'|'drop'), orange, red}"""
    if not isinstance(d, dict):
        return None
    try:
        o = float(d.get('orange'))
        r = float(d.get('red'))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(o) and math.isfinite(r)):
        return None
    try:
        mn = float(d.get('min_cost') or 0.0)
    except (TypeError, ValueError):
        mn = 0.0
    if not math.isfinite(mn) or mn < 0:
        mn = 0.0
    kind = 'drop' if str(d.get('kind') or '').strip() == 'drop' else 'value'
    if kind == 'value':
        if not (0 < r <= o):          # ROI ≤ 阈值：红色阈值不能高于橙色阈值
            return None
    else:
        if not (0 < o < r <= 1000):    # 下降 ≥ 阈值%：橙色要小于红色
            return None
    rid = str(d.get('id') or '').strip()[:40]
    return {'id': rid, 'enabled': bool(d.get('enabled', True)), 'min_cost': mn,
            'kind': kind, 'orange': o, 'red': r}


def sanitize_roi_rules(raw):
    out = []
    if not isinstance(raw, list):
        return out
    used = []
    for item in raw[:40]:
        rl = normalize_roi_rule(item)
        if rl is None:
            continue
        if not rl['id'] or rl['id'] in used:
            rl['id'] = new_roi_rule_id(used)
        used.append(rl['id'])
        out.append(rl)
    return out


def roi_rule_desc(rr):
    """一条 ROI 规则的一句话说明（主界面摘要 / 规则列表用）。"""
    try:
        mn = float(rr.get('min_cost') or 0.0)
    except (TypeError, ValueError):
        mn = 0.0
    pre = ('消耗>%g ' % mn) if mn > 0 else ''
    if str(rr.get('kind') or '') == 'drop':
        return '%sROI较上轮↓≥%g%%橙 / ≥%g%%红' % (pre, rr.get('orange'), rr.get('red'))
    return '%sROI≤%g橙 / ≤%g红' % (pre, rr.get('orange'), rr.get('red'))


# ── 流速监测 · 推荐重建（多规则自定义 + 当天全天数据）──────────────────────

def new_flow_rule_id(existing=None):
    used = set(str(x) for x in (existing or []))
    n = int(time.time() * 1000)
    rid = 'flow-%d' % n
    while rid in used:
        n += 1
        rid = 'flow-%d' % n
    return rid


def normalize_flow_rule(d):
    """校验一条流速推荐重建规则。字段：
      win_min  环比对比时间（分钟）：最近 win_min 分钟的流速 vs 之前 win_min 分钟的流速；low 规则里为每轮时长
      min_cost 已消耗金额前置条件（元）：该任务当前调控消耗 ≥ 该值才判（0 = 不限制）
      min_v    最低基准流速（元/分钟）：前一段流速低于它不判（过滤小额噪音；0 = 不限制；仅 pct/amt）
      kind     'pct' 环比下降比例（value 为 %，1~100）
               'amt' 环比下降金额（value 为 元/分钟，如 0.5）
               'low' 多轮数据检测调控消耗金额过低（连续 rounds 轮、每轮 win_min 分钟，每轮新增消耗都 < value 元）
      rounds   low 规则的连续轮数（2~30）"""
    if not isinstance(d, dict):
        return None
    kind = d.get('kind')
    if kind not in ('pct', 'amt', 'low'):
        return None
    try:
        win = float(d.get('win_min'))
        mc = float(d.get('min_cost') or 0.0)
        mv = float(d.get('min_v') or 0.0)
        val = float(d.get('value'))
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (win, mc, mv, val)):
        return None
    if not (1.0 <= win <= 720.0):
        return None
    if mc < 0 or mc > 1000000 or mv < 0 or mv > 100000 or val <= 0 or val > 1000000:
        return None
    if kind == 'pct' and not (1.0 <= val <= 100.0):
        return None
    try:
        rnd = int(float(d.get('rounds') or 3))
    except (TypeError, ValueError):
        rnd = 3
    if kind == 'low':
        if not (2 <= rnd <= 30):
            return None
    else:
        rnd = 3
    rid = str(d.get('id') or '').strip()[:40]
    return {'id': rid, 'enabled': bool(d.get('enabled', True)), 'win_min': win,
            'min_cost': mc, 'min_v': mv, 'kind': kind, 'value': val, 'rounds': rnd}


def sanitize_flow_rules(raw):
    out = []
    if not isinstance(raw, list):
        return out
    used = []
    for item in raw[:40]:
        rl = normalize_flow_rule(item)
        if rl is None:
            continue
        if not rl['id'] or rl['id'] in used:
            rl['id'] = new_flow_rule_id(used)
        used.append(rl['id'])
        out.append(rl)
    return out


def flow_rule_desc(rr):
    """一条流速规则的完整说明（设置列表 / 说明用）。"""
    try:
        kind = rr.get('kind') or 'pct'
        win = float(rr.get('win_min') or 0)
        mc = float(rr.get('min_cost') or 0)
        mv = float(rr.get('min_v') or 0)
        val = float(rr.get('value') or 0)
        rnd = int(rr.get('rounds') or 3)
    except (TypeError, ValueError):
        return '流速规则'
    pre = ''
    if mc > 0:
        pre += '已消耗≥%g元 · ' % mc
    if kind == 'low':
        return pre + '每%g分钟为1轮，连续%d轮每轮消耗<%g元' % (win, rnd, val)
    if kind == 'amt':
        if mv > 0:
            pre += '基准≥%g元/分 · ' % mv
        return pre + '环比%g分钟 流速下降≥%g元/分' % (win, val)
    if mv > 0:
        pre += '基准≥%g元/分 · ' % mv
    return pre + '环比%g分钟 流速下降≥%g%%' % (win, val)


def _flow_today(now):
    return datetime.fromtimestamp(now).strftime('%Y-%m-%d')


def flow_day_roll(fd, now):
    """换天清零：当天全天数据只保留今天的样本。返回 {'date','samples'}。"""
    day = _flow_today(now)
    if not isinstance(fd, dict) or fd.get('date') != day:
        return {'date': day, 'samples': {}}
    sm = fd.get('samples') if isinstance(fd.get('samples'), dict) else {}
    return {'date': day, 'samples': sm}


def flow_samples_add(samples, rows, now):
    """把本轮 rows 的（now, 调控消耗）并入当天样本 dict（返回新 dict；保留当天其它任务的样本）。"""
    out = {}
    for k, pts in (samples or {}).items():
        if not isinstance(pts, list):
            continue
        arr = []
        for p in pts:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                try:
                    arr.append([float(p[0]), float(p[1])])
                except (TypeError, ValueError):
                    pass
        if arr:
            out[str(k)] = arr[-FLOW_DAY_KEEP:]
    for r in (rows or []):
        k = str(r.get('id') or r.get('name') or '')
        if not k:
            continue
        try:
            c = float(r.get('cost'))
        except (TypeError, ValueError):
            continue
        pts = out.get(k) or []
        if pts and now < pts[-1][0] - 1e-6:
            pts = []                               # 时间倒退：该任务样本重来
        if pts and (now - pts[-1][0]) < FLOW_SAMPLE_MERGE:
            if abs(c - pts[-1][1]) >= 0.005:
                pts[-1] = [now, c]                 # 很近的补报且消耗变了：更新最后一点
        else:
            pts.append([now, c])
        out[k] = pts[-FLOW_DAY_KEEP:]
    return out


def _flow_cost_at(pts, t, tol):
    """样本里找离 t 最近（时间差 ≤ tol）的点，返回 (ts, cost) 或 None。"""
    best = None
    for p in pts or []:
        try:
            ts, c = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        d = abs(ts - t)
        if d <= tol and (best is None or d < best[0]):
            best = (d, ts, c)
    if best is None:
        return None
    return best[1], best[2]


def _flow_tol(win_sec):
    return min(600.0, max(120.0, win_sec * FLOW_WIN_TOL))


def _flow_recent_velocity(pts):
    """预警列表「流速」列：最近 5 分钟平均流速（元/分钟）；样本不足返回 None。"""
    if not pts or len(pts) < 2:
        return None
    try:
        t1 = float(pts[-1][0]); c1 = float(pts[-1][1])
    except (TypeError, ValueError, IndexError):
        return None
    ref = _flow_cost_at(pts[:-1], t1 - FLOW_DISPLAY_WIN, _flow_tol(FLOW_DISPLAY_WIN))
    if ref is None:
        try:
            ref = (float(pts[-2][0]), float(pts[-2][1]))
        except (TypeError, ValueError, IndexError):
            ref = None
    if ref is None:
        return None
    dt_min = (t1 - ref[0]) / 60.0
    if dt_min < 0.4:
        return None
    return round((c1 - ref[1]) / dt_min, 2)


def eval_flow_row(r, pts, now, rules):
    """按流速规则评测一条任务行（就地写回字段）：
      flow      列表显示流速（最近 5 分钟平均，元/分钟）
      rebuild   是否推荐重建
      flow_hits 命中的规则短说明（如 ['环比15分↓68%'] 或 ['连续3轮消耗<10元']）
      flow_drop 排序用最大降幅（%，金额规则折算成 %；消耗过低规则记 0）"""
    try:
        cost = float(r.get('cost') or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    r['flow'] = _flow_recent_velocity(pts)
    r['rebuild'] = False
    r['flow_hits'] = []
    r['flow_drop'] = 0.0
    if not pts or not rules:
        return
    try:
        t_end = float(pts[-1][0]); c_end = float(pts[-1][1])
    except (TypeError, ValueError, IndexError):
        return
    hits = []
    max_drop = 0.0
    for rr in rules:
        if not isinstance(rr, dict) or not rr.get('enabled', True):
            continue
        try:
            kind = rr.get('kind') or 'pct'
            win = float(rr.get('win_min') or 0)
            mc = float(rr.get('min_cost') or 0)
            mv = float(rr.get('min_v') or 0)
            val = float(rr.get('value') or 0)
            rnd = int(rr.get('rounds') or 3)
        except (TypeError, ValueError):
            continue
        if win <= 0 or val <= 0:
            continue
        if mc > 0 and cost < mc:
            continue
        W = win * 60.0
        tol = _flow_tol(W)
        if kind == 'low':
            # 连续 rnd 个「win 分钟」窗口，每个窗口新增消耗都 < val 元 → 调控消耗金额过低
            ok = True
            prev_c = c_end
            for i in range(1, rnd + 1):
                p = _flow_cost_at(pts, t_end - i * W, tol)
                if p is None:
                    ok = False
                    break
                if (prev_c - p[1]) >= val:
                    ok = False
                    break
                prev_c = p[1]
            if ok:
                hits.append('连续%d轮消耗<%g元' % (rnd, val))
            continue
        p1 = _flow_cost_at(pts, t_end - W, tol)
        p2 = _flow_cost_at(pts, t_end - 2.0 * W, tol)
        if p1 is None or p2 is None:
            continue
        dt1 = (t_end - p1[0]) / 60.0
        dt2 = (p1[0] - p2[0]) / 60.0
        if dt1 < 0.4 or dt2 < 0.4:
            continue
        v_cur = (c_end - p1[1]) / dt1
        v_prev = (p1[1] - p2[1]) / dt2
        if v_prev <= 0:
            continue
        if mv > 0 and v_prev < mv:
            continue
        dp = (v_prev - v_cur) / v_prev * 100.0
        da = v_prev - v_cur
        if kind == 'amt':
            if da >= val:
                hits.append('环比%g分降%g元/分' % (win, round(da, 2)))
                if dp > max_drop:
                    max_drop = dp
        else:
            if dp >= val:
                hits.append('环比%g分↓%.0f%%' % (win, dp))
                if dp > max_drop:
                    max_drop = dp
    if hits:
        r['rebuild'] = True
        r['flow_hits'] = hits[:3]
    r['flow_drop'] = round(max_drop, 1) if max_drop > 0 else 0.0


def apply_flow_rules_to_monitor(mon, now, rules=None):
    """按当前规则 + 当天样本重判该直播间全部任务行（规则改动 / 启动加载后用）。返回被推荐重建的行。"""
    rs = rules if rules is not None else (store.get('flow_rules') or [])
    fd = flow_day_roll(mon.get('flow_day'), now) if isinstance(mon.get('flow_day'), dict) else None
    if fd is None:
        return []
    samples = fd.get('samples') or {}
    out = []
    for r in (mon.get('rows') or []):
        k = str(r.get('id') or r.get('name') or '')
        try:
            eval_flow_row(r, samples.get(k) or [], now, rs)
        except Exception:
            pass
        if r.get('rebuild'):
            out.append(r)
    return out


def rule_matches(rule, budget):
    """budget 是否落在该规则的预算范围内（边界严格按 min_inc / max_inc 判断）。"""
    b = float(budget or 0.0)
    mn, mx = rule.get('min'), rule.get('max')
    if mn is not None:
        if rule.get('min_inc'):
            if b < mn:
                return False
        elif b <= mn:
            return False
    if mx is not None:
        if rule.get('max_inc'):
            if b > mx:
                return False
        elif b >= mx:
            return False
    return True


def _rule_specificity(rule):
    """匹配优先级：范围更窄（更具体）的规则优先。
    两端都有界 > 单边有界 > 全部预算；同为单边时下界越高 / 上界越低越优先；
    同范围按列表先后。"""
    mn, mx = rule.get('min'), rule.get('max')
    if mn is not None and mx is not None:
        return (0, mx - mn)
    if mn is not None:
        return (1, -mn)
    if mx is not None:
        return (1, mx)
    return (2, 0.0)


def pick_rule(budget, rules=None):
    """选出预算对应的规则；没有规则匹配时返回 None（该任务不预警）。"""
    rs = store['rules'] if rules is None else rules
    best, best_key = None, None
    for i, rl in enumerate(rs or []):
        if not isinstance(rl, dict) or not rule_matches(rl, budget):
            continue
        key = _rule_specificity(rl) + (i,)
        if best_key is None or key < best_key:
            best_key, best = key, rl
    return best


def _fmt_num(x):
    return '%g' % float(x)


def rule_range_tag(rule):
    """规则预算范围的短标签：预算<200 / 预算>1000 / 预算300~500；全部预算返回 ''。"""
    mn, mx = rule.get('min'), rule.get('max')
    if mn is not None and mx is not None:
        return '预算%s~%s' % (_fmt_num(mn), _fmt_num(mx))
    if mn is not None:
        return '预算%s%s' % ('≥' if rule.get('min_inc') else '>', _fmt_num(mn))
    if mx is not None:
        return '预算%s%s' % ('≤' if rule.get('max_inc') else '<', _fmt_num(mx))
    return ''


def rule_range_label(rule):
    """规则预算范围的中文描述（规则管理 / 编辑窗用）。"""
    mn, mx = rule.get('min'), rule.get('max')
    if mn is not None and mx is not None:
        return '预算 %s %s 元 ～ %s %s 元' % (
            '不低于' if rule.get('min_inc') else '高于', _fmt_num(mn),
            '不高于' if rule.get('max_inc') else '低于', _fmt_num(mx))
    if mn is not None:
        return '预算 %s %s 元' % ('不低于' if rule.get('min_inc') else '高于', _fmt_num(mn))
    if mx is not None:
        return '预算 %s %s 元' % ('不高于' if rule.get('max_inc') else '低于', _fmt_num(mx))
    return '全部预算'


def rule_tag_for(rule, line):
    """命中/接近阈值时展示的规则短标签，例如「预算>1000 余额<300」「预算300~500 占比≥50%」。"""
    body = ('占比≥%g%%' % line) if rule.get('mode') == 'pct' else ('余额<%g' % line)
    prefix = rule_range_tag(rule)
    return (prefix + ' ' + body) if prefix else body


def rule_line_short(rule):
    """规则的一句话说明（主界面规则摘要用）。"""
    prefix = rule_range_tag(rule)
    if rule.get('mode') == 'pct':
        body = '占比 ≥%g%%橙 / ≥%g%%红' % (rule.get('orange'), rule.get('red'))
    else:
        body = '余额 <%g橙 / <%g红' % (rule.get('orange'), rule.get('red'))
    return ('%s：%s' % (prefix, body)) if prefix else ('全部预算：' + body)


def rule_detail(rule):
    """规则管理列表里的两行说明：(范围标题, 监控方式与阈值)。"""
    title = rule_range_label(rule)
    if rule.get('mode') == 'pct':
        detail = ('按消耗占比：≥%g%% 橙色（软件内） / ≥%g%% 红色（全屏）'
                  % (rule.get('orange'), rule.get('red')))
    else:
        detail = ('按剩余预算：< %g 元 橙色（软件内） / < %g 元 红色（全屏）'
                  % (rule.get('orange'), rule.get('red')))
    return title, detail


def build_rule_from_fields(lower_op, lower_val, upper_op, upper_val,
                           mode, orange_str, red_str, rid=''):
    """把编辑窗里的表单字段校验成一条规则，返回 (rule, error)。纯函数，方便测试。"""
    mn = mx = None
    if lower_op == '大于':
        linc = False
    elif lower_op == '大于等于':
        linc = True
    elif lower_op == '不限制':
        linc = False
    else:
        return None, '请选择预算下限的比较方式'
    if lower_op != '不限制':
        s = str(lower_val or '').strip()
        if not s:
            return None, '请填写预算下限金额（或把下限改为「不限制」）'
        try:
            mn = float(s)
        except ValueError:
            return None, '预算下限必须是数字'
        if not math.isfinite(mn) or mn < 0:
            return None, '预算下限不能小于 0'
    if upper_op == '小于':
        uinc = False
    elif upper_op == '小于等于':
        uinc = True
    elif upper_op == '不限制':
        uinc = False
    else:
        return None, '请选择预算上限的比较方式'
    if upper_op != '不限制':
        s = str(upper_val or '').strip()
        if not s:
            return None, '请填写预算上限金额（或把上限改为「不限制」）'
        try:
            mx = float(s)
        except ValueError:
            return None, '预算上限必须是数字'
        if not math.isfinite(mx) or mx < 0:
            return None, '预算上限不能小于 0'
    if mn is not None and mx is not None and mn >= mx:
        return None, '预算下限必须小于上限'
    try:
        o = float(str(orange_str).strip())
        r = float(str(red_str).strip())
    except (TypeError, ValueError):
        return None, '橙色 / 红色阈值必须是数字'
    if not (math.isfinite(o) and math.isfinite(r)):
        return None, '橙色 / 红色阈值必须是数字'
    md = 'remain' if mode == 'remain' else 'pct'
    if md == 'pct':
        if not (0 < o < r <= 100):
            return None, '按占比时需满足：0 < 橙色阈值 < 红色阈值 ≤ 100'
    else:
        if not (0 <= r < o):
            return None, '按剩余预算时需满足：0 ≤ 红色阈值 < 橙色阈值'
    rule = normalize_rule({
        'id': rid or new_rule_id(), 'min': mn, 'min_inc': linc, 'max': mx, 'max_inc': uinc,
        'mode': md, 'orange': o, 'red': r,
    })
    if rule is None:
        return None, '规则参数无效，请检查输入'
    return rule, ''


def rule_payload(orange_pct=None, red_pct=None, rules=None):
    """下发给扩展的规则参数（content.js 的 evalBudget 按同一套规则判断命中任务是否仍为红色）。"""
    rs = store['rules'] if rules is None else rules
    return {
        'items': [dict(r) for r in (rs or [])],
        'base_orange_pct': float(store['warn_orange'] if orange_pct is None else orange_pct),
        'base_red_pct': float(store['warn_red'] if red_pct is None else red_pct),
        # 旧版扩展兼容字段
        'small_lt': TIER_SMALL_BUDGET,
        'small_orange_pct': TIER_SMALL_ORANGE_PCT,
        'small_red_pct': TIER_SMALL_RED_PCT,
        'mid_gt': TIER_MID_BUDGET,
        'mid_orange_left': TIER_MID_ORANGE_LEFT,
        'mid_red_left': TIER_MID_RED_LEFT,
        'high_gt': TIER_HIGH_BUDGET,
        'high_orange_left': TIER_HIGH_ORANGE_LEFT,
        'high_red_left': TIER_HIGH_RED_LEFT,
        # 调控支付ROI 预警规则列表（独立规则；扩展用它在页面圈选时判断是否仍达红线）
        'roi_rules': [dict(r) for r in (store.get('roi_rules') or [])
                      if isinstance(r, dict) and r.get('enabled', True)],
    }


def _disp_width(s):
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def rules_brief(orange_pct=None, red_pct=None, rules=None):
    """规则摘要（主界面 / 全屏提醒脚注用）：只列当前规则（含默认规则），最多两行。
    参数 orange_pct / red_pct 仅为旧调用兼容保留，不再使用。"""
    rs = store['rules'] if rules is None else rules
    parts = [rule_line_short(rl) for rl in (rs or []) if isinstance(rl, dict)]
    if not parts:
        out = ('未配置预警规则：当前不会发送任何预警'
               '（在「⚙ 设置 → 预算预警规则」里点「＋ 新建规则」添加，或恢复默认规则）')
    else:
        max_w, max_lines = 100, 2
        lines, cur = [], ''
        for p in parts:
            sep = '　｜　' if cur else ''
            if cur and _disp_width(cur + sep + p) > max_w:
                lines.append(cur)
                cur = p
            else:
                cur = cur + sep + p
        if cur:
            lines.append(cur)
        if len(lines) > max_lines:
            kept = lines[:max_lines]
            tail = '　…共 %d 条规则' % len(parts)
            while kept[-1] and _disp_width(kept[-1] + tail) > max_w:
                kept[-1] = kept[-1][:-1]
            kept[-1] = kept[-1].rstrip('　｜ ') + tail
            lines = kept
        out = '\n'.join(lines)
    try:
        _rr = [x for x in (store.get('roi_rules') or []) if isinstance(x, dict) and x.get('enabled', True)]
        if _rr:
            out += ('\n调控支付ROI 规则：'
                    + '　｜　'.join(roi_rule_desc(x) for x in _rr[:3])
                    + (' 等 %d 条' % len(_rr) if len(_rr) > 3 else ''))
    except Exception:
        pass
    return out


def ptype_of(row):
    """该行追投计划的类型：控成本（控成本追投）/ 放量（放量追投）；未识别为空。"""
    t = str((row or {}).get('ptype') or '')
    if '控成本' in t:
        return '控成本'
    if '放量' in t:
        return '放量'
    return ''


def ptype_prefix(row):
    p = ptype_of(row)
    return ('【%s】' % p) if p else ''


def hits_rule_brief(hits):
    """命中任务的触发规则摘要（运行日志用），例如「预算<200 占比≥50% / 预算>1000 余额<300」。"""
    tags = []
    for r in hits or []:
        t = str((r or {}).get('rule_tag') or '')
        if t and t not in tags:
            tags.append(t)
    return ' / '.join(tags[:4]) + (' 等' if len(tags) > 4 else '')


def eval_budget(budget, cost, orange_pct, red_pct, rules=None):
    """按规则列表评估一条任务，返回
    (level, tier, kind, orange_line, red_line, pct, balance, rule)。
    level: 'red' / 'orange' / ''；rule 为命中的规则；未命中任何规则（如默认规则已被删除）→
    level='' 且 rule=None（不预警）。orange_pct / red_pct 仅保留参数兼容，不再兜底。"""
    b = float(budget or 0.0)
    c = float(cost or 0.0)
    pct = (c / b * 100.0) if b > 0 else 0.0
    bal = b - c
    if b <= 0:
        return '', '', '', 0.0, 0.0, pct, bal, None
    rule = pick_rule(b, rules)
    if rule is None:
        return '', '', '', 0.0, 0.0, pct, bal, None
    tier = rule.get('id') or 'rule'
    kind = rule.get('mode') or 'pct'
    o_line, r_line = float(rule['orange']), float(rule['red'])
    if kind == 'pct':
        level = 'red' if pct >= r_line else ('orange' if pct >= o_line else '')
    else:
        level = 'red' if bal < r_line else ('orange' if bal < o_line else '')
    return level, tier, kind, o_line, r_line, pct, bal, rule


def _enabled_roi_rules():
    return [x for x in (store.get('roi_rules') or [])
            if isinstance(x, dict) and x.get('enabled', True)]


def eval_roi_rules(r, roi_rules=None):
    """按 ROI 规则列表评估一行，返回 (level, tag)。
    每条规则：min_cost（消耗前提：调控消耗 > min_cost 才判该规则，0 = 不限制）+ kind：
      · 'value'：调控支付ROI ≤ red → 红；≤ orange → 橙
      · 'drop' ：调控支付ROI 比上一轮（r['roi_prev']）下降 ≥ red% → 红；≥ orange% → 橙
    多条规则取更严重的：任一红→红，否则任一橙→橙（tag 收集命中的规则说明）。"""
    rr = _enabled_roi_rules() if roi_rules is None else roi_rules
    if not rr:
        return '', ''
    rv = r.get('roi')
    try:
        rv = float(rv) if rv is not None else None
    except (TypeError, ValueError):
        rv = None
    try:
        cost = float(r.get('cost') or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    has_red = False
    has_orange = False
    tags = []
    for x in rr:
        if not isinstance(x, dict):
            continue
        try:
            mnc = float(x.get('min_cost') or 0.0)
        except (TypeError, ValueError):
            mnc = 0.0
        if mnc > 0 and cost <= mnc:
            continue                      # 消耗前提不满足：这条规则不判
        try:
            o = float(x.get('orange'))
            rd = float(x.get('red'))
        except (TypeError, ValueError):
            continue
        kind = str(x.get('kind') or 'value')
        if kind == 'drop':
            pv = r.get('roi_prev')
            try:
                pv = float(pv) if pv is not None else None
            except (TypeError, ValueError):
                pv = None
            if rv is None or pv is None or pv <= 0:
                continue
            drop = (pv - rv) / pv * 100.0
            if drop >= rd:
                has_red = True
                tags.append('ROI较上轮↓%g%%' % round(drop, 1))
            elif drop >= o:
                has_orange = True
                tags.append('ROI较上轮↓%g%%' % round(drop, 1))
        else:
            if rv is None:
                continue
            if rv <= rd:
                has_red = True
                tags.append('调控支付ROI≤%g' % rd)
            elif rv <= o:
                has_orange = True
                tags.append('调控支付ROI≤%g' % o)
    if has_red:
        return 'red', ' / '.join(dict.fromkeys(tags))
    if has_orange:
        return 'orange', ' / '.join(dict.fromkeys(tags))
    return '', ''


def classify(rows, orange_pct, red_pct, rules=None):
    """按当前规则分级：
    · 预算档位规则：预算命中某条规则→按该规则（占比或剩余预算）判断；未命中任何规则→不预警；
    · 调控支付ROI 规则（独立设置，可多条）：按每条规则的消耗前提 + 条件（ROI≤阈值 / 比上一轮下降≥%）判定；
    两者取更严重的那个：任一红色 → red（全屏）；否则任一橙色 → orange（仅软件内）。"""
    rs = store['rules'] if rules is None else rules
    roi_rules_now = _enabled_roi_rules()
    for r in rows:
        b = r.get('budget')
        c = r.get('cost')
        lvl, tier, kind, o_line, r_line, pct, bal, rule = eval_budget(
            b, c if c is not None else 0.0, orange_pct, red_pct, rs)
        if rule is None:
            tag = ''
            near_tag = ''
        else:
            line = r_line if lvl == 'red' else o_line
            tag = rule_tag_for(rule, line)
            near_tag = rule_tag_for(rule, o_line)
        r['pct'] = round(pct, 2)
        r['balance'] = round(bal, 2)
        r['level'] = lvl
        r['tier'] = tier
        r['rule_id'] = rule.get('id') if rule else ''
        r['rule_kind'] = kind
        r['rule_tag'] = tag
        r['rule_near_tag'] = near_tag
        # —— 调控支付ROI 预警（独立规则，不影响预算档位判定）——
        roi_lvl, roi_tag = eval_roi_rules(r, roi_rules_now)
        r['roi_level'] = roi_lvl
        r['roi_tag'] = roi_tag
        if lvl == 'red' or roi_lvl == 'red':
            r['level'] = 'red'
        elif lvl == 'orange' or roi_lvl == 'orange':
            r['level'] = 'orange'
        else:
            r['level'] = ''
        if r['level']:
            # 命中：触发规则只列真正命中的那部分（预算命中才写预算标签，ROI 命中才写 ROI 标签）
            parts = []
            if lvl:
                parts.append(tag)
            if roi_lvl:
                parts.append(roi_tag)
            r['rule_tag'] = ' ｜ '.join(p for p in parts if p)
        # 未命中（level=''）时 rule_tag 保持上面算好的原值（“接近橙色预警线”提示用）
    red = sorted([r for r in rows if r['level'] == 'red'], key=lambda x: -x['pct'])
    orange = sorted([r for r in rows if r['level'] == 'orange'], key=lambda x: -x['pct'])
    return red, orange


def near_orange(r, orange_pct, red_pct, rules=None):
    """该行是否「接近橙色预警线」：返回 (是否接近, 距离比例 0~1，越小越接近)。"""
    if r.get('level'):
        return False, 9.0
    b = float(r.get('budget') or 0.0)
    if b <= 0:
        return False, 9.0
    pct = float(r.get('pct') or 0.0)
    bal = float(r.get('balance') if r.get('balance') is not None
                else (b - float(r.get('cost') or 0.0)))
    rs = store['rules'] if rules is None else rules
    rule = pick_rule(b, rs)
    if rule is None:
        return False, 9.0
    kind, o_line = (rule.get('mode') or 'pct'), float(rule['orange'])
    if kind == 'pct':
        gap = o_line - pct
        if 0 < gap <= 10.0:
            return True, gap / 10.0
        return False, 9.0
    gap = bal - o_line
    band = max(100.0, o_line * 0.2)
    if 0 <= gap < band:
        return True, gap / band
    return False, 9.0


def process_report(payload):
    now = time.time()
    pages = payload.get('pages') or []
    rows = []
    errors = []
    for p in pages:
        url = p.get('url') or ''
        m = re.search(r'adId=(\d{10,})', url)
        plan_id = m.group(1) if m else ''
        if p.get('error'):
            errors.append('%s: %s' % (p.get('title') or '千川页面', p['error']))
        for r in p.get('rows') or []:
            b, c = num(r.get('budget')), num(r.get('cost'))
            if b is None or c is None:
                continue
            rows.append({
                'id': r.get('id') or '',
                'name': (r.get('name') or '').strip(),
                'budget': b,
                'cost': c,
                'pct': round(c / b * 100.0, 2) if b > 0 else 0.0,
                'balance': round(b - c, 2),
                'level': '',
                # 追投方式：控成本（控成本追投）/ 放量（放量追投）；空 = 非追投计划（不预警）
                'ptype': str(r.get('ptype') or '').strip()[:8],
                'roi': num(r.get('roi')),      # 调控支付ROI（扩展从「调控支付ROI」列读；没读到为 None）
                'plan': plan_id,
                'page': p.get('title') or '',
            })
    uniq = {}
    for r in rows:
        uniq[r['id'] or r['name']] = r
    rows = list(uniq.values())

    with lock:
        orange_pct, red_pct = store['warn_orange'], store['warn_red']
        rules_now = [dict(x) for x in (store.get('rules') or [])]
        paused = store['paused']
        dedup_min = store['dedup_min']

    account = payload.get('account') if isinstance(payload.get('account'), dict) else None
    has_lives_key = 'lives' in payload
    lives = payload.get('lives') if isinstance(payload.get('lives'), list) else []
    bid = str(payload.get('browserId') or '').strip()
    # 同一个 Chrome 个人资料里可以新建多个标签分组 / 登录多个千川账号：扩展按「户ID + 标签分组」上报 acct
    # （a:<户ID>|g:<分组名>、a:<户ID>、g:<分组名>），每个直播间单独成一张监控卡；
    # 不同 Chrome 个人资料各有独立 browserId（键前缀 b:<browserId> 不同）→ 也各自一张卡；旧版扩展不带 acct → 仍按整浏览器一个监控
    try:
        primary_tab_id = int(payload.get('primaryTabId') or 0)
    except (TypeError, ValueError):
        primary_tab_id = 0
    acct = str(payload.get('acct') or '').strip()[:80]
    group_title = str(payload.get('groupTitle') or '').strip()[:24]
    aavid0 = str((account or {}).get('aavid') or '').strip()
    name0 = str((account or {}).get('name') or '').strip()
    if bid:
        key = ('b:' + bid + ':' + acct) if acct else ('b:' + bid)
    elif aavid0:
        key = 'a:' + aavid0
    else:
        key = 'a:' + (name0 or 'default')

    # v1.16.0：先按浏览器标签页匹配已有直播间（移动标签到别的分组 / 账号键变了也不换卡片，识别以标签页为准）
    if bid and primary_tab_id:
        with lock:
            for _k, _m in (store.get('monitors') or {}).items():
                if not isinstance(_m, dict) or str(_m.get('browser_id') or '') != bid:
                    continue
                _ids = set()
                try:
                    if int(_m.get('primary_tab_id') or 0):
                        _ids.add(int(_m.get('primary_tab_id')))
                except (TypeError, ValueError):
                    pass
                for _bt in effective_bound_tabs(_m):
                    try:
                        _ids.add(int(_bt.get('tab_id') or 0))
                    except (TypeError, ValueError):
                        pass
                if primary_tab_id in _ids:
                    key = _k
                    break
    # 「上一轮 ROI」：按任务（id / name）取该直播间上一轮上报的 ROI，供「ROI 比上一轮下降」规则比较
    with lock:
        _mp0 = store['monitors'].get(key) or {}
        _prev_roi = dict(_mp0.get('roi_prev_map') or {})
    for _r in rows:
        _pv = _prev_roi.get(_r.get('id') or _r.get('name'))
        try:
            _r['roi_prev'] = float(_pv) if _pv is not None else None
        except (TypeError, ValueError):
            _r['roi_prev'] = None
    red_hits, orange_hits = classify(rows, orange_pct, red_pct, rules_now)

    acc_clean = None
    if account is not None:
        acc_clean = {
            'aavid': aavid0, 'name': name0, 'balance': num(account.get('balance')),
            'daily': str(account.get('daily') or ''), 'mode': str(account.get('mode') or ''),
        }
    clean_lives = None
    if has_lives_key:
        clean_lives = []
        for lv in lives[:8]:
            if not isinstance(lv, dict):
                continue
            nm = str(lv.get('name') or '').strip()
            if not nm:
                continue
            if nm in ('收起', '展开', '返回', '刷新', '关闭', '确定', '取消', '更多', '切换',
                      '全部', '不限', '直播中', '未开播', '已下播', '直播间'):
                continue   # 页面按钮/筛选文字被误认成直播间名时丢弃，保留原账号标识名
            clean_lives.append({'name': nm[:40], 'status': str(lv.get('status') or '')[:12],
                                'roomId': str(lv.get('roomId') or '')})
        clean_lives = pick_single_live(clean_lives)
    pages_info = [{
        'tab_id': p.get('tabId'),
        'tab_no': (int(p.get('index') or 0) + 1) if isinstance(p.get('index'), (int, float)) else 0,
        'window_id': int(p.get('windowId') or -1) if isinstance(p.get('windowId'), (int, float)) else -1,
        'kind': str(p.get('bindKind') or '') or ('monitor' if p.get('monitor') else ''),
        'bound': bool(p.get('bound')),
        'bind_mon': str(p.get('bindMon') or '')[:80],
        'title': str(p.get('title') or '')[:40],
        'url': str(p.get('url') or '')[:400],
        'monitor': bool(p.get('monitor')),
        'cand': bool(p.get('cand', p.get('monitor'))),
        'detail': bool(p.get('detail')),
        'has_table': bool(p.get('hasTable')),
        'has_name': bool(p.get('hasName')),
        'has_status': bool(p.get('hasStatus')),
        'tk_active': bool(p.get('tkActive')),
        'date_end': str(p.get('dateEnd') or '')[:10],
        'status_filter': str(p.get('statusFilter') or '')[:16],
        'plan_id': str(((p.get('planInfo') or {}).get('planId')) or '')[:24],
        'plan_mode': str(((p.get('planInfo') or {}).get('mode')) or '')[:8],
        'plan_types': p.get('planTypes') if isinstance(p.get('planTypes'), dict) else None,
        'tou_filter': str(p.get('touFilter') or '')[:16],
        'rows': len(p.get('rows') or []),
        'error': str(p.get('error') or '')[:80],
    } for p in pages[:30]]
    plans = payload.get('plans') or []
    auto_note = ''
    for p in pages:
        a = p.get('auto')
        if isinstance(a, dict):
            if 'dateChanged' not in a and 'filterChanged' not in a:
                # 旧版扩展（只会把日期切今天）
                auto_note = ('日期已切到今天' if a.get('changed') else
                             ('日期已是今天' if a.get('today') else '日期切换未确认'))
                auto_note += ' · 已点刷新' if a.get('refreshed') else ' · 未找到刷新按钮'
            else:
                bits = []
                if a.get('dateChanged'):
                    bits.append('日期已切到今天' if a.get('dateOk', a.get('today')) else '日期切换未确认')
                elif a.get('today'):
                    bits.append('日期已是今天')
                else:
                    bits.append('未找到日期控件')
                if a.get('filterChanged'):
                    bits.append('投放状态已切到调控中' if a.get('filterOk') else '投放状态切换未确认')
                elif a.get('filterOk') or a.get('filter') == '调控中':
                    bits.append('投放状态已是调控中')
                elif a.get('filter'):
                    bits.append('投放状态为%s' % a.get('filter'))
                else:
                    bits.append('未找到投放状态筛选')
                if a.get('touChanged'):
                    bits.append('追投方式筛选已清空（同时查看控成本/放量）' if a.get('touOk') else '追投方式筛选清空未确认')
                elif a.get('touFilter'):
                    bits.append('追投方式筛选为%s' % a.get('touFilter'))
                if a.get('refreshed'):
                    bits.append('已点刷新')
                auto_note = ' · '.join(bits)
            break

    trigger_red = False
    focus_red = False        # True=需要自动切浏览器/全屏/圈选；False=仅软件内重复提醒
    sync_hits = None         # 红色名单减少时，用于原地刷新提醒窗的聚合命中
    page_action = ''         # '' / 'clear' / 'sync' / 'focus'
    alert_hits = []
    close_alert = False
    orange_log = ''
    account_log = ''
    empty_log = ''
    auto_log = ''
    ext_log = ''
    with lock:
        mons = store['monitors']
        stale_pruned = prune_stale_runtime(now)
        # 已被用户删除的账号：忽略其后续上报（浏览器还开着也不会自动冒出来），直到在「添加账号」里恢复
        if _is_deleted_account(bid, aavid0, acct):
            if stale_pruned:
                rebuild_aggregates()
            return
        # 旧版扩展按户ID上报的旧条目：升级到带 browserId 后自动并入，避免留下离线重复卡片
        if bid and aavid0:
            old = mons.get('a:' + aavid0)
            if old is not None and not old.get('browser_id'):
                mons.pop('a:' + aavid0, None)
        # 旧版「一个浏览器一个监控」的条目（b:<浏览器ID>）：新版按账号分组上报后，由第一个账号把它接管改名，
        # 保留已保存的户名/直播间标识/暂停状态/个人资料等，不留下重复卡片
        if bid and acct:
            legacy = mons.get('b:' + bid)
            if legacy is not None and not legacy.get('acct'):
                mons.pop('b:' + bid, None)
                legacy['key'] = key
                legacy['acct'] = acct
                mons[key] = legacy
        # 扩展 1.10.2 起：同一个 Chrome 个人资料内按「标签分组」区分直播间（命名分组 → acct=g:<分组名>）。
        # 同一浏览器里旧的按户ID 卡片迁移到新键（避免同一个直播间出现两张卡片）；分组改名后旧键已离线时也迁移。
        if bid and acct and key not in mons:
            _mig = None
            for _k in list(mons.keys()):
                _m = mons.get(_k)
                if not _m or _k == key:
                    continue
                if str(_m.get('browser_id') or '') != bid:
                    continue
                _a = str(_m.get('acct') or '')
                _ma = str(_m.get('aavid') or '')
                if aavid0 and (_a == 'a:' + aavid0 or _a == ('a:' + aavid0 + '|g:' + group_title)):
                    _mig = (_k, _m)
                    break
                if group_title and str(_m.get('group_title') or '') == group_title and _a.startswith('a:'):
                    _mig = (_k, _m)
                    break
                if aavid0 and _ma == aavid0 and not mon_is_online(_m, now):
                    _mig = (_k, _m)
                    break
            if _mig:
                _k, _m = _mig
                mons.pop(_k, None)
                _m['key'] = key
                _m['acct'] = acct
                mons[key] = _m
        # 旧版整浏览器条目（没有 acct 的旧记录）记在别的浏览器下：把它的卡片迁过来沿用，避免重复卡片。
        # 注意：已有 acct 的条目属于另一个 Chrome 个人资料 / 标签分组 = 另一个直播间，不跨个人资料合并。
        if bid and acct and aavid0 and key not in mons:
            donor_k = None
            for _k, _m in mons.items():
                if _k == key or str(_m.get('aavid') or '') != aavid0:
                    continue
                if str(_m.get('browser_id') or '') == bid:
                    continue
                if not _m.get('acct'):
                    donor_k = _k
                    break
            if donor_k is not None:
                donor = mons.pop(donor_k)
                donor['key'] = key
                donor['acct'] = acct
                donor['browser_id'] = bid
                donor['profile_dir'] = ''      # 换到新浏览器了：个人资料按新浏览器重新识别
                donor['profile_name'] = ''
                donor['ext_ver'] = ''
                mons[key] = donor
        mon = mons.get(key)
        mon_new = mon is None
        if mon is None:
            mon = new_monitor(key, now)
            mon['added_ts'] = now
            mons[key] = mon
        need_save = mon_new
        if not mon.get('added_ts'):
            mon['added_ts'] = now
            need_save = True
        mon['browser_id'] = bid
        if acct and mon.get('acct') != acct:
            mon['acct'] = acct
            need_save = True
        if group_title and mon.get('group_title') != group_title:
            mon['group_title'] = group_title
            need_save = True
        # 每次上报都代表「本轮最新检测结果」：没检测到的字段立即清空，不沿用上一轮的旧值
        if acc_clean is not None:
            for f in ('aavid', 'name'):
                if acc_clean.get(f):
                    mon[f] = acc_clean[f]
            mon['daily'] = acc_clean.get('daily') or ''
            mon['mode'] = acc_clean.get('mode') or ''
            mon['balance'] = acc_clean.get('balance')
        else:
            # 本轮浏览器里没有千川页面：余额/日预算/投放模式未检测到 → 清空（保留户名/户ID作账号标识）
            mon['balance'] = None
            mon['daily'] = ''
            mon['mode'] = ''
        if clean_lives is not None:
            mon['lives'] = clean_lives
            if clean_lives:
                mon['ident_name'] = clean_lives[0].get('name') or mon.get('ident_name') or ''
        # 对比上一次上报：命中任务（原红 / 现红）的预算或占比是否变化（用户刚加了预算）
        prev_rows = {}
        for _pr in (mon.get('rows') or []):
            prev_rows[_pr.get('id') or _pr.get('name')] = _pr
        tracked = set((h.get('id') or h.get('name')) for h in (mon.get('hits') or []))
        tracked |= set((r.get('id') or r.get('name')) for r in red_hits)
        vals_changed = []
        for _r in rows:
            _k = _r.get('id') or _r.get('name')
            if _k not in tracked:
                continue
            _pr = prev_rows.get(_k)
            if not _pr:
                continue
            if (abs((_pr.get('budget') or 0.0) - _r['budget']) > 0.005 or
                    abs((_pr.get('pct') or 0.0) - _r['pct']) > 0.05):
                vals_changed.append({'name': _r.get('name') or _k, 'old': _pr, 'new': _r})
        # 流速监测（多规则 + 当天全天数据）：本轮（时间, 消耗）记入当天样本 → 按规则评测每条任务 → 命中则推荐重建
        try:
            _fday = flow_day_roll(mon.get('flow_day'), now)
            _fsamp = flow_samples_add(_fday.get('samples') or {}, rows, now)
            mon['flow_day'] = {'date': _fday.get('date') or '', 'samples': _fsamp}
            _frules = [dict(x) for x in (store.get('flow_rules') or [])]
            for _r in rows:
                _fk = str(_r.get('id') or _r.get('name') or '')
                eval_flow_row(_r, _fsamp.get(_fk) or [], now, _frules)
            _frebuilt = [r for r in rows if r.get('rebuild')]
        except Exception:
            _frebuilt = []
            write_crash_log('flow eval:\n' + traceback.format_exc())
        need_save = True
        flow_log = ''
        if _frebuilt:
            _fkey = '|'.join(sorted((r.get('id') or r.get('name') or '') for r in _frebuilt))
            if _fkey != (mon.get('last_flow_key') or ''):
                mon['last_flow_key'] = _fkey
                flow_log = ('[%s] 流速异常 · 推荐重建 %d 条计划：%s'
                            % (mon_display(mon) or key, len(_frebuilt),
                               '；'.join('%s %s（本轮 %.2f 元/分）'
                                        % (str(r.get('name') or r.get('id'))[:18],
                                           '/'.join(r.get('flow_hits') or []) or '流速异常',
                                           float(r.get('flow') or 0.0))
                                        for r in _frebuilt[:3])))
        elif mon.get('last_flow_key'):
            mon['last_flow_key'] = ''
        mon['rows'] = rows
        # 本轮各任务的 ROI 留作下一轮的「上一轮数据」（ROI 比上一轮下降 规则用）
        mon['roi_prev_map'] = {(_r.get('id') or _r.get('name')): _r.get('roi')
                               for _r in rows if _r.get('roi') is not None}
        mon['hits'] = red_hits
        mon['orange'] = orange_hits
        mon['plans'] = plans
        mon['tab_count'] = payload.get('tabCount') or len(pages)
        mon['page_errors'] = errors
        mon['pages'] = pages_info
        # v1.16.0：标签页编号 / 主标签 / 绑定迁移
        _idx_map = {}
        for _pg in pages:
            try:
                if _pg.get('tabId') is not None:
                    _idx_map[int(_pg.get('tabId'))] = int(_pg.get('index') or 0)
            except (TypeError, ValueError):
                pass
        if primary_tab_id:
            mon['primary_tab_id'] = primary_tab_id
        if _idx_map:
            _anchor = int(mon.get('primary_tab_id') or 0)
            if _anchor and _anchor in _idx_map:
                mon['tab_no'] = _idx_map[_anchor] + 1
            else:
                for _bt in effective_bound_tabs(mon):
                    if _bt['kind'] == 'monitor' and int(_bt['tab_id']) in _idx_map:
                        mon['primary_tab_id'] = int(_bt['tab_id'])
                        mon['tab_no'] = _idx_map[int(_bt['tab_id'])] + 1
                        break
            for _pg in pages:
                try:
                    if int(_pg.get('tabId') or 0) == int(mon.get('primary_tab_id') or 0):
                        mon['tab_win'] = int(_pg.get('windowId') or -1)
                        break
                except (TypeError, ValueError):
                    pass
        if mon.get('bind_tabs') is None:
            _bt_new = []
            for _pi in pages_info:
                if _pi.get('monitor') and _pi.get('tab_id') is not None:
                    try:
                        _bt_new.append({'tab_id': int(_pi['tab_id']), 'url': _pi.get('url') or '',
                                        'title': _pi.get('title') or '', 'kind': 'monitor'})
                    except (TypeError, ValueError):
                        pass
            if _bt_new:
                mon['bind_tabs'] = _bt_new
        # 每个账号单独统计：控成本计划 X 条 · 放量计划 Y 条（只数追投计划，按「追投方式」列分类；旧版扩展没有该列时为 None）
        has_pt = any(isinstance(p.get('plan_types'), dict) for p in pages_info)
        mon['plan_types'] = _plan_type_counts(pages_info, rows) if has_pt else None
        # 扩展版本号（扩展 1.9.8+ 在每次上报里带 extVer；旧版扩展不带，保持为空以便识别为旧版）
        _ev = str(payload.get('extVer') or '').strip()[:20]
        if _ev:
            if _ev != (mon.get('ext_ver') or ''):
                mon['ext_ver'] = _ev
                mon['ext_ver_ts'] = now
                _exp = ext_expected_version()
                ext_log = '%s|扩展版本：%s%s' % (
                    mon_display(mon) or mon.get('name') or key, _ev,
                    '' if _ev == _exp else ('（最新版为 %s，可点顶部「⟳ 自动更新扩展」）' % _exp))
                need_save = True
            else:
                mon['ext_ver_ts'] = now
        mon['last_ts'] = now
        # 记住这次监控页地址（供「开始监控」自动打开）；优先有任务行的非详情页
        _mp = [p for p in pages_info if p.get('monitor') and p.get('url')]
        if _mp:
            _mp.sort(key=lambda p: ((p.get('rows') or 0) > 0, 0 if not p.get('detail') else 1),
                     reverse=True)
            _u, _t = _mp[0].get('url') or '', _mp[0].get('title') or ''
            if _u and (mon.get('monitor_url') != _u or mon.get('monitor_title') != _t):
                mon['monitor_url'] = _u
                mon['monitor_title'] = _t
                need_save = True
            if mon.get('open_ts'):
                mon['open_ts'] = 0
        _ua = str(payload.get('ua') or '').strip()[:300]
        if _ua and mon.get('ua') != _ua:
            mon['ua'] = _ua
            need_save = True
        rebuild_aggregates()
        if stale_pruned and not store['hits']:
            close_alert = True
        label = mon_display(mon)

        if ext_log:
            _lb, _, _msg = ext_log.partition('|')
            ext_log = '[%s] %s' % (label, _msg)

        if acc_clean is not None:
            bit = mon.get('balance')
            note = '%s · 可用余额 %s 元 · 日预算 %s · %s' % (
                mon.get('name') or '—', ('%.2f' % bit) if bit is not None else '—',
                mon.get('daily') or '—', mon.get('mode') or '—')
            if note != mon.get('last_account_note'):
                mon['last_account_note'] = note
                account_log = '[%s] 户信息：%s' % (label, note)
        if not rows:
            note = describe_pages(pages_info)
            if note != mon.get('last_empty_note'):
                mon['last_empty_note'] = note
                empty_log = '[%s] 未追踪到计划：%s' % (label, note)
        elif mon.get('last_empty_note'):
            mon['last_empty_note'] = ''
        if auto_note and auto_note != mon.get('last_auto_note'):
            mon['last_auto_note'] = auto_note
            auto_log = '[%s] 监控页自动处理：%s' % (label, auto_note)

        n_plans = len(plans)
        n_pages = len(pages)
        agg_red = len(store['hits'])
        red_key = '|'.join(sorted(r['id'] or r['name'] for r in red_hits)) if red_hits else ''
        muted = bool(paused or mon.get('alert_paused') or mon.get('mon_paused'))
        if not muted:
            orange_key = '|'.join(sorted(r['id'] or r['name'] for r in orange_hits))
            if orange_key != mon.get('last_orange_key'):
                mon['last_orange_key'] = orange_key
                if orange_hits:
                    orange_log = ('[%s] 橙色预警 · %d 条任务达到橙色预警线（%s）（仅软件内提示）'
                                  % (label, len(orange_hits), hits_rule_brief(orange_hits)))
            if red_hits:
                last_key = mon.get('last_alert_key') or ''
                last_parts = set(last_key.split('|')) if last_key else set()
                cur_parts = set(red_key.split('|'))
                added = cur_parts - last_parts
                removed = last_parts - cur_parts
                due = (not last_key) or (now - (mon.get('last_alert_at') or 0) > dedup_min * 60)
                if (not last_key) or added:
                    # 首次变红 / 新任务变红：全屏提醒 + 自动调动所在浏览器
                    mon['last_alert_at'] = now
                    mon['last_alert_key'] = red_key
                    trigger_red = True
                    focus_red = True
                    alert_hits = list(store['hits'])
                elif due:
                    # 还是那几条任务、到了重复间隔：只重新弹软件内提醒窗，不再抢浏览器窗口/全屏
                    mon['last_alert_at'] = now
                    mon['last_alert_key'] = red_key
                    trigger_red = True
                    focus_red = False
                    alert_hits = list(store['hits'])
                elif removed:
                    # 只有减少（有人加了预算）：不重新报警，只更新提醒窗与页面横幅
                    mon['last_alert_key'] = red_key
                    sync_hits = list(store['hits'])
                elif vals_changed:
                    # 还是那几条红任务，但预算/占比刚变了（加了一部分预算）：立刻同步提醒窗与页面
                    mon['last_alert_key'] = red_key
                    sync_hits = list(store['hits'])
            else:
                if mon.get('last_alert_key'):
                    mon['last_alert_key'] = ''
                    mon['last_alert_at'] = 0
                close_alert = (agg_red == 0)
        else:
            orange_log = ''
            close_alert = (agg_red == 0)   # 暂停期间红色也清空了：同样收起旧的提醒窗

        # 页面圈选 / 顶部横幅与最新名单对齐：红色解除→清除高亮；名单变化→同步；新触发的 focus 后面单独发
        prev_hl = mon.get('hl_key') or ''
        if red_key == '':
            if prev_hl:
                page_action = 'clear'
            mon['hl_key'] = ''
        elif not paused and (focus_red or red_key != prev_hl or vals_changed):
            page_action = 'focus' if focus_red else 'sync'
            mon['hl_key'] = red_key
    alert_hits = list(alert_hits)

    if need_save or acc_clean is not None or clean_lives is not None:
        save_snapshot()

    if account_log:
        log(account_log)
    if ext_log:
        log(ext_log)
    ui_queue.put(('update', None))
    log('[%s] 上报 · %d 标签 / %d 任务 / %d 计划 / 橙 %d · 红 %d'
        % (label, n_pages, len(rows), n_plans, len(orange_hits), len(red_hits)))
    if empty_log:
        log(empty_log)
    if auto_log:
        log(auto_log)
    if flow_log:
        log(flow_log)
    opened = payload.get('opened') or []
    if opened:
        log('[%s] 自动补开后台标签：%s' % (label, ', '.join(opened)))
    for e in errors[:3]:
        log('[%s] 页面读取异常：%s' % (label, e))
    if pages and not rows and not errors:
        log('[%s] 提示：未读到调控表格，请确认至少一个千川标签停在「调控」页' % label)

    if vals_changed:
        for _ch in vals_changed[:3]:
            try:
                _o, _n = _ch['old'], _ch['new']
                log('[%s] 检测到预算变化：%s 占比 %.2f%% → %.2f%% · 余额 %.2f 元'
                    % (label, str(_ch['name'])[:20], _o.get('pct') or 0.0, _n.get('pct') or 0.0,
                       _n.get('balance') or 0.0))
            except Exception:
                pass
    if close_alert:
        ui_queue.put(('close_alert', None))
    if sync_hits is not None:
        ui_queue.put(('sync_alert', sync_hits))
    # 红色名单减少 / 解除：通知该浏览器清高亮或同步横幅（不抢窗口；红色解除时即使暂停预警也清掉旧标记）
    if page_action == 'clear':
        try:
            c2 = enqueue_clear(mon.get('browser_id') or '', key)
            log('[%s] 红色预警已解除：已清除页面高亮标记 · 指令 #%d' % (label, c2['seq']))
        except Exception as e:
            log('清除页面高亮失败：%s' % e)
    elif page_action == 'sync':
        try:
            mon_hits = [r for r in store['hits'] if r.get('monitor') == key]
            c2 = enqueue_sync(mon.get('browser_id') or '', key, hits=mon_hits,
                              red_pct=red_pct, orange_pct=orange_pct)
            log('[%s] 已同步页面高亮与提醒窗（%d 条红任务）· 指令 #%d'
                % (label, len(red_hits), c2['seq']))
        except Exception as e:
            log('同步页面高亮失败：%s' % e)

    # v1.16.0：监控页刷新并上报后 → 自动进行计划扫描（剔除已消失计划）
    try:
        assistant_app.on_monitor_report(sys.modules[__name__], key)
    except Exception:
        write_crash_log('on_monitor_report:\n' + traceback.format_exc())
    if paused:
        return
    if orange_log:
        log(orange_log)
    if not trigger_red:
        return
    ui_queue.put(('alert', alert_hits))
    log('[%s] 触发全屏红色预警 · %d 条任务达到红色预警线（%s）%s'
        % (label, len(red_hits), hits_rule_brief(red_hits),
           '' if focus_red else '（重复提醒：不再切浏览器）'))
    if not focus_red:
        return
    if not alert_fx_now().get('red_focus', True):
        log('[%s] 预警效果设置：已关闭「自动切到命中任务的浏览器」，本次不自动切换' % label)
        return
    # 预警触发即自动调动命中任务所在的浏览器：窗口置前 → 切到专门看调控的页面 → 保持最大化 → 圈选命中任务
    try:
        row0 = red_hits[0]
        label2 = row0.get('name') or row0.get('id') or '命中任务'
        cmd = enqueue_command(row0, action='focus', maximized=True)
        log('[%s] 自动调动浏览器：切到调控页面并保持最大化 · 指令 #%d（%s）' % (label, cmd['seq'], label2))
        threading.Thread(target=_auto_focus_browser, args=(cmd['seq'], label2), daemon=True).start()
    except Exception as e:
        log('自动调动浏览器失败：%s' % e)



def process_hello(payload):
    """扩展启动 / 重载 / 手动刷新后先报一次版本号（轻量，不触发采集），软件立刻知道该浏览器扩展的版本。
    同一个浏览器可能有多个账号卡片：该浏览器下所有账号的版本号一起更新。"""
    bid = str(payload.get('browserId') or '').strip()
    ev = str(payload.get('extVer') or '').strip()[:20]
    if not bid or not ev:
        return
    now = time.time()
    changed = []
    with lock:
        for m in store['monitors'].values():
            if str(m.get('browser_id') or '') != bid:
                continue
            old = str(m.get('ext_ver') or '')
            m['ext_ver'] = ev
            m['ext_ver_ts'] = now
            if old != ev:
                changed.append(mon_display(m) or m.get('name') or bid)
        exp = ext_expected_version()
    if not changed:
        return
    log('[%s] 扩展版本：%s%s' % ('、'.join(changed), ev,
                                '' if ev == exp else '（最新版为 %s，可点顶部「⟳ 自动更新扩展」）' % exp))
    try:
        ui_queue.put(('update', None))
    except Exception:
        pass


# ── 旧版扩展引导：为对应浏览器打开 chrome://extensions ──────────────────────
# Chrome 命令行不能直接传 chrome:// 地址（会变成空白新标签页），所以先用本地 http 页把
# 该账号对应个人资料的浏览器窗口调到前台，再模拟 Ctrl+L 输入 chrome://extensions/ 回车。

class _KBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wt.WORD), ('wScan', wt.WORD), ('dwFlags', wt.DWORD),
                ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wt.LONG), ('dy', wt.LONG), ('mouseData', wt.DWORD),
                ('dwFlags', wt.DWORD), ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class _HARDINPUT(ctypes.Structure):
    _fields_ = [('uMsg', wt.DWORD), ('wParamL', wt.WORD), ('wParamH', wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('ki', _KBDINPUT), ('mi', _MOUSEINPUT), ('hi', _HARDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [('type', wt.DWORD), ('u', _INPUTUNION)]


def _send_key_inputs(items):
    try:
        n = len(items)
        arr = (_INPUT * n)(*items)
        ctypes.windll.user32.SendInput(n, ctypes.byref(arr), ctypes.sizeof(_INPUT))
    except Exception:
        pass


def _kbd_vk(vk, up=False):
    x = _INPUT()
    x.type = 1
    x.u.ki = _KBDINPUT(wVk=vk, wScan=0, dwFlags=0x0002 if up else 0, time=0, dwExtraInfo=0)
    return x


def _kbd_uni(ch, up=False):
    x = _INPUT()
    x.type = 1
    x.u.ki = _KBDINPUT(wVk=0, wScan=ord(ch), dwFlags=0x0004 | (0x0002 if up else 0), time=0, dwExtraInfo=0)
    return x


def _fg_is_browser():
    """当前前台窗口是不是浏览器（Chrome / Edge / Brave）。"""
    if os.name != 'nt':
        return False
    try:
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, cls, 64)
        if 'Chrome_WidgetWin' not in cls.value:
            return False
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        k = ctypes.windll.kernel32
        hp = k.OpenProcess(0x1000, False, pid.value)
        if not hp:
            return True
        buf = ctypes.create_unicode_buffer(1024)
        sz = wt.DWORD(1024)
        ok = k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(sz))
        k.CloseHandle(hp)
        if not ok:
            return True
        nm = os.path.basename(buf.value).lower()
        return ('chrome' in nm) or ('msedge' in nm) or ('brave' in nm)
    except Exception:
        return False


def _nav_fg_to_extensions():
    """给当前前台浏览器标签输入 chrome://extensions/ 并回车。"""
    _send_key_inputs([_kbd_vk(0x11), _kbd_vk(0x4C), _kbd_vk(0x4C, True), _kbd_vk(0x11, True)])
    time.sleep(0.35)
    for ch in 'chrome://extensions/':
        _send_key_inputs([_kbd_uni(ch), _kbd_uni(ch, True)])
        time.sleep(0.012)
    time.sleep(0.4)
    _send_key_inputs([_kbd_vk(0x0D), _kbd_vk(0x0D, True)])


def _ext_page_worker(items):
    """逐个旧版浏览器：打开本地 health 页（把对应个人资料窗口调到前台）→ 地址栏输入
    chrome://extensions/ 回车，用户只需点一下本扩展卡片上的刷新图标（↻）。"""
    for it in items:
        nm = it.get('label') or ''
        try:
            ok, info = open_url_in_browser('http://127.0.0.1:%d/health' % PORT,
                                           it.get('ua') or '', it.get('bid') or '')
        except Exception as e:
            ok, info = False, str(e)
        if not ok:
            log('  → 请到「%s」对应浏览器打开 chrome://extensions，点本扩展卡片上的刷新图标（↻）' % nm)
            continue
        time.sleep(2.0)
        if not _fg_is_browser():
            log('  → 已为「%s」调出浏览器窗口，但没抢到前台；请手动在该浏览器打开 chrome://extensions 点本扩展的刷新图标（↻）' % nm)
            continue
        try:
            _nav_fg_to_extensions()
            log('  → 已为「%s」打开扩展管理页（%s）：请点「千川调控预算监控」卡片上的刷新图标（↻）一次即可' % (nm, info))
        except Exception as e:
            log('  → 请到「%s」对应浏览器打开 chrome://extensions 点刷新图标（↻）（%s）' % (nm, e))
        time.sleep(1.4)


class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'POST, GET, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path == '/health':
            body = json.dumps({'ok': True, 'last_ts': store['last_ts']}).encode()
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif urlparse(self.path).path == '/state':
            _ust, _umsg = update_state()
            with lock:
                data = {
                    'rows': list(store['rows']),
                    'hits': list(store['hits']),
                    'orange': list(store['orange']),
                    'plans': list(store['plans']),
                    'pages': [p for m in store['monitors'].values() for p in (m.get('pages') or [])],
                    'monitors': [{
                        'key': k,
                        'browser_id': m.get('browser_id') or '',
                        'acct': m.get('acct') or '',
                        'group_title': m.get('group_title') or '',
                        'live': live_label(m),
                        'name': m.get('name') or '',
                        'aavid': m.get('aavid') or '',
                        'balance': m.get('balance'),
                        'daily': m.get('daily') or '',
                        'mode': m.get('mode') or '',
                        'lives': list(m.get('lives') or []),
                        'rows': len(m.get('rows') or []),
                        'orange': len(m.get('orange') or []),
                        'red': len(m.get('hits') or []),
                        'plans': len(m.get('plans') or []),
                        'plan_types': (dict(m.get('plan_types')) if isinstance(m.get('plan_types'), dict) else None),
                        'tabs': m.get('tab_count') or 0,
                        'last_ts': m.get('last_ts') or 0,
                        'hl_key': m.get('hl_key') or '',
                        'alert_key': m.get('last_alert_key') or '',
                        'monitor_url': m.get('monitor_url') or '',
                        'online': mon_is_online(m),
                        'has_monitor_page': mon_has_monitor_page(m),
                        'opening': bool(m.get('open_ts') and time.time() - float(m.get('open_ts') or 0) < 30),
                        'ext_ver': m.get('ext_ver') or '',
                        'ext_ver_ts': m.get('ext_ver_ts') or 0,
                        'alias': m.get('alias') or '',
                        'bind_tabs': (list(m.get('bind_tabs')) if isinstance(m.get('bind_tabs'), list) else None),
                        'primary_tab_id': int(m.get('primary_tab_id') or 0),
                        'tab_no': int(m.get('tab_no') or 0),
                        'bind_url': m.get('bind_url') or '',
                        'mon_urls': list(m.get('mon_urls') or []),
                        'saved': True,
                    } for k, m in store['monitors'].items()],
                    'deleted': [{'id': d.get('id') or '', 'name': d.get('name') or '',
                                 'aavid': d.get('aavid') or '',
                                 'acct': d.get('acct') or '',
                                 'browser_id': d.get('browser_id') or '',
                                 'monitor_key': d.get('monitor_key') or '',
                                 'monitor_url': d.get('monitor_url') or '',
                                 'ts': d.get('ts') or 0}
                                for d in (store.get('deleted') or [])],
                    'tab_count': store['tab_count'],
                    'last_ts': store['last_ts'],
                    'app_version': APP_VERSION,
                    'update_state': _ust,
                    'update_msg': _umsg,
                    'flow_rules': sanitize_flow_rules(store.get('flow_rules')),
                    'sound_cfg': sanitize_sound_cfg(store.get('sound_cfg')),
                    'alert_fx': sanitize_alert_fx(store.get('alert_fx')),
                    'rebuilds': [{'monitor': r.get('monitor') or '', 'id': r.get('id') or '',
                                  'name': r.get('name') or '', 'live': r.get('live') or '',
                                  'flow': r.get('flow'), 'flow_hits': list(r.get('flow_hits') or []),
                                  'flow_drop': r.get('flow_drop'), 'balance': r.get('balance')}
                                 for r in (store.get('rebuilds') or [])],
                    'warn_orange': store['warn_orange'],
                    'warn_red': store['warn_red'],
                    'rules': rule_payload(),
                    'rules_brief': rules_brief(),
                    'dedup_min': store['dedup_min'],
                    'paused': store['paused'],
                    'empty_note': '; '.join(
                        '%s：%s' % (mon_display(m), m.get('last_empty_note'))
                        for m in store['monitors'].values() if m.get('last_empty_note')),
                }
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif urlparse(self.path).path == '/cycle':
            # 扩展 5 分钟闹钟先问软件：软件在线时由软件接管周期（先计划监控采样，采样完成后再下发 report?refresh=1 刷新调控页）
            _body = json.dumps({'ok': True, 'managed': True}).encode('utf-8')
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
        elif urlparse(self.path).path == '/moncfg':
            # 扩展每轮采集前读取：各账号「直播间设置」里勾选的监控网页（URL 键列表）；没勾选/空 = 不限制（刷新全部监控页）
            qs = parse_qs(urlparse(self.path).query or '')
            _bid = str((qs.get('bid') or [''])[0]).strip()
            _accts = {}
            with lock:
                for _m in store['monitors'].values():
                    if _bid and str(_m.get('browser_id') or '') != _bid:
                        continue
                    _a = str(_m.get('acct') or '')
                    _mu = [str(x) for x in (_m.get('mon_urls') or []) if x]
                    if _a and _mu:
                        _accts[_a] = _mu
            _body = json.dumps({'ok': True, 'accts': _accts}, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
        elif urlparse(self.path).path == '/tabcfg':
            # v1.16.0：扩展每轮采集 / 助手执行前读取：该浏览器各标签页绑定到哪个直播间、类型（monitor=调控页 / material=素材页）
            qs = parse_qs(urlparse(self.path).query or '')
            _bid = str((qs.get('bid') or [''])[0]).strip()
            _tabs = {}
            with lock:
                for _k, _m in (store.get('monitors') or {}).items():
                    if not isinstance(_m, dict):
                        continue
                    if _bid and str(_m.get('browser_id') or '') != _bid:
                        continue
                    for _bt in effective_bound_tabs(_m):
                        _tid = str(_bt.get('tab_id'))
                        _tabs[_tid] = {'mon': _k, 'kind': _bt.get('kind') or 'monitor',
                                       'url': _bt.get('url') or '', 'title': _bt.get('title') or ''}
            _body = json.dumps({'ok': True, 'tabs': _tabs}, ensure_ascii=False).encode('utf-8')
            self.send_response(200); self._cors()
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
        elif self.path == '/demo':
            ui_queue.put(('demo', None))
            self.send_response(200)
            self._cors()
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        elif self.path == '/update_ext':
            # 本机调试/自检入口：等同点击顶部「⟳ 自动更新扩展」按钮
            ui_queue.put(('auto_update_ext', None))
            self.send_response(200)
            self._cors()
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        elif urlparse(self.path).path == '/command':
            q = parse_qs(urlparse(self.path).query)
            try:
                since = int(q.get('since', ['0'])[0])
            except ValueError:
                since = 0
            with lock:
                cmds = [c for c in store['commands'] if c['seq'] > since]
                seq = store['cmd_seq']
            body = json.dumps({'ok': True, 'seq': seq, 'commands': cmds}).encode('utf-8')
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif urlparse(self.path).path == '/focus':
            # 外部/测试触发入口：/focus?name=xxx&id=xxx&plan=xxx
            q = parse_qs(urlparse(self.path).query)
            with lock:
                hits = list(store['hits'])
                rows = list(store['rows'])
            row = None
            rid = (q.get('id') or [''])[0]
            name = (q.get('name') or [''])[0]
            if rid or name:
                row = next((r for r in hits + rows
                            if (rid and r['id'] == rid) or (name and r['name'] == name)), None)
            if row is None:
                row = hits[0] if hits else (rows[0] if rows else {
                    'id': rid, 'name': name, 'plan': (q.get('plan') or [''])[0],
                    'budget': 0, 'cost': 0, 'balance': 0})
            cmd = enqueue_command(row)
            focus_chrome()
            body = json.dumps({'ok': True, 'command': cmd}).encode('utf-8')
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        if self.path == '/round':
            # 扩展每轮开始（先 F5 刷新再采集）时发来的轻量心跳
            try:
                n = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
            except Exception:
                payload = {}
            try:
                process_round(payload)
            except Exception:
                pass
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path == '/hello':
            # 扩展启动/重载/手动刷新后上报版本号（轻量，不采集页面）
            try:
                n = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
            except Exception:
                payload = {}
            try:
                process_hello(payload)
            except Exception:
                pass
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path == '/asst':
            # 追投助手页面桥的执行结果回传（扩展后台 POST）：{reqId, ok, result|error, ...}
            try:
                n = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
            except Exception:
                payload = {}
            try:
                rid = str(payload.get('reqId') or '')
                with lock:
                    inbox = store.setdefault('asst_inbox', {})
                    inbox[rid] = {'ts': time.time(), 'ok': bool(payload.get('ok'))}
                    if len(inbox) > 60:
                        for k in list(inbox.keys())[:-60]:
                            inbox.pop(k, None)
                ui_queue.put(('asst_result', payload))
            except Exception:
                pass
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path == '/ack':
            # 扩展回报：已切到千川所在窗口/标签，并完成（或未能完成）任务行圈选
            try:
                n = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
            except Exception:
                payload = {}
            seq = payload.get('seq')
            with lock:
                if seq is not None:
                    store['acks'][str(seq)] = payload
                    store['acks'] = {k: v for k, v in store['acks'].items()
                                     if time.time() - (v.get('ts') or 0) / 1000.0 < 600}
            name = payload.get('name') or ''
            title = payload.get('title') or ''
            if payload.get('action') == 'open':
                if payload.get('jump'):
                    if payload.get('opened'):
                        log('扩展已跳转到绑定网址：%s%s' % (title or name or '网址',
                            '（浏览器已最大化）' if payload.get('maximized') else ''))
                    else:
                        log('扩展跳转绑定网址失败：%s（%s）'
                            % (title or name or '', payload.get('reason') or '未知原因'))
                elif payload.get('opened'):
                    log('扩展已打开监控页：%s%s' % (name or title or '调控页',
                        '（浏览器已最大化）' if payload.get('maximized') else ''))
                else:
                    log('扩展打开监控页失败：%s（%s）'
                        % (name or '', payload.get('reason') or payload.get('title') or '未知原因'))
            elif payload.get('action') == 'activate':
                if payload.get('ok'):
                    log('扩展已跳转到指定监控网页：%s（标签 #%s%s）'
                        % (name or (title or '监控网页')[:70], payload.get('tab_id') or '',
                           '，浏览器已置前' if payload.get('focused') else ''))
                else:
                    log('扩展跳转监控网页失败：%s（%s）'
                        % (name or (title or '监控网页')[:70],
                           '该标签可能已关闭' if payload.get('reason') == 'tab-closed' else (payload.get('reason') or '未知原因')))
            elif payload.get('action') == 'focus' and payload.get('created'):
                log('原千川标签都不在调控页 → 已新开调控页标签并定位、保持最大化：%s（指令 #%s）'
                    % (name or '', payload.get('seq') or ''))
            elif payload.get('action') == 'assistant_open':
                if payload.get('ok'):
                    log('追投助手工作台已打开：%s（%s）'
                        % (name or '追投工作台', '新开标签' if payload.get('created') else '切到已打开的工作台'))
                else:
                    log('打开追投工作台失败：%s（%s）' % (name or '', payload.get('reason') or '未知原因'))
            elif payload.get('action') == 'assistant_toggle':
                if payload.get('ok'):
                    log('追投助手页面面板已%s：%s（标签 #%s）'
                        % ('收起' if payload.get('minimized') else '展开', name or '千川页面', payload.get('tab_id') or ''))
                else:
                    _rsn = payload.get('reason') or '未知原因'
                    if _rsn == 'no-qianchuan-tab':
                        _rsn = '这个浏览器里没有打开千川页面'
                    elif _rsn == 'assistant-not-ready':
                        _rsn = '追投助手脚本还没就绪，请在千川页面按 F5 刷新后再点'
                    log('打开追投助手页面面板失败：%s（%s）' % (name or '', _rsn))
            elif payload.get('focused'):
                log('扩展已定位并圈选：%s%s' % (name or title or '目标任务',
                    '（浏览器已最大化）' if payload.get('maximized') else
                    '（注意：浏览器当前是 %s 状态，不是最大化；如未最大化请把扩展刷新到最新版）' % (payload.get('winState') or '窗口')))
            elif payload.get('reason') == 'opening':
                log('扩展正在打开千川标签：%s' % (name or ''))
            elif payload.get('reason') == 'not-found':
                log('扩展已切到千川（%s），但列表里没圈到任务行：%s —— 可能不在「调控」当前页，可在页面顶部横幅点任务名切换'
                    % (title[:24], name))
            elif payload.get('reason') == 'no-monitor-tab':
                log('扩展没找到调控页面：请先在 Chrome 打开千川「投放管理 → 调控」页再点；其他素材/详情页不会被自动切换')
            elif payload.get('reason') == 'inject-failed':
                log('扩展无法在千川页面运行脚本：请到 chrome://extensions 点扩展的刷新图标，再刷新千川页面')
            elif payload.get('reason') == 'create-failed':
                log('扩展打开千川标签失败：%s' % title)
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path == '/tab_layout':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
            except Exception:
                payload = {}
            try:
                apply_tab_layout(payload)
            except Exception:
                pass
            self.send_response(200); self._cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        if self.path != '/report':
            self.send_response(404); self.end_headers(); return
        try:
            n = int(self.headers.get('Content-Length') or 0)
            payload = json.loads(self.rfile.read(n).decode('utf-8'))
            process_report(payload)
            self.send_response(200)
            self._cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except Exception as e:
            log('上报解析失败：%s' % e)
            self.send_response(400)
            self._cors()
            self.end_headers()

    def log_message(self, *args):
        pass


def serve():
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    srv.daemon_threads = True
    log('本机服务已启动 · 127.0.0.1:%d' % PORT)
    srv.serve_forever()


# ── 基础组件 ──────────────────────────────────────────────
class Card(tk.Frame):
    """圆角卡片：Canvas 画背景，body 作为内容父容器"""
    def __init__(self, master, radius=14, fill=SURFACE, pad=18, height=None, **kw):
        super().__init__(master, bg=BG, **kw)
        if height:
            self.configure(height=height)
            self.pack_propagate(False)
        self.radius, self.fill, self.pad = radius, fill, pad
        self.cv = tk.Canvas(self, bg=BG, bd=0, highlightthickness=0)
        self.cv.pack(fill='both', expand=True)
        self.body = tk.Frame(self.cv, bg=fill)
        self._win = self.cv.create_window(pad, pad, window=self.body, anchor='nw')
        self.cv.bind('<Configure>', self._draw)

    def _draw(self, _=None):
        w, h = self.cv.winfo_width(), self.cv.winfo_height()
        if w < 2 or h < 2:
            return
        self.cv.delete('bg')
        r = min(self.radius, w // 2, h // 2)
        x1 = y1 = 0; x2 = w; y2 = h
        opt = dict(fill=self.fill, outline='', tags='bg')
        self.cv.create_rectangle(x1 + r, y1, x2 - r, y2, **opt)
        self.cv.create_rectangle(x1, y1 + r, x2, y2 - r, **opt)
        for ox, oy in ((x1, y1), (x2 - 2 * r, y1), (x1, y2 - 2 * r), (x2 - 2 * r, y2 - 2 * r)):
            self.cv.create_oval(ox, oy, ox + 2 * r, oy + 2 * r, **opt)
        self.cv.coords(self._win, self.pad, self.pad)
        self.cv.itemconfig(self._win, width=max(1, w - 2 * self.pad), height=max(1, h - 2 * self.pad))


class Btn(tk.Label):
    """扁平按钮，带轻微 hover"""
    def __init__(self, master, text, command, primary=False, width=None, **kw):
        bg = BRAND if primary else SURFACE2
        fg = '#FFFFFF' if primary else TEXT
        hover = BRAND_L if primary else '#D9EEE7'
        super().__init__(master, text=text, font=(F_UI, 10), bg=bg, fg=fg,
                         padx=18, pady=8, cursor='hand2', width=width,
                         highlightbackground=LINE, highlightthickness=0 if primary else 1, **kw)
        self._bg, self._hover, self._cmd = bg, hover, command
        self.bind('<Button-1>', lambda e: (play_click_sound(), self._cmd()))
        self.bind('<Enter>', lambda e: self.configure(bg=self._hover))
        self.bind('<Leave>', lambda e: self.configure(bg=self._bg))


def hairline(master, color=LINE, height=1):
    f = tk.Frame(master, bg=color, height=height)
    return f


class _POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [('cx', ctypes.c_long), ('cy', ctypes.c_long)]


class _BLEND(ctypes.Structure):
    _fields_ = [('BlendOp', ctypes.c_ubyte), ('BlendFlags', ctypes.c_ubyte),
                ('SourceConstantAlpha', ctypes.c_ubyte), ('AlphaFormat', ctypes.c_ubyte)]


class _BMIH(ctypes.Structure):
    _fields_ = [('biSize', ctypes.c_uint32), ('biWidth', ctypes.c_long), ('biHeight', ctypes.c_long),
                ('biPlanes', ctypes.c_uint16), ('biBitCount', ctypes.c_uint16),
                ('biCompression', ctypes.c_uint32), ('biSizeImage', ctypes.c_uint32),
                ('biXPelsPerMeter', ctypes.c_long), ('biYPelsPerMeter', ctypes.c_long),
                ('biClrUsed', ctypes.c_uint32), ('biClrImportant', ctypes.c_uint32)]


class _BMI(ctypes.Structure):
    _fields_ = [('bmiHeader', _BMIH), ('bmiColors', ctypes.c_uint32 * 3)]


class AlertWindow:
    """透明外圈预警 —— 逐像素 alpha 分层窗口（UpdateLayeredWindow）：
    屏幕四周一圈纯红霓虹发光边框，带平滑渐变光晕（内亮外渐隐），
    中间完全透明、鼠标可穿透；闪烁为同色红的柔和呼吸。"""

    BAND = 120     # 发光带总宽度：自屏幕边缘向内的最大扩散距离（像素）
    CORE = 6       # 核心亮线中心位置（px）

    # ── 光晕查找表：每个距离 d 对应 (alpha, 预乘后 BGRA 字节) ──
    _TAB = None

    @classmethod
    def _table(cls):
        if cls._TAB is not None:
            return cls._TAB
        tab = []
        for d in range(cls.BAND):
            sharp = math.exp(-((d - cls.CORE) / 9.0) ** 2)     # 细亮线
            wide = math.exp(-((d - cls.CORE) / 36.0) ** 2)     # 宽光晕
            a = min(1.0, 0.92 * wide + 0.70 * sharp)
            ai = int(round(a * 255))
            w = min(1.0, max(0.0, (d - cls.CORE) / 70.0))
            # 核心偏亮橙红 → 外围深红
            r = int(round(255 + (196 - 255) * w))
            g = int(round(96 + (16 - 96) * w))
            b = int(round(86 + (26 - 86) * w))
            pm = bytes(((b * ai) // 255, (g * ai) // 255, (r * ai) // 255, ai))
            tab.append((ai, pm))
        cls._TAB = tab
        return tab

    @classmethod
    def _build_glow(cls, w, h):
        """生成整屏 BGRA 预乘缓冲：四条边按距离取光晕表，取四边最大者。"""
        tab = cls._table()
        B = cls.BAND
        zero = b'\x00\x00\x00\x00'
        buf = bytearray(w * h * 4)
        stride = w * 4
        for y in range(h):
            dt = y if y < B else -1
            db = (h - 1 - y) if (h - 1 - y) < B else -1
            if dt >= 0 and (db < 0 or tab[dt][0] >= tab[db][0]):
                vd, va = dt, tab[dt][0]
            elif db >= 0:
                vd, va = db, tab[db][0]
            else:
                vd, va = -1, 0
            ro = y * stride
            if vd >= 0:
                pv = tab[vd][1]
                buf[ro + B * 4: ro + (w - B) * 4] = pv * (w - 2 * B)
            else:
                pv = zero
            for x in range(B):
                p = tab[x][1] if tab[x][0] >= va else pv
                i = ro + x * 4
                buf[i:i + 4] = p
                j = ro + (w - 1 - x) * 4
                buf[j:j + 4] = p
        return bytes(buf)

    def __init__(self, app, hits, red_pct, level='red', ring=True, tip=True):
        self.app = app
        self.level = 'orange' if level == 'orange' else 'red'
        self.hits = hits
        self.red_pct = red_pct
        self._closed = False
        self._memdc = None
        self._hbitmap = None
        self._alpha_level = 255
        self._t = 0.0
        self.w = None
        self.tip = None
        self._tip_on = bool(tip)

        u = ctypes.windll.user32
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        self._sw, self._sh = sw, sh

        # ① 发光外圈窗口：无边框置顶铺满屏幕，分层窗口承载带 alpha 的光晕图（仅红色 + 开启「全屏红色提醒」时）
        if ring and self.level == 'red':
            self.w = tk.Toplevel(app)
            apply_icon(self.w)
            self.w.overrideredirect(True)
            self.w.attributes('-topmost', True)
            self.w.geometry('%dx%d+0+0' % (sw, sh))
            self.w.configure(bg='#000000')
            self.w.update_idletasks()
            self._hwnd = u.GetAncestor(self.w.winfo_id(), 2)
            self._init_ring()
            self.w.bind('<Escape>', lambda e: self.close())

        # ② 顶部提示条（独立小窗，可点关闭；「软件弹窗提醒」）
        if tip:
            self._build_tip()

        if self.w is not None:
            self._pulse()

    def _init_ring(self):
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        self._u, self._g = u, g

        u.GetWindowLongW.restype = ctypes.c_long
        ex = u.GetWindowLongW(self._hwnd, -20)
        # WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
        # WS_EX_TRANSPARENT：鼠标穿透 —— 红色光晕照常显示，但点击屏幕边缘会落到原本的窗口上；
        # WS_EX_NOACTIVATE：点击/弹出时不影响焦点；去掉 WS_EX_APPWINDOW 避免出现在任务栏/Alt-Tab
        ex = (ex | 0x00080000 | 0x00000080 | 0x00000020 | 0x08000000) & ~0x00040000
        u.SetWindowLongW(self._hwnd, -20, ex)

        u.UpdateLayeredWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
                                          ctypes.c_void_p, ctypes.POINTER(_POINT),
                                          ctypes.c_uint32, ctypes.POINTER(_BLEND), ctypes.c_uint32]
        u.UpdateLayeredWindow.restype = ctypes.c_int
        g.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BMI), ctypes.c_uint32,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint32]
        g.CreateDIBSection.restype = ctypes.c_void_p
        g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        g.CreateCompatibleDC.restype = ctypes.c_void_p
        g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        g.SelectObject.restype = ctypes.c_void_p
        g.DeleteObject.argtypes = [ctypes.c_void_p]
        g.DeleteDC.argtypes = [ctypes.c_void_p]
        u.GetDC.argtypes = [ctypes.c_void_p]
        u.GetDC.restype = ctypes.c_void_p
        u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        W, H = self._sw, self._sh
        hscreen = u.GetDC(0)
        self._memdc = g.CreateCompatibleDC(hscreen)
        bmi = _BMI()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
        bmi.bmiHeader.biWidth = W
        bmi.bmiHeader.biHeight = -H          # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0      # BI_RGB
        bits = ctypes.c_void_p()
        self._hbitmap = g.CreateDIBSection(self._memdc, ctypes.byref(bmi), 0,
                                           ctypes.byref(bits), None, 0)
        u.ReleaseDC(0, hscreen)
        if not self._hbitmap or not bits.value:
            return
        g.SelectObject(self._memdc, self._hbitmap)
        buf = self._build_glow(W, H)
        ctypes.memmove(bits.value, buf, len(buf))
        self._push()

    def _push(self):
        if not self._memdc:
            return
        try:
            pt_dst = _POINT(0, 0)
            sz = _SIZE(self._sw, self._sh)
            pt_src = _POINT(0, 0)
            blend = _BLEND(0, 0, self._alpha_level, 1)   # AC_SRC_OVER / AC_SRC_ALPHA
            self._u.UpdateLayeredWindow(self._hwnd, None, ctypes.byref(pt_dst), ctypes.byref(sz),
                                        self._memdc, ctypes.byref(pt_src), 0,
                                        ctypes.byref(blend), 2)   # ULW_ALPHA
        except Exception:
            pass

    def _pulse(self):
        """同色红柔和呼吸：只改整体 alpha 系数，不换色"""
        if self._closed or self.w is None or not self.w.winfo_exists():
            return
        self._t += 0.085
        val = 0.74 + 0.26 * (0.5 + 0.5 * math.sin(self._t))
        self._alpha_level = max(0, min(255, int(val * 255)))
        self._push()
        try:
            self.w.after(60, self._pulse)
        except tk.TclError:
            pass

    def _build_tip(self):
        hits = self.hits or []
        n = len(hits)
        rows = hits[:5]
        extra = n - len(rows)
        is_o = (self.level == 'orange')
        c_bg = '#C2660A' if is_o else '#C81E28'
        c_row = '#A9580A' if is_o else '#B01821'
        c_dim = '#FFE7C7' if is_o else '#FFD9DA'
        c_acc = '#FFD98A' if is_o else '#FFE27A'
        c_chip_bg = '#FFE9CC' if is_o else '#FFE1E2'
        W = min(self._sw - 160, 980)
        th = 52 + len(rows) * 40 + (26 if extra > 0 else 0) + 10 + 50   # + 底部两行规则脚注
        tx = (self._sw - W) // 2
        ty = self.BAND - 16
        self.tip = tk.Toplevel(self.app)
        self.tip.overrideredirect(True)
        self.tip.attributes('-topmost', True)
        self.tip.geometry('%dx%d+%d+%d' % (W, th, tx, ty))
        self.tip.configure(bg=c_bg)

        # 标题行
        head = tk.Frame(self.tip, bg=c_bg)
        head.pack(fill='x', padx=18, pady=(10, 8))
        tk.Label(head, text=('● 橙色预警' if is_o else '● 预算预警'), font=(F_UI, 12, 'bold'),
                 fg='#FFFFFF', bg=c_bg).pack(side='left')
        _sub = ('  %d 条任务达到橙色预警线（仅软件内提示），点「去改预算」直接定位：' % n
                if is_o else '  %d 条任务达到红色预警线，点「去改预算」直接定位：' % n)
        tk.Label(head, text=_sub, font=(F_UI, 10), fg=c_dim, bg=c_bg).pack(side='left')
        close = tk.Label(head, text=' 关闭 ✕ ', font=(F_UI, 9, 'bold'),
                         fg=c_bg, bg='#FFFFFF', cursor='hand2')
        close.pack(side='right')
        close.bind('<Button-1>', lambda e: self.close())

        # 命中计划清单：直播间 + 名称 + 触发规则 + 已用占比 + 余额 + 去改预算
        for h in rows:
            r = tk.Frame(self.tip, bg=c_row, height=34)
            r.pack(fill='x', padx=14, pady=(0, 6))
            r.pack_propagate(False)
            room = str(h.get('live') or h.get('account') or '').strip()
            if room:
                if len(room) > 9:
                    room = room[:8] + '…'
                tk.Label(r, text=' ' + room + ' ', font=(F_UI, 8, 'bold'), fg=c_bg,
                         bg=c_chip_bg, padx=4, pady=1).pack(side='left', padx=(10, 6))
            pt = ptype_of(h)
            if pt:
                if pt == '控成本':
                    pt_fg, pt_bg = '#7A3B00', '#FFE27A'
                else:
                    pt_fg, pt_bg = '#0B4A8F', '#CFE8FF'
                tk.Label(r, text=' ' + pt + '追投 ', font=(F_UI, 8, 'bold'), fg=pt_fg,
                         bg=pt_bg, padx=3, pady=1).pack(side='left', padx=(0, 5))
            name = str(h.get('name') or h.get('id') or '未命名')
            if len(name) > 13:
                name = name[:12] + '…'
            tk.Label(r, text=name, font=(F_UI, 10), fg='#FFFFFF', bg=c_row,
                     anchor='w').pack(side='left', padx=(0, 8))
            go = tk.Label(r, text=' 去改预算 → ', font=(F_UI, 9, 'bold'), fg=c_bg,
                          bg='#FFFFFF', cursor='hand2')
            go.pack(side='right', padx=(8, 8), pady=5)
            go.bind('<Button-1>', lambda e, hit=h: self.app.jump_and_mark(hit, alert=self))
            bal = h.get('balance')
            tk.Label(r, text='余额 %s 元' % ('%.2f' % float(bal) if bal is not None else '—'),
                     font=(F_UI, 9), fg=c_dim, bg=c_row).pack(side='right', padx=(4, 10))
            pct = h.get('pct')
            tk.Label(r, text=('已用 %.1f%%' % float(pct)) if pct is not None else '—',
                     font=(F_UI, 10, 'bold'), fg=c_acc, bg=c_row).pack(side='right', padx=(4, 12))
            rv = h.get('roi')
            if rv is not None:
                try:
                    tk.Label(r, text=('ROI %.2f' % float(rv)), font=(F_UI, 9, 'bold'),
                             fg=c_dim, bg=c_row).pack(side='right', padx=(4, 8))
                except (TypeError, ValueError):
                    pass
            tag = str(h.get('rule_tag') or '')
            if tag:
                tk.Label(r, text=tag, font=(F_UI, 8), fg=c_dim, bg=c_row).pack(side='right', padx=(4, 6))

        if extra > 0:
            tk.Label(self.tip, text='另有 %d 条命中任务，见主面板列表' % extra,
                     font=(F_UI, 9), fg=c_dim, bg=c_bg).pack(anchor='w', padx=22, pady=(0, 6))
        # 规则脚注：命中依据的档位规则一目了然（两行，确保不截断）
        tk.Label(self.tip, text=rules_brief(), font=(F_UI, 8), fg=c_dim,
                 bg=c_bg, anchor='w', justify='left').pack(fill='x', padx=20, pady=(2, 0))
        self.tip.bind('<Escape>', lambda e: self.close())

    def update_hits(self, hits, red_pct=None):
        """红色名单变少时原地重建顶部提醒条（外圈光晕保持不动，不重新响铃）。"""
        if self._closed:
            return
        hits = list(hits or [])
        if not hits:
            self.close()
            return
        self.hits = hits
        if red_pct is not None:
            self.red_pct = red_pct
        if not getattr(self, '_tip_on', False):
            return
        try:
            if getattr(self, 'tip', None) is not None and self.tip.winfo_exists():
                self.tip.destroy()
        except tk.TclError:
            pass
        self._build_tip()

    def close(self):
        self._closed = True
        for win in (getattr(self, 'tip', None), getattr(self, 'w', None)):
            try:
                if win is not None and win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass
        try:
            if self._hbitmap:
                self._g.DeleteObject(self._hbitmap)
                self._hbitmap = None
            if self._memdc:
                self._g.DeleteDC(self._memdc)
                self._memdc = None
        except Exception:
            pass
        try:
            if getattr(self.app, 'alert_win', None) is self:
                self.app.alert_win = None
            if getattr(self.app, 'orange_win', None) is self:
                self.app.orange_win = None
        except Exception:
            pass


class LogWindow:
    """独立运行日志小窗：可自由移动 / 收起；点关闭仅隐藏，日志继续累积。"""

    def __init__(self, app):
        self.app = app
        self.visible = True
        self.pin_on = False
        self.win = tk.Toplevel(app)
        apply_icon(self.win)
        self.win.title('运行日志 · 预算监控小窗')
        self.win.configure(bg=BG)
        self.win.minsize(360, 240)
        self.win.protocol('WM_DELETE_WINDOW', self.hide)

        wrap = tk.Frame(self.win, bg=BG)
        wrap.pack(fill='both', expand=True, padx=14, pady=12)
        head = tk.Frame(wrap, bg=BG)
        head.pack(fill='x', pady=(0, 8))
        tk.Label(head, text='运行日志', font=(F_UI, 12, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        tk.Label(head, text='  LIVE', font=(F_NUM, 8), fg=DIM, bg=BG).pack(side='left')

        def small_btn(text, cmd):
            b = tk.Label(head, text=text, font=(F_UI, 9), fg=MUTED, bg=SURFACE2,
                         padx=10, pady=3, cursor='hand2')
            b.pack(side='right', padx=(6, 0))
            b.bind('<Button-1>', lambda e: cmd())
            b.bind('<Enter>', lambda e, w=b: w.configure(bg='#E7EBF0'))
            return b

        small_btn('收起', self.hide)
        small_btn('清空', self.clear)
        self.pin_btn = small_btn('置顶', self.toggle_pin)
        self.pin_btn.bind('<Enter>', lambda e: None if self.pin_on else self.pin_btn.configure(bg='#E7EBF0'))

        body = tk.Frame(wrap, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        body.pack(fill='both', expand=True)
        self.text = tk.Text(body, font=('Consolas', 9), bg=SURFACE, fg=MUTED,
                            insertbackground=MUTED, relief='flat', bd=0,
                            highlightthickness=0, selectbackground=SURFACE2,
                            wrap='word', padx=10, pady=8)
        sb = ttk.Scrollbar(body, orient='vertical', command=self.text.yview,
                           style='Q.Vertical.TScrollbar')
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.text.pack(side='left', fill='both', expand=True)
        self.win.after(140, self._titlebar)
        self.visible = False
        self.win.withdraw()

    def open_beside(self):
        """首次打开：摆到主窗右侧后再显示，避免先在左上角闪一下。"""
        self.place_beside()
        self.show()

    def _titlebar(self):
        """Win11：把小窗标题栏染成浅色，与主窗口一致。"""
        try:
            hwnd = ctypes.windll.user32.GetAncestor(self.win.winfo_id(), 2)
            dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
            dwm(hwnd, 20, ctypes.byref(ctypes.c_int(0)), 4)
            caption = ctypes.c_uint32(0x00F9F8F6)
            textc = ctypes.c_uint32(0x0030241B)
            dwm(hwnd, 35, ctypes.byref(caption), 4)
            dwm(hwnd, 36, ctypes.byref(textc), 4)
        except Exception:
            pass

    def place_beside(self, w=470, h=440):
        """默认放在主窗口右侧空位；右侧放不下则靠屏幕右缘。"""
        try:
            self.app.update_idletasks()
            sx, sy = self.app.winfo_rootx(), self.app.winfo_rooty()
            sw = self.app.winfo_width()
            scr_w, scr_h = self.app.winfo_screenwidth(), self.app.winfo_screenheight()
            x = sx + sw + 14
            if x + w > scr_w - 8:
                x = max(8, scr_w - w - 16)
            y = sy + 56
            if y + h > scr_h - 48:
                y = max(8, scr_h - h - 70)
            self.win.geometry('%dx%d+%d+%d' % (w, h, x, y))
        except Exception:
            write_crash_log('place_beside://n' + traceback.format_exc())

    def append(self, line):
        try:
            self.text.insert('end', line + '\n')
            self.text.see('end')
        except tk.TclError:
            pass

    def clear(self):
        try:
            self.text.delete('1.0', 'end')
        except tk.TclError:
            pass

    def toggle_pin(self):
        self.pin_on = not self.pin_on
        try:
            self.win.attributes('-topmost', self.pin_on)
        except tk.TclError:
            pass
        self.pin_btn.configure(bg=BRAND if self.pin_on else SURFACE2,
                               fg='#FFFFFF' if self.pin_on else MUTED)

    def hide(self):
        self.visible = False
        try:
            self.win.withdraw()
        except tk.TclError:
            pass

    def show(self):
        self.visible = True
        try:
            self.win.deiconify()
            self.win.lift()
        except Exception:
            write_crash_log('log show://n' + traceback.format_exc())


def _center_popup(win, parent, w, h):
    """把弹窗居中到父窗口（并保证不超出屏幕）。"""
    try:
        win.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        x = px + (pw - w) // 2
        y = py + (ph - h) // 2
        x = max(0, min(x, sw - w))
        y = max(0, min(y, sh - h))
        win.geometry('%dx%d+%d+%d' % (w, h, x, y))
    except Exception:
        pass


def _mini_btn(master, text, cmd, primary=False, danger=False):
    """小巧的文字按钮（规则管理列表 / 编辑窗用）。"""
    bg = BRAND if primary else ('#FDECEC' if danger else SURFACE2)
    fg = '#FFFFFF' if primary else (ACCENT_D if danger else TEXT)
    hover = BRAND_L if primary else ('#F9D9DA' if danger else '#D9EEE7')
    lb = tk.Label(master, text=text, font=(F_UI, 9), bg=bg, fg=fg,
                  padx=11, pady=5, cursor='hand2')
    lb.bind('<Button-1>', lambda e: (play_click_sound(), cmd()))
    lb.bind('<Enter>', lambda e, w=lb, h=hover: w.configure(bg=h))
    lb.bind('<Leave>', lambda e, w=lb, b=bg: w.configure(bg=b))
    return lb


class RuleEditWindow(tk.Toplevel):
    """新建 / 编辑一条预警规则：预算范围 + 按占比或按剩余预算 + 橙/红阈值。"""
    LOWER_OPS = ('不限制', '大于', '大于等于')
    UPPER_OPS = ('不限制', '小于', '小于等于')

    def __init__(self, parent, app, rule=None):
        super().__init__(parent)
        self.app = app
        self.orig = dict(rule) if rule else None
        self.result = None
        self.title('编辑规则' if rule else '新建规则')
        apply_icon(self)
        self.configure(bg=SURFACE)
        self.resizable(False, False)
        self.transient(parent)
        self._build()
        self.update_idletasks()
        w = max(620, self.winfo_reqwidth())
        h = max(460, self.winfo_reqheight())
        _center_popup(self, parent, w, h)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.protocol('WM_DELETE_WINDOW', self.destroy)
        self.bind('<Escape>', lambda e: self.destroy())
        try:
            self.lower_cb.focus_set()
        except Exception:
            pass

    def _build(self):
        wrap = tk.Frame(self, bg=SURFACE)
        wrap.pack(fill='both', expand=True, padx=26, pady=(18, 8))
        tk.Label(wrap, text=self.title(), font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w')
        tk.Label(wrap, text='当调控预算落在下面的范围内时，按所选方式判断橙色 / 红色预警。',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(3, 12))

        # ── 预算范围 ──
        rf = tk.Frame(wrap, bg=SURFACE)
        rf.pack(fill='x')
        tk.Label(rf, text='调控预算范围', font=(F_UI, 10, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', pady=(0, 8))
        rrow = tk.Frame(rf, bg=SURFACE)
        rrow.pack(fill='x')
        self.lower_op = tk.StringVar()
        self.upper_op = tk.StringVar()
        self.lower_val = tk.StringVar()
        self.upper_val = tk.StringVar()
        cb_style = dict(font=(F_UI, 10), state='readonly', width=7)
        self.lower_cb = ttk.Combobox(rrow, textvariable=self.lower_op, values=self.LOWER_OPS, **cb_style)
        self.lower_cb.pack(side='left')
        self.lower_entry = tk.Entry(rrow, textvariable=self.lower_val, width=9, font=(F_NUM, 11),
                                    bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief='flat',
                                    highlightbackground=LINE, highlightthickness=1, bd=0,
                                    justify='center')
        self.lower_entry.pack(side='left', padx=(8, 4), ipady=5)
        tk.Label(rrow, text='元　至', font=(F_UI, 10), fg=MUTED, bg=SURFACE).pack(side='left', padx=(0, 8))
        self.upper_cb = ttk.Combobox(rrow, textvariable=self.upper_op, values=self.UPPER_OPS, **cb_style)
        self.upper_cb.pack(side='left')
        self.upper_entry = tk.Entry(rrow, textvariable=self.upper_val, width=9, font=(F_NUM, 11),
                                    bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief='flat',
                                    highlightbackground=LINE, highlightthickness=1, bd=0,
                                    justify='center')
        self.upper_entry.pack(side='left', padx=(8, 4), ipady=5)
        tk.Label(rrow, text='元', font=(F_UI, 10), fg=MUTED, bg=SURFACE).pack(side='left')
        self.lower_cb.bind('<<ComboboxSelected>>', self._sync_range)
        self.upper_cb.bind('<<ComboboxSelected>>', self._sync_range)

        # ── 监控方式 ──
        mf = tk.Frame(wrap, bg=SURFACE)
        mf.pack(fill='x', pady=(14, 0))
        tk.Label(mf, text='监控方式', font=(F_UI, 10, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', pady=(0, 6))
        mrow = tk.Frame(mf, bg=SURFACE)
        mrow.pack(fill='x')
        self.mode_var = tk.StringVar(value='pct')
        for txt, val in (('按消耗占比（%）', 'pct'), ('按剩余预算（元）', 'remain')):
            tk.Radiobutton(mrow, text=txt, variable=self.mode_var, value=val,
                           command=self._sync_mode, font=(F_UI, 10), fg=TEXT, bg=SURFACE,
                           activebackground=SURFACE, activeforeground=TEXT, selectcolor=SURFACE,
                           highlightthickness=0, bd=0, padx=0, pady=3).pack(side='left', padx=(0, 26))

        # ── 阈值 ──
        tf = tk.Frame(wrap, bg=SURFACE)
        tf.pack(fill='x', pady=(13, 0))
        tk.Label(tf, text='预警阈值', font=(F_UI, 10, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', pady=(0, 6))
        trow = tk.Frame(tf, bg=SURFACE)
        trow.pack(fill='x')
        self.o_var = tk.StringVar()
        self.r_var = tk.StringVar()
        tk.Label(trow, text='橙色预警', font=(F_UI, 10), fg=ORANGE_D, bg=SURFACE).pack(side='left')
        self.o_pre = tk.Label(trow, text='消耗占比 ≥', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.o_pre.pack(side='left', padx=(6, 4))
        tk.Entry(trow, textvariable=self.o_var, width=6, font=(F_NUM, 11), bg=SURFACE2, fg=ORANGE_D,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE,
                 highlightthickness=1, bd=0, justify='center').pack(side='left', ipady=5)
        self.o_unit = tk.Label(trow, text='%', font=(F_UI, 9), fg=DIM, bg=SURFACE)
        self.o_unit.pack(side='left', padx=(4, 16))
        tk.Label(trow, text='红色全屏', font=(F_UI, 10), fg=ACCENT_D, bg=SURFACE).pack(side='left')
        self.r_pre = tk.Label(trow, text='消耗占比 ≥', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.r_pre.pack(side='left', padx=(6, 4))
        tk.Entry(trow, textvariable=self.r_var, width=6, font=(F_NUM, 11), bg=SURFACE2, fg=ACCENT_D,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE,
                 highlightthickness=1, bd=0, justify='center').pack(side='left', ipady=5)
        self.r_unit = tk.Label(trow, text='%', font=(F_UI, 9), fg=DIM, bg=SURFACE)
        self.r_unit.pack(side='left', padx=(4, 0))

        tk.Label(wrap, text='范围两端都可选「不限制」；多条规则同时命中时优先使用范围更窄的规则；'
                            '未命中任何规则的预算按「默认规则」判断（默认规则也可编辑 / 删除，'
                            '删除后未命中规则的任务不再预警）。',
                 font=(F_UI, 8), fg=MUTED, bg=SURFACE, justify='left', wraplength=560,
                 ).pack(anchor='w', pady=(12, 0))

        self.err_l = tk.Label(wrap, text='', font=(F_UI, 9), fg=ACCENT_D, bg=SURFACE,
                              anchor='nw', justify='left', wraplength=550, height=2)
        self.err_l.pack(fill='x', pady=(4, 0))

        # 按钮栏放在 wrap 之外固定贴底，内容再多也不会把按钮挤出窗口
        brow = tk.Frame(self, bg=SURFACE)
        brow.pack(fill='x', padx=26, pady=(0, 18))
        _mini_btn(brow, '取消', self.destroy).pack(side='right')
        _mini_btn(brow, '保存规则', self.save, primary=True).pack(side='right', padx=(0, 10))

        # 初值
        if self.orig:
            rl = self.orig
            mn, mx = rl.get('min'), rl.get('max')
            self.lower_op.set('不限制' if mn is None else ('大于等于' if rl.get('min_inc') else '大于'))
            self.upper_op.set('不限制' if mx is None else ('小于等于' if rl.get('max_inc') else '小于'))
            self.lower_val.set('' if mn is None else _fmt_num(mn))
            self.upper_val.set('' if mx is None else _fmt_num(mx))
            self.mode_var.set('remain' if rl.get('mode') == 'remain' else 'pct')
            self.o_var.set(_fmt_num(rl.get('orange')))
            self.r_var.set(_fmt_num(rl.get('red')))
        else:
            self.lower_op.set('大于等于')
            self.upper_op.set('小于')
            self.lower_val.set('500')
            self.upper_val.set('1000')
            self.mode_var.set('pct')
            self.o_var.set('50')
            self.r_var.set('70')
        self._sync_range()
        self._sync_mode()

    def _sync_range(self, _=None):
        for cb, op, ent, val in ((self.lower_cb, self.lower_op, self.lower_entry, self.lower_val),
                                 (self.upper_cb, self.upper_op, self.upper_entry, self.upper_val)):
            try:
                if op.get() == '不限制':
                    val.set('')
                    ent.configure(state='disabled', bg='#EEF1F4', fg=DIM)
                else:
                    ent.configure(state='normal', bg=SURFACE2, fg=TEXT)
            except tk.TclError:
                pass

    def _sync_mode(self):
        if self.mode_var.get() == 'remain':
            self.o_pre.configure(text='剩余预算 <')
            self.r_pre.configure(text='剩余预算 <')
            self.o_unit.configure(text='元')
            self.r_unit.configure(text='元')
            if self.o_var.get().strip() == '50' and self.r_var.get().strip() == '70':
                self.o_var.set('500')
                self.r_var.set('300')
        else:
            self.o_pre.configure(text='消耗占比 ≥')
            self.r_pre.configure(text='消耗占比 ≥')
            self.o_unit.configure(text='%')
            self.r_unit.configure(text='%')
            if self.o_var.get().strip() == '500' and self.r_var.get().strip() == '300':
                self.o_var.set('50')
                self.r_var.set('70')

    def save(self):
        rid = self.orig.get('id', '') if self.orig else ''
        rule, err = build_rule_from_fields(
            self.lower_op.get(), self.lower_val.get(),
            self.upper_op.get(), self.upper_val.get(),
            self.mode_var.get(), self.o_var.get(), self.r_var.get(), rid)
        if err:
            self.err_l.configure(text='⚠ ' + err)
            return
        self.result = rule
        self.destroy()


class RoiRuleEditWindow(tk.Toplevel):
    """新建 / 编辑一条「调控支付ROI」预警规则：
    消耗前提（调控消耗 > X 才判）+ 条件（ROI 低于阈值 / ROI 比上一轮下降 ≥ X%）+ 橙/红阈值。"""

    def __init__(self, parent, app, rule=None):
        super().__init__(parent)
        self.app = app
        self.orig = dict(rule) if rule else None
        self.result = None
        self.title('编辑 ROI 规则' if rule else '新建 ROI 规则')
        apply_icon(self)
        self.configure(bg=SURFACE)
        self.resizable(False, False)
        self.transient(parent)
        self._build()
        self.update_idletasks()
        w = max(620, self.winfo_reqwidth())
        h = max(360, self.winfo_reqheight())
        _center_popup(self, parent, w, h)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.protocol('WM_DELETE_WINDOW', self.destroy)
        self.bind('<Escape>', lambda e: self.destroy())

    def _build(self):
        wrap = tk.Frame(self, bg=SURFACE)
        wrap.pack(fill='both', expand=True, padx=26, pady=(16, 8))
        tk.Label(wrap, text=self.title(), font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w')
        tk.Label(wrap, text='当下面条件满足时，按 ROI 阈值给该任务橙色（软件内）/ 红色（全屏）预警。',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(3, 10))

        # ── 消耗前提 ──
        cf = tk.Frame(wrap, bg=SURFACE)
        cf.pack(fill='x')
        tk.Label(cf, text='消耗前提', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w', pady=(0, 6))
        crow = tk.Frame(cf, bg=SURFACE)
        crow.pack(fill='x')
        tk.Label(crow, text='调控消耗 >', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')
        self.mc_var = tk.StringVar()
        tk.Entry(crow, textvariable=self.mc_var, width=8, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE,
                 highlightthickness=1, bd=0, justify='center').pack(side='left', padx=(8, 4), ipady=5)
        tk.Label(crow, text='元　（消耗不超过这个数的任务不判这条规则；0 或留空 = 不限制）',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(side='left')

        # ── 条件类型 ──
        kf = tk.Frame(wrap, bg=SURFACE)
        kf.pack(fill='x', pady=(12, 0))
        tk.Label(kf, text='预警条件', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w', pady=(0, 6))
        self.kind_var = tk.StringVar(value='value')
        krow = tk.Frame(kf, bg=SURFACE)
        krow.pack(fill='x')
        for txt, val in (('调控支付ROI 低于阈值', 'value'), ('调控支付ROI 比上一轮下降', 'drop')):
            tk.Radiobutton(krow, text=txt, variable=self.kind_var, value=val,
                           command=self._sync_kind, font=(F_UI, 10), fg=TEXT, bg=SURFACE,
                           activebackground=SURFACE, activeforeground=TEXT, selectcolor=SURFACE,
                           highlightthickness=0, bd=0, padx=0, pady=3).pack(side='left', padx=(0, 26))

        # ── 阈值 ──
        tf = tk.Frame(wrap, bg=SURFACE)
        tf.pack(fill='x', pady=(10, 0))
        tk.Label(tf, text='预警阈值', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w', pady=(0, 6))
        trow = tk.Frame(tf, bg=SURFACE)
        trow.pack(fill='x')
        tk.Label(trow, text='橙色预警', font=(F_UI, 10), fg=ORANGE_D, bg=SURFACE).pack(side='left')
        self.o_pre = tk.Label(trow, text='ROI ≤', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.o_pre.pack(side='left', padx=(6, 4))
        self.o_var = tk.StringVar()
        self.o_entry = tk.Entry(trow, textvariable=self.o_var, width=7, font=(F_NUM, 11), bg=SURFACE2,
                                fg=ORANGE_D, insertbackground=TEXT, relief='flat',
                                highlightbackground=LINE, highlightthickness=1, bd=0, justify='center')
        self.o_entry.pack(side='left', ipady=5)
        self.o_unit = tk.Label(trow, text='', font=(F_UI, 9), fg=DIM, bg=SURFACE)
        self.o_unit.pack(side='left', padx=(2, 16))
        tk.Label(trow, text='红色全屏', font=(F_UI, 10), fg=ACCENT_D, bg=SURFACE).pack(side='left')
        self.r_pre = tk.Label(trow, text='ROI ≤', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.r_pre.pack(side='left', padx=(6, 4))
        self.r_var = tk.StringVar()
        self.r_entry = tk.Entry(trow, textvariable=self.r_var, width=7, font=(F_NUM, 11), bg=SURFACE2,
                                fg=ACCENT_D, insertbackground=TEXT, relief='flat',
                                highlightbackground=LINE, highlightthickness=1, bd=0, justify='center')
        self.r_entry.pack(side='left', ipady=5)
        self.r_unit = tk.Label(trow, text='', font=(F_UI, 9), fg=DIM, bg=SURFACE)
        self.r_unit.pack(side='left', padx=(2, 0))

        self.hint_l = tk.Label(wrap, text='', font=(F_UI, 8), fg=MUTED, bg=SURFACE, justify='left',
                               wraplength=560)
        self.hint_l.pack(anchor='w', pady=(10, 0))

        self.en_var = tk.BooleanVar(value=True)
        tk.Checkbutton(wrap, text='启用这条 ROI 规则', variable=self.en_var, font=(F_UI, 10),
                       fg=TEXT, bg=SURFACE, activebackground=SURFACE, selectcolor=SURFACE,
                       highlightthickness=0, bd=0).pack(anchor='w', pady=(10, 0))

        self.err_l = tk.Label(wrap, text='', font=(F_UI, 9), fg=ACCENT_D, bg=SURFACE, anchor='w')
        self.err_l.pack(fill='x', pady=(4, 0))

        brow = tk.Frame(self, bg=SURFACE)
        brow.pack(fill='x', padx=26, pady=(0, 16))
        _mini_btn(brow, '取消', self.destroy).pack(side='right')
        _mini_btn(brow, '保存规则', self.save, primary=True).pack(side='right', padx=(0, 10))

        if self.orig:
            rl = self.orig
            try:
                _mc = float(rl.get('min_cost') or 0)
            except (TypeError, ValueError):
                _mc = 0.0
            self.mc_var.set(_fmt_num(_mc) if _mc > 0 else '0')
            self.kind_var.set('drop' if rl.get('kind') == 'drop' else 'value')
            self.o_var.set(_fmt_num(rl.get('orange')))
            self.r_var.set(_fmt_num(rl.get('red')))
            self.en_var.set(bool(rl.get('enabled', True)))
        else:
            self.mc_var.set('0')
            self.kind_var.set('value')
            self.o_var.set('4')
            self.r_var.set('3')
        self._sync_kind()

    def _sync_kind(self):
        if self.kind_var.get() == 'drop':
            self.o_pre.configure(text='较上一轮下降 ≥')
            self.r_pre.configure(text='较上一轮下降 ≥')
            self.o_unit.configure(text='%')
            self.r_unit.configure(text='%')
            self.hint_l.configure(text='例子：上一轮 ROI 5.0 → 本轮 4.0，下降 20%。'
                                       '需满足 0 < 橙色 < 红色（如 橙 10% / 红 20%：下降≥10% 橙色，≥20% 全屏红）。')
        else:
            self.o_pre.configure(text='ROI ≤')
            self.r_pre.configure(text='ROI ≤')
            self.o_unit.configure(text='')
            self.r_unit.configure(text='')
            self.hint_l.configure(text='例子：消耗 >20 元且 ROI ≤4 预警（橙 4 / 红 3）。'
                                       '需满足 0 < 红色 ≤ 橙色（ROI 越低越差）。')

    def save(self):
        s = str(self.mc_var.get()).strip()
        try:
            mc = float(s) if s else 0.0
        except ValueError:
            self.err_l.configure(text='⚠ 消耗前提必须是数字（0 或留空 = 不限制）')
            return
        if not math.isfinite(mc) or mc < 0:
            self.err_l.configure(text='⚠ 消耗前提不能小于 0')
            return
        try:
            o = float(str(self.o_var.get()).strip())
            r = float(str(self.r_var.get()).strip())
        except (TypeError, ValueError):
            self.err_l.configure(text='⚠ 橙色 / 红色阈值必须是数字')
            return
        if not (math.isfinite(o) and math.isfinite(r)):
            self.err_l.configure(text='⚠ 橙色 / 红色阈值必须是数字')
            return
        kind = self.kind_var.get() or 'value'
        if kind == 'drop':
            if not (0 < o < r <= 1000):
                self.err_l.configure(text='⚠ 按「比上一轮下降」需满足：0 < 橙色 < 红色 ≤ 1000（单位 %）')
                return
        else:
            if not (0 < r <= o):
                self.err_l.configure(text='⚠ 按「ROI 低于阈值」需满足：0 < 红色 ≤ 橙色')
                return
        rid = (self.orig or {}).get('id') or ''
        rule = normalize_roi_rule({'id': rid, 'enabled': bool(self.en_var.get()), 'min_cost': mc,
                                   'kind': kind, 'orange': o, 'red': r})
        if rule is None:
            self.err_l.configure(text='⚠ 规则参数无效，请检查输入')
            return
        if not rule.get('id'):
            used = [x.get('id') for x in (store.get('roi_rules') or []) if isinstance(x, dict)]
            rule['id'] = new_roi_rule_id(used)
        self.app.save_roi_rule(rule)
        self.destroy()


HELP_TEXT = (
    '【v1.16 追投助手（新版）与标签页绑定】\n'
    '· 直播间按浏览器标签页识别：卡片标题显示数字编号「直播间 #N」（改名后「名称 #N」）；标签页移动 / 增删时扩展自动上报布局，编号跟着实时改变。\n'
    '· 主页卡片「设置」→ 浏览器标签页绑定：按标签顺序列出全部千川标签页（#编号 + 标题 + 调控页 / 素材页 / 其他页），勾选即可绑定给本直播间（调控页、素材页都能绑定，一个标签页只属于一个直播间）；未绑定的标签页受保护：扩展不刷新、不采集、不改动。\n'
    '· 追投助手入口改为主页直播间卡片点击（标题或「追投助手 →」）：单页简化界面 —— 一键扫描绑定的调控页（追投页）计划（含计划内详细素材）、同步计划页面、自动扫描（监控页刷新后自动扫描并剔除已消失计划）；计划列表右键可「重建该计划 / 重建并暂停原计划 / 暂停该计划」，勾选后可批量重建 / 批量暂停。重建在绑定的素材页用原计划素材与参数自动提交创建新计划；暂停在绑定的调控页点击计划行内暂停按钮并确认；重建失败不会暂停原计划。\n'
    '\n'
    '【多直播间 / 个人资料 / 标签分组】\n'
    '· 按 Chrome 个人资料区分：多个 Chrome 个人资料（多开 Profile）各自登录一个直播间千川账号，\n'
    '  每个个人资料各装一次本扩展 —— 每个个人资料各自是独立直播间（各自的扩展身份不同，互不合并、互不混入）；\n'
    '· 按标签分组区分：同一个 Chrome 个人资料里也可以新建多个标签分组、分别登录不同的千川账号：\n'
    '  一个标签分组 = 一张独立监控卡片（扩展按标签分组名区分，分组里的页都算这个直播间；\n'
    '  不在任何分组里的页按户ID区分），同一个千川户放在不同分组也各算一个直播间，\n'
    '  各自显示余额、直播间、计划条数、任务与预警，互不混入（卡片户ID 后会标出所在分组名）；\n'
    '  请让每个标签分组里都保留一个「投放管理 → 调控」列表页。\n'
    '· 每个直播间（每个个人资料里的每个标签分组 / 每个千川账号）各自每 5 分钟上报一次（每轮先把监控页 F5 刷新一次再读取，保证数据准确），软件按直播间分别显示为独立的监控卡片；\n'
    '· 每一轮都只显示本轮新检测到的数据：某浏览器到下一轮时间还没上报（例如浏览器被关闭），\n'
    '  卡片会立刻清空上一轮的余额、计划条数、任务数和「直播中」状态，改为显示「离线 · 未检测到新数据」，\n'
    '  不会再沿用旧数据；重新打开浏览器并上报后自动恢复显示新数据。\n'
    '· 红色全屏预警时只调动命中任务所在的那个浏览器窗口，不会切错直播间。\n'
    '  多浏览器使用时，每个浏览器都要各加载一次本扩展（或点刷新图标更新到最新版）。\n\n'
    '【已保存账号：保存 / 删除 / 开始监控】\n'
    '· 所有添加过的账号（浏览器上报过的千川户）都会自动保存，关掉浏览器或重启软件后\n'
    '  仍然保留账号卡片；账号没有打开/没有监控时卡片右下角显示「▶ 开始监控」。\n'
    '· 点「▶ 开始监控」：自动打开（或激活）该账号上次监控的千川调控页（日期自动改今天），\n'
    '  浏览器在线时由扩展直接开标签并保持最大化；浏览器没开时自动用该账号自己的\n'
    '  Chrome 个人资料（多开 Profile）启动浏览器打开该页。\n'
    '· 监控账号栏右侧「⟳ 立即刷新」：手动刷新 —— 不等 5 分钟一次的自动采集，马上让各在线浏览器\n'
    '  的扩展先 F5 刷新监控页再采集上报（约 10~25 秒后更新；自动采集仍保持每 5 分钟一次，不受影响）。\n'
    '· 监控账号栏右侧「⟳ 自动更新扩展」：一键把每个绑定账号的浏览器扩展更新到最新版，并逐个核对结果：\n'
    '  成功的会在日志打 ✓、账号卡片底部显示「扩展 1.10.0」；若某个浏览器里还是旧版扩展\n'
    '  （旧版不认识自动重载指令，无法远程更新），软件会自动为它打开 chrome://extensions 扩展管理页，\n'
    '  只需点一下本扩展卡片上的刷新图标（↻）即升到最新（仅手动这一次），软件会自动识别并汇总；\n'
    '  升级完成后，以后所有浏览器都能一键自动更新。卡片底部显示橙字「待更新」表示该浏览器还没刷新到最新版。\n'
    '· 右上角连接状态：绿点 ● = 在线数，红点 ● = 掉线数（全部在线显示绿点「监控中」，\n'
    '  全部掉线显示红点「全部掉线」），在线 / 掉线用颜色和文字分开，一眼区分。\n'
    '· 直播间名只取当前千川户页面顶部绑定的那一个；一个浏览器只显示一个直播间，\n'
    '  不会把同浏览器里别的千川户 / 别的抖音号拼进来（旧扩展的串名会自动纠正）。\n'
    '· 点卡片右上角「删除」可选「删除（可恢复）」或「彻底删除（不可恢复）」：删除后即使它的浏览器还开着也会忽略上报；\n'
    '  「彻底删除」会把这个直播间的存档信息永久删掉（不留恢复记录），适合清理别人电脑带过来的存档。\n'
    '· 每张卡片下方有「暂停预警」「暂停监控」两个单独按钮：暂停预警只停该直播间的红/橙提醒\n'
    '  （仍继续监控采集）；暂停监控则该浏览器扩展停止采集上报、也不参与预警，点「恢复监控」恢复。\n'
    '· 卡片右侧单独显示该账号「控成本计划 X 条 · 放量计划 Y 条」：只统计追投计划（不统计主计划），\n'
    '  按调控表「追投方式」列区分（控成本追投 = 控成本计划，放量追投 = 放量计划），只数「调控中」的行；\n'
    '  监控时自动清空顶部「追投方式」筛选，保证两类计划同时显示。\n'
    '· 预警列表 / 全屏提醒 / 页面横幅上的计划名称前会标注【控成本】或【放量】。\n'
    '· 右上角「＋ 添加账号」：可一键打开千川后台去登录/打开新账号（进入调控页后自动保存），\n'
    '  也能查看并「恢复 / 彻底删除」已删除的账号，以及「⚠ 彻底删除全部存档」。\n'
    '· 顶部「🔍 一键识别」：扫描本机装了本扩展的 Chrome / Edge 个人资料，并请它们立刻扫描当前打开的\n'
    '  千川网页来区分直播间（一个个人资料 / 一个标签分组 = 一个直播间；没打开的个人资料先打开再扫）。\n\n'
    '· 直播间设置（监控卡片右上角「设置」）：① 绑定直播间网址 —— 保存后自动让该直播间的浏览器跳转到这个网址\n'
    '  （同网址标签直接切过去并置前，没有就新开；浏览器不在线按该账号资料启动），点「▶ 开始监控」时也优先打开它，把当次启动的网址自动绑定到这里\n'
    '  （可手填 / 清空）；保存后会弹出确认框说明绑定的网址、跳转指令与网页勾选结果；② 同一直播间的监控网页 —— 同一个或不同浏览器里打开的\n'
    '  相同直播间调控页都会列出来，按来源浏览器分组，标记「已标记调控监控页 / 候选」「标签 #号」「已勾选 / 未勾选」；点「跳转」或点网页标题\n'
    '  = 切到那个浏览器里那张网页并置前（不刷新、不改动）；③ 勾选监控网页 —— 扩展只刷新、采集、改动已勾选的网页（取消勾选后该网页不再 F5、\n'
    '  不自动切「今天 / 调控中」、不圈选、不采集）；同网址多开时可只勾其中几张；全部勾选或留空 = 不限制（默认刷新全部监控页）。\n'
    '· 追投助手（顶部「🛠 追投助手」；已把同事的「千川追投批量助手 v1.14.0」的功能集成到本软件内部）：\n'
    '  浏览器扩展只保留两套程序共用的页面引擎（没有悬浮面板 / 工作台网页 / 工具栏弹窗），界面与数据全部在软件里：\n'
    '  ① 计划监控：后台只读当前千川「追投任务 / 追投计划」列表页的消耗列（不切标签、不刷新网页；你切到别的网页 / 软件也照常采样），\n'
    '     每 5 分钟（300 秒）一轮，与原 5 分钟刷新调控页联动：先采样 → 采样完成后再刷新调控页；算每条计划流速（元/时）与峰速，\n'
    '     判定 停流 / 变慢 / 观察中 / 正常 / 预算跑完 / 已暂停 / 审核中 / 已结束，全部显示在软件内（点状态卡筛选）；\n'
    '     每次采样自动记录已消失的计划 → 判定为「已暂停·消失」，不再监控；重新出现则恢复监控；\n'
    '     采样时自动比对出价 / ROI / 预算变化记动作标注，也可手动「标注动作」并显示动作后有没有重新消耗；\n'
    '     异常可「重建并加入追投队列」、忽略 / 恢复、标记待删、导出 CSV；\n'
    '  ② 任务记录：采集当前千川任务列表（同一账户同名任务只记一次），逐行悬停素材列读素材ID，按素材ID勾选素材；\n'
    '  ③ 素材搜索：按素材ID反查任务（任一命中 / 交集）；④ 追投队列：控成本·ROI / 控成本·出价 / 放量，执行时自动勾素材、\n'
    '     点「追投」并填预算 / ROI / 出价 / 时长 / 任务名（绝不点提交，核对后自己提交）；⑤ 运行日志 / 设置（监控规则、任务名模板）；\n'
    '  所有数据保存在本软件 last_state.json（不再存浏览器扩展里），不上传任何服务器。\n'
    '【⚙ 设置（所有规则设置归类在这里：主界面「预警规则」卡片 → 右侧「⚙ 设置」按钮）】\n'
    '· 设置窗口左侧分 7 类：① 预算预警规则  ② 调控支付ROI规则  ③ 流速推荐重建  ④ 预警效果  ⑤ 音效设置  ⑥ 通用设置  ⑦ 版本与更新；\n'
    '  主界面「预警规则」卡片始终显示当前生效的全部规则摘要，改完立即生效。\n'
    '· 预算预警规则：每条规则可选「调控预算范围」：下限（大于 / 大于等于 / 不限制）～ 上限\n'
    '  （小于 / 小于等于 / 不限制），再选「监控方式」：按消耗占比（%）或按剩余预算（元），\n'
    '  并分别设置橙色（软件内）/ 红色（全屏）阈值。\n'
    '· 默认档位：预算<200：占比 ≥40%橙 / ≥50%红；预算>1000：剩余 <500橙 / <300红；\n'
    '  预算>2000：剩余 <800橙 / <500红（范围更窄，优先于 >1000 档）。\n'
    '· 默认规则（全部预算兜底）：未命中其他规则的任务按它判断（初始按占比 ≥50%橙 / ≥70%红，\n'
    '  当前阈值以「设置 → 预算预警规则」底部灰底那条默认规则为准）。\n'
    '  它就在「设置 → 预算预警规则」列表底部，同样可编辑（改范围 / 方式 / 阈值）或删除；\n'
    '  删除后未命中任何规则的任务不再预警，可点「恢复默认规则」找回。\n'
    '· 多条规则同时命中时，优先使用范围更窄的那条。\n'
    '· 在「设置 → 预算预警规则」点「＋ 新建规则」填表保存；列表里可查看 / 编辑 / 删除任意规则，\n'
    '  保存后立即按新规则重算全部直播间并通知扩展重新采集。\n'
    '· 剩余预算 = 调控预算 − 追投消耗。\n'
    '· 调控支付ROI 预警（独立规则，在「设置 → 调控支付ROI规则」里；可建多条，和预算档位规则分开）：\n'
    '  每条规则可设「消耗前提」（调控消耗 > X 元才判这条规则，0/留空=不限制）+ 两种预警条件之一：\n'
    '   ① 调控支付ROI 低于阈值：ROI ≤ 橙 / ≤ 红（需 0 < 红 ≤ 橙）；\n'
    '   ② 调控支付ROI 比上一轮下降：较上一轮（上一次上报）下降 ≥ 橙% / ≥ 红%（需 0 < 橙 < 红）；\n'
    '  任一规则达红色 → 全屏红框＋顶部提醒条；否则达橙色 → 软件内橙色。未命中即不预警。\n'
    '  它和预算档位规则各自独立、互不影响；ROI 取自「投放管理 → 调控」表的「调控支付ROI」列\n'
    '  （没这一列 / 单元格为「—」的任务不判 ROI；上一轮没有该任务数据时不判「下降」规则）。\n'
    '· 流速推荐重建（「设置 → 流速推荐重建」，多规则自定义 + 当天全天数据）：每轮采集把每条计划的（时间, 调控消耗）\n'
    '  记入当天全天数据（换天清零，重启软件仍保留当天记录）；流速（元/分钟）=（本轮调控消耗 − 上一轮调控消耗）÷ 间隔分钟。\n'
    '  每条规则可设：环比对比时间（最近 X 分钟流速 对比 之前 X 分钟流速）、已消耗金额前置条件（消耗 ≥ X 元才判，0=不限）、\n'
    '  最低基准流速（前一段均速 < X 元/分钟不判，0=不限）；触发条件三选一：① 环比下降 ≥ X% ② 环比下降 ≥ X 元/分钟\n'
    '  ③ 多轮每轮消耗金额过低（每 X 分钟为 1 轮，连续 N 轮每轮新增消耗 < Y 元）。\n'
    '  命中任一启用规则 → 预警列表显示「建议重建」：未命中橙/红的为紫底「建议重建 · 环比15分↓68%」；\n'
    '  同时命中橙/红的保持原底色，触发规则列以「建议重建·环比15分↓68% ｜ 原规则」开头；\n'
    '  「流速」列显示最近 5 分钟平均流速，顶部「推荐重建」统计 +1，运行日志也会提示。仅软件内推荐，不弹红/橙预警。\n'
    '· 预警效果（「设置 → 预警效果」）：红色预警可分别开关：全屏红色提醒（屏幕四周红晕，鼠标可穿透）、\n'
    '  软件弹窗提醒（顶部提醒条 + 命中清单 + 去改预算）、自动切到命中任务的浏览器（置前 + 定位调控页 + 圈选）；\n'
    '  橙色预警可开关「软件弹窗提醒」（顶部橙色提醒条；默认关闭，只在软件内列表橙底高亮）。软件内列表高亮始终保留。\n'
    '· 音效设置（「设置 → 音效设置」）：① 软件内按键点击音效（按钮点击时轻短滴声，可关）；② 红色 / 橙色预警提示音\n'
    '  （可分别开关）；音效可选「系统默认提示音」或自定义 .wav 文件（「选择 WAV…」/「试听」/「恢复默认」），点「应用」保存。\n'
    '· 通用设置（「设置 → 通用设置」）：重复提醒间隔（同一批红色任务一直没处理时，每隔多少分钟\n'
    '  重新提醒一次，最小 0.5 分钟；有新任务变红会立刻提醒）、暂停全部预警（只采集不提醒，\n'
    '  单个直播间的暂停仍在卡片上单独设置）、预览预警（弹一次示例红色全屏看效果）。\n'
    '· 版本与更新（「设置 → 版本与更新」）：显示当前软件版本与配套扩展版本；每次启动软件约 2~3 秒后\n'
    '  自动检测 GitHub 仓库的最新 Release（后台进行，不卡界面；可在该页取消勾选「每次启动软件时自动检测」），\n'
    '  发现新版本时主界面「预警规则」标题旁会出现「⬆ 发现新版本」提示，并询问是否打开发布页；\n'
    '  也可点「立即检测更新」随时手动检测，有新版时可点「下载新版本」直接下载 zip 发布包。\n'
    '· 橙色预警仅软件内高亮；红色预警全屏红色光晕提醒，并自动把该直播间浏览器切到\n'
    '  监控的调控计划列表、保持最大化、圈选命中任务（列表最后一列显示触发规则）。\n'
    '· 加预算后（占比/余额回落到红线以下）：下一次上报（≤5 分钟）自动收起全屏提醒，\n'
    '  并清掉页面上的高亮圈选与顶部横幅，不会继续重复标记。\n\n'
    '【为什么「去改预算」没跳到千川窗口？】\n'
    '自动切换窗口/标签/圈选任务行依赖 Chrome 扩展；\n'
    '扩展未加载时只能把浏览器窗口置前，无法定位到具体标签。\n\n'
    '最简安装（一次性）：\n'
    '1. 双击本目录下的「1_先安装扩展.bat」，它会把扩展路径复制到剪贴板\n'
    '   并打开 chrome://extensions\n'
    '2. 右上角开启「开发者模式」\n'
    '3. 点「加载已解压的扩展程序」，在文件夹框 Ctrl+V 粘贴路径，回车\n'
    '4. 若之前已加载过旧版，直接点该扩展卡片上的「刷新」图标即可\n'
    '5. 刷新一次千川后台页面（不必重新登录），状态灯变「监控中」即生效\n\n'
    '之后：\n'
    '· 预警条每条命中任务旁都有「去改预算 →」，点它即可\n'
    '  自动切到该直播间浏览器里监控的调控计划列表标签、保持最大化并圈选该任务行；\n'
    '· 主面板选中行后点「去改预算 →」或双击行同样生效。'
)


def _scroll_area(parent, bg=SURFACE):
    """带竖向滚动条的 Canvas 区域：返回 (wrap, inner)，把子控件放进 inner 即可。"""
    wrap = tk.Frame(parent, bg=bg, highlightbackground=LINE, highlightthickness=1)
    cv = tk.Canvas(wrap, bg=bg, highlightthickness=0, bd=0)
    sb = ttk.Scrollbar(wrap, orient='vertical', command=cv.yview,
                       style='Q.Vertical.TScrollbar')
    inner = tk.Frame(cv, bg=bg)
    iid = cv.create_window((0, 0), window=inner, anchor='nw')
    cv.configure(yscrollcommand=sb.set)
    sb.pack(side='right', fill='y')
    cv.pack(side='left', fill='both', expand=True)
    inner.bind('<Configure>', lambda e: cv.configure(scrollregion=cv.bbox('all')))
    cv.bind('<Configure>', lambda e: cv.itemconfig(iid, width=e.width))
    cv.bind('<MouseWheel>', lambda e: cv.yview_scroll(int(-e.delta / 120), 'units'))
    return wrap, inner


class SettingsWindow(tk.Toplevel):
    """设置窗口：全部设置归类 —— 预算规则 / ROI 规则 / 流速推荐重建 / 预警效果 / 音效设置 / 通用设置 / 版本与更新。"""

    PAGES = (
        ('budget', '预算预警规则', '预算范围 · 占比 / 余额'),
        ('roi', '调控支付ROI规则', '消耗前提 · 阈值 / 降幅'),
        ('flow', '流速推荐重建', '多规则 · 当天全天数据'),
        ('alertfx', '预警效果', '全屏 · 弹窗 · 自动切换'),
        ('sound', '音效设置', '按键音 · 预警音自定义'),
        ('general', '通用设置', '提醒间隔 · 暂停 · 预览'),
        ('update', '版本与更新', '检测 GitHub 新版本'),
        ('about', '使用说明', '功能 · 操作 · 常见问题'),
    )

    def __init__(self, parent, app, page='budget'):
        super().__init__(parent)
        self.app = app
        self.title('设置')
        apply_icon(self)
        self.configure(bg=BG)
        self.transient(parent)
        self.minsize(880, 600)
        self._pages = {}
        self._nav = {}
        self._cur = None
        self._build()
        self.show_page(page)
        self.update_idletasks()
        w = max(960, min(self.winfo_reqwidth(), 1080))
        h = max(760, min(self.winfo_reqheight(), 820))
        _center_popup(self, parent, w, h)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.bind('<Escape>', lambda e: self.close())

    def _build(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill='x', padx=22, pady=(18, 12))
        tk.Label(head, text='设置', font=(F_UI, 16, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        tk.Label(head, text='预警规则 · 预警效果 · 音效 · 版本更新 都归类在这里',
                 font=(F_UI, 9), fg=MUTED, bg=BG).pack(side='left', padx=(12, 0), pady=(6, 0))
        Btn(head, '完成', self.close, width=5).pack(side='right')

        body = tk.Frame(self, bg=BG)
        body.pack(fill='both', expand=True, padx=22, pady=(0, 18))

        nav = tk.Frame(body, bg=BG, width=200)
        nav.pack(side='left', fill='y')
        nav.pack_propagate(False)
        for key, title, sub in self.PAGES:
            box = tk.Frame(nav, bg=BG, cursor='hand2')
            box.pack(fill='x', pady=(0, 6))
            bar = tk.Frame(box, bg=BG, width=3)
            bar.pack(side='left', fill='y')
            inner = tk.Frame(box, bg=BG)
            inner.pack(side='left', fill='x', expand=True, padx=(10, 0), pady=6)
            t1 = tk.Label(inner, text=title, font=(F_UI, 10, 'bold'), fg=MUTED, bg=BG, anchor='w')
            t1.pack(anchor='w')
            t2 = tk.Label(inner, text=sub, font=(F_UI, 8), fg=DIM, bg=BG, anchor='w')
            t2.pack(anchor='w')
            for wdg in (box, inner, t1, t2):
                wdg.configure(cursor='hand2')
                wdg.bind('<Button-1>', lambda e, k=key: self.show_page(k))
            self._nav[key] = {'box': box, 'bar': bar, 'inner': inner, 't1': t1, 't2': t2}

        self.panel = tk.Frame(body, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        self.panel.pack(side='left', fill='both', expand=True, padx=(14, 0))

    def show_page(self, key):
        keys = [k for k, _t, _s in self.PAGES]
        if key not in keys:
            key = 'budget'
        for k, n in self._nav.items():
            on = (k == key)
            bg = SURFACE if on else BG
            for wdg in (n['box'], n['bar'], n['inner'], n['t1'], n['t2']):
                wdg.configure(bg=bg)
            n['t1'].configure(fg=(TEXT if on else MUTED))
            n['t2'].configure(fg=(MUTED if on else DIM))
        for k, pg in self._pages.items():
            if k != key:
                pg.pack_forget()
        if key not in self._pages:
            cls = {'budget': BudgetRulesPage, 'roi': RoiRulesPage, 'flow': FlowRulesPage,
                   'alertfx': AlertFxPage, 'sound': SoundPage,
                   'general': GeneralSettingsPage, 'update': UpdatePage,
                   'about': AboutPage}[key]
            self._pages[key] = cls(self.panel, self.app, self)
        pg = self._pages[key]
        pg.pack(fill='both', expand=True)
        self._cur = key
        try:
            pg.on_show()
        except Exception:
            write_crash_log('settings.show_page(%s):\n%s' % (key, traceback.format_exc()))

    def refresh(self, key=None):
        """刷新当前（或指定）页面内容；主界面规则变化 / 更新检测完成后回调。"""
        keys = [key] if key else list(self._pages.keys())
        for k in keys:
            pg = self._pages.get(k)
            if pg is not None:
                try:
                    pg.on_show()
                except Exception:
                    write_crash_log('settings.refresh(%s):\n%s' % (k, traceback.format_exc()))

    def close(self):
        try:
            if getattr(self.app, 'settings_win', None) is self:
                self.app.settings_win = None
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass




class AboutPage(tk.Frame):
    """设置 → 使用说明：软件全部说明 / 关于 / 安装与操作 / 追投助手说明都集中在这里。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        head = tk.Frame(self, bg=SURFACE)
        head.pack(fill='x', padx=20, pady=(16, 4))
        tk.Label(head, text='使用说明', font=(F_UI, 14, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        tk.Label(head, text='功能、安装、扩展更新、追投助手、常见问题都集中在这里（其他页面只保留操作与状态）',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE, justify='left', wraplength=760).pack(anchor='w', pady=(3, 0))
        box = tk.Frame(self, bg=SURFACE)
        box.pack(fill='both', expand=True, padx=20, pady=(8, 12))
        tip = tk.Frame(box, bg=BRAND_SOFT)
        tip.pack(fill='x', pady=(0, 8))
        tk.Label(tip, text='提示：左侧选择其他分类即可修改规则 / 音效 / 版本；本页只读，可滚动查看或复制。',
                 font=(F_UI, 8), fg=BRAND_D, bg=BRAND_SOFT).pack(anchor='w', padx=10, pady=6)
        wrap = tk.Frame(box, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        wrap.pack(fill='both', expand=True)
        txt = tk.Text(wrap, font=(F_UI, 9), bg='#FBFEFC', fg=TEXT, relief='flat', bd=0,
                      highlightthickness=0, wrap='word', padx=14, pady=10,
                      spacing1=2, spacing3=2, insertbackground=TEXT, cursor='arrow')
        sb = ttk.Scrollbar(wrap, orient='vertical', command=txt.yview, style='Q.Vertical.TScrollbar')
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        txt.pack(side='left', fill='both', expand=True)
        self.txt = txt
        self.on_show()

    def on_show(self):
        try:
            body = HELP_TEXT
            extra = getattr(getattr(self.app, 'asst', None), 'HELP_TEXT', None) if False else None
            try:
                body = body + '\n\n' + str(getattr(__import__('assistant_app'), 'HELP_TEXT', '') or '')
            except Exception:
                pass
            self.txt.configure(state='normal')
            self.txt.delete('1.0', 'end')
            self.txt.insert('1.0', body)
            self.txt.configure(state='disabled')
        except Exception:
            pass


class BudgetRulesPage(tk.Frame):
    """设置 → 预算预警规则：查看 / 新建 / 编辑 / 删除全部预算档位规则（含默认规则）。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        head = tk.Frame(self, bg=SURFACE)
        head.pack(fill='x', padx=20, pady=(16, 4))
        # 先把右侧按钮占住位置，左侧标题文字再用剩余宽度，避免按钮被长文字挤出边界
        Btn(head, '＋ 新建规则', self.add_rule, primary=True, width=9).pack(side='right')
        htxt = tk.Frame(head, bg=SURFACE)
        htxt.pack(side='left', fill='x', expand=True)
        tk.Label(htxt, text='预算预警规则', font=(F_UI, 14, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        tk.Label(htxt, text='按调控预算范围匹配；多条命中取范围更窄的；默认规则兜底（可编辑 / 删除 / 恢复）',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE, justify='left',
                 wraplength=600).pack(anchor='w', pady=(3, 0))

        self.wrap, self.inner = _scroll_area(self)
        self.wrap.pack(fill='both', expand=True, padx=20, pady=(8, 8))
        tk.Label(self, text='修改后立即生效并记住 · 默认规则也可编辑 / 删除或恢复',
                 font=(F_UI, 9), fg=DIM, bg=SURFACE).pack(anchor='w', padx=20, pady=(0, 12))
        self.render()

    def on_show(self):
        self.render()

    def render(self):
        for ch in self.inner.winfo_children():
            ch.destroy()
        with lock:
            rules = [dict(r) for r in (store.get('rules') or [])]
        base = next((r for r in rules if r.get('id') == BASE_RULE_ID), None)
        normal = [r for r in rules if r.get('id') != BASE_RULE_ID]
        if not normal:
            txt = ('还没有预算档位规则 —— 点右上角「＋ 新建规则」添加。\n' +
                   ('未命中规则的任务按下方默认规则判断。' if base else
                    '当前没有任何规则：所有任务都不会发送预警。'))
            tk.Label(self.inner, text=txt, font=(F_UI, 10), fg=MUTED, bg=SURFACE,
                     justify='left', padx=16, pady=20).pack(anchor='w')
        for i, rule in enumerate(normal):
            box = tk.Frame(self.inner, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
            box.pack(fill='x', padx=14, pady=(14 if i == 0 else 0, 10))
            # 先放右侧按钮（按自身需求宽度占位），左侧文字再占用剩余宽度并自动换行，避免按钮被挤裁
            btns = tk.Frame(box, bg=SURFACE)
            btns.pack(side='right', padx=12, pady=10)
            _mini_btn(btns, '编辑', lambda rl=rule: self.edit_rule(rl)).pack(side='left', padx=(0, 8))
            _mini_btn(btns, '删除', lambda rl=rule: self.delete_rule(rl), danger=True).pack(side='left')
            left = tk.Frame(box, bg=SURFACE)
            left.pack(side='left', fill='x', expand=True, padx=14, pady=10)
            title, detail = rule_detail(rule)
            tk.Label(left, text='规则 %d　·　%s' % (i + 1, title), font=(F_UI, 10, 'bold'),
                     fg=TEXT, bg=SURFACE).pack(anchor='w')
            tk.Label(left, text=detail, font=(F_UI, 9), fg=MUTED, bg=SURFACE,
                     anchor='w', justify='left', wraplength=500).pack(anchor='w', pady=(4, 0))
        # 默认规则（未命中其他规则时兜底）：同样可编辑 / 删除 / 删除后恢复
        fb = tk.Frame(self.inner, bg='#F8F9FB', highlightbackground=LINE, highlightthickness=1)
        fb.pack(fill='x', padx=14, pady=(0 if normal else 14, 14))
        if base is not None:
            btns = tk.Frame(fb, bg='#F8F9FB')
            btns.pack(side='right', padx=12, pady=10)
            _mini_btn(btns, '编辑', lambda rl=base: self.edit_rule(rl)).pack(side='left', padx=(0, 8))
            _mini_btn(btns, '删除', lambda rl=base: self.delete_rule(rl), danger=True).pack(side='left')
            fbl = tk.Frame(fb, bg='#F8F9FB')
            fbl.pack(side='left', fill='x', expand=True, padx=14, pady=10)
            rng = rule_range_label(base)
            head = '默认规则（未命中其他规则时）'
            if rng != '全部预算':
                head += '　·　' + rng
            tk.Label(fbl, text=head, font=(F_UI, 10, 'bold'), fg=TEXT,
                     bg='#F8F9FB').pack(anchor='w')
            _title, detail = rule_detail(base)
            tk.Label(fbl, text=detail, font=(F_UI, 9), fg=MUTED, bg='#F8F9FB',
                     anchor='w', justify='left', wraplength=490).pack(anchor='w', pady=(4, 0))
        else:
            fbl = tk.Frame(fb, bg='#F8F9FB')
            fbl.pack(side='left', fill='x', expand=True, padx=14, pady=10)
            tk.Label(fbl, text='默认规则已删除', font=(F_UI, 10, 'bold'), fg=TEXT,
                     bg='#F8F9FB').pack(anchor='w')
            tk.Label(fbl, text='未命中任何规则的任务不再发送预警；点右侧「恢复默认规则」可重新添加。',
                     font=(F_UI, 9), fg=MUTED, bg='#F8F9FB', anchor='w', justify='left',
                     wraplength=460).pack(anchor='w', pady=(4, 0))
            btns = tk.Frame(fb, bg='#F8F9FB')
            btns.pack(side='right', padx=12, pady=10)
            _mini_btn(btns, '恢复默认规则', self.restore_default_rule).pack(side='left')

    def add_rule(self):
        dlg = RuleEditWindow(self, self.app, None)
        self.wait_window(dlg)
        if not dlg.result:
            return
        with lock:
            rs = store.get('rules')
            used = set(r.get('id') for r in (rs or []))
            rl = dict(dlg.result)
            if not rl.get('id') or rl['id'] in used:
                rl['id'] = new_rule_id(used)
            idx = next((i for i, x in enumerate(rs or []) if x.get('id') == BASE_RULE_ID),
                       len(rs or []))
            rs.insert(idx, rl)
        self.app.apply_rules_change('新建规则')
        self.render()

    def restore_default_rule(self):
        with lock:
            if get_base_rule() is not None:
                return
            store['rules'].append(new_base_rule())
        self.app.apply_rules_change('恢复默认规则')
        self.render()

    def edit_rule(self, rule):
        dlg = RuleEditWindow(self, self.app, rule)
        self.wait_window(dlg)
        if not dlg.result:
            return
        with lock:
            for i, rl in enumerate(store.get('rules') or []):
                if rl.get('id') == rule.get('id'):
                    store['rules'][i] = dict(dlg.result)
                    break
        self.app.apply_rules_change('编辑规则')
        self.render()

    def delete_rule(self, rule):
        top = self.winfo_toplevel()
        is_base = rule.get('id') == BASE_RULE_ID
        if is_base:
            _title, detail = rule_detail(rule)
            ok = messagebox.askyesno(
                '删除默认规则',
                '确定删除默认规则？\n\n%s\n\n删除后，未命中其他规则的任务将不再发送预警；'
                '之后可在「设置 → 预算预警规则」底部点「恢复默认规则」找回。' % detail, parent=top)
        else:
            title, detail = rule_detail(rule)
            ok = messagebox.askyesno(
                '删除规则',
                '确定删除这条规则？\n\n%s\n%s\n\n删除后，落在该范围的任务将改按其他规则 / 默认规则判断。'
                % (title, detail), parent=top)
        if not ok:
            return
        with lock:
            store['rules'] = [rl for rl in (store.get('rules') or [])
                              if rl.get('id') != rule.get('id')]
        self.app.apply_rules_change('删除默认规则' if is_base else '删除规则')
        self.render()


class RoiRulesPage(tk.Frame):
    """设置 → 调控支付ROI规则：查看 / 新建 / 编辑 / 删除 / 启停。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        head = tk.Frame(self, bg=SURFACE)
        head.pack(fill='x', padx=20, pady=(16, 4))
        Btn(head, '＋ 新建 ROI 规则', self.add_rule, primary=True, width=12).pack(side='right')
        htxt = tk.Frame(head, bg=SURFACE)
        htxt.pack(side='left', fill='x', expand=True)
        tk.Label(htxt, text='调控支付ROI 预警规则', font=(F_UI, 14, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        tk.Label(htxt, text='独立于预算档位规则；每条可设消耗前提 + ROI 阈值 / 比上一轮下降',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE, justify='left',
                 wraplength=560).pack(anchor='w', pady=(3, 0))

        tk.Label(self, justify='left', wraplength=660, font=(F_UI, 9), fg=MUTED, bg=SURFACE,
                 text='每条规则可设：消耗前提（调控消耗 > X 才判）、预警条件（调控支付ROI 低于阈值 / 比上一轮下降 ≥ X%）、橙/红阈值。\n'
                      '命中后和预算预警同一套提醒（橙色＝软件内；红色＝全屏红框＋顶部提醒条）；两边互不影响。'
                 ).pack(anchor='w', padx=20, pady=(6, 6))

        self.wrap, self.inner = _scroll_area(self)
        self.wrap.pack(fill='both', expand=True, padx=20, pady=(4, 14))
        self.render()

    def on_show(self):
        self.render()

    def render(self):
        for w in self.inner.winfo_children():
            w.destroy()
        with lock:
            rules = [dict(x) for x in (store.get('roi_rules') or []) if isinstance(x, dict)]
        if not rules:
            tk.Label(self.inner, justify='left',
                     text='还没有 ROI 规则 —— 点右上角「＋ 新建 ROI 规则」添加\n'
                          '（例如：消耗 >20 且 ROI ≤4 橙 / ≤3 红；或 ROI 比上一轮下降 ≥10% 橙 / ≥20% 红）。',
                     font=(F_UI, 10), fg=DIM, bg=SURFACE, padx=14, pady=18).pack(anchor='w')
            return
        for rr in rules:
            en = bool(rr.get('enabled', True))
            box = tk.Frame(self.inner, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
            box.pack(fill='x', padx=14, pady=(10, 0))
            btns = tk.Frame(box, bg=SURFACE)
            btns.pack(side='right', padx=12, pady=10)
            _mini_btn(btns, '编辑', lambda r=rr: self.on_edit(r)).pack(side='left', padx=(0, 8))
            _mini_btn(btns, ('停用' if en else '启用'), lambda r=rr: self.on_toggle(r)).pack(side='left', padx=(0, 8))
            _mini_btn(btns, '删除', lambda r=rr: self.on_delete(r), danger=True).pack(side='left')
            left = tk.Frame(box, bg=SURFACE)
            left.pack(side='left', fill='x', expand=True, padx=14, pady=10)
            tk.Label(left, text=('● ' if en else '○ ') + roi_rule_desc(rr),
                     font=(F_UI, 10, 'bold' if en else 'normal'),
                     fg=(TEXT if en else DIM), bg=SURFACE, anchor='w',
                     justify='left', wraplength=440).pack(anchor='w')
        tk.Frame(self.inner, bg=SURFACE, height=12).pack()

    def add_rule(self):
        RoiRuleEditWindow(self, self.app, None)

    def on_edit(self, rr):
        RoiRuleEditWindow(self, self.app, rr)

    def on_delete(self, rr):
        if messagebox.askokcancel('删除 ROI 规则', '删除这条 ROI 规则？\n%s' % roi_rule_desc(rr),
                                  parent=self.winfo_toplevel()):
            self.app.delete_roi_rule(rr.get('id'))

    def on_toggle(self, rr):
        self.app.toggle_roi_rule(rr.get('id'))


class FlowRulesPage(tk.Frame):
    """设置 → 流速推荐重建：多规则自定义（新建 / 编辑 / 删除 / 启停）+ 当天全天数据统计。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        head = tk.Frame(self, bg=SURFACE)
        head.pack(fill='x', padx=20, pady=(16, 4))
        Btn(head, '＋ 新建流速规则', self.add_rule, primary=True, width=11).pack(side='right')
        htxt = tk.Frame(head, bg=SURFACE)
        htxt.pack(side='left', fill='x', expand=True)
        tk.Label(htxt, text='流速推荐重建（多规则）', font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w')
        tk.Label(htxt, text='每轮采集把每条计划的（时间, 调控消耗）记入当天全天数据；每条规则独立判断，命中任一规则 → 预警列表显示「建议重建」',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE, justify='left',
                 wraplength=560).pack(anchor='w', pady=(3, 0))

        self.wrap, self.inner = _scroll_area(self)
        self.wrap.pack(fill='both', expand=True, padx=20, pady=(8, 6))
        self.stat_lbl = tk.Label(self, text='', font=(F_UI, 9), fg=MUTED, bg=SURFACE, anchor='w')
        self.stat_lbl.pack(anchor='w', padx=20, pady=(0, 2))
        tk.Label(self, text='说明：流速 =（本轮调控消耗 − 上一轮调控消耗）÷ 间隔分钟（元/分钟）；「环比对比时间」= 最近 X 分钟的流速 对比 之前 X 分钟的流速；'
                            '「多轮消耗过低」= 连续 N 个 X 分钟窗口每轮新增消耗都低于阈值。当天数据换天清零，重启软件仍保留当天记录。',
                 font=(F_UI, 8), fg=DIM, bg=SURFACE, justify='left', wraplength=720,
                 anchor='w').pack(anchor='w', padx=20, pady=(0, 12))
        self.render()

    def on_show(self):
        self.render()

    def render(self):
        for ch in self.inner.winfo_children():
            ch.destroy()
        with lock:
            rules = [dict(r) for r in (store.get('flow_rules') or [])]
            n_tasks, n_pts, last_ts = 0, 0, 0.0
            for _m in (store.get('monitors') or {}).values():
                sm = (flow_day_roll(_m.get('flow_day'), time.time()).get('samples') or {})
                for _k, _pts in sm.items():
                    if not _pts:
                        continue
                    n_tasks += 1
                    n_pts += len(_pts)
                    try:
                        last_ts = max(last_ts, float(_pts[-1][0]))
                    except Exception:
                        pass
        if last_ts:
            self.stat_lbl.configure(text='当天数据：%s · 已记录 %d 条计划 / %d 个采样点 · 最新采样 %s'
                                         % (datetime.fromtimestamp(last_ts).strftime('%Y-%m-%d'), n_tasks, n_pts,
                                            datetime.fromtimestamp(last_ts).strftime('%H:%M:%S')))
        else:
            self.stat_lbl.configure(text='当天数据：暂无采样（等下一轮上报后自动记录）')
        if not rules:
            tk.Label(self.inner, text='还没有流速规则 —— 点右上角「＋ 新建流速规则」添加（例如：环比 15 分钟流速下降 ≥ 40% → 推荐重建）。\n'
                                     '当前没有任何流速规则：不会推荐重建。',
                     font=(F_UI, 10), fg=DIM, bg=SURFACE, justify='left', padx=14, pady=18).pack(anchor='w')
            return
        for i, rr in enumerate(rules):
            en = bool(rr.get('enabled', True))
            box = tk.Frame(self.inner, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
            box.pack(fill='x', padx=14, pady=(12 if i == 0 else 0, 10))
            btns = tk.Frame(box, bg=SURFACE)
            btns.pack(side='right', padx=12, pady=10)
            _mini_btn(btns, '编辑', lambda r=rr: self.on_edit(r)).pack(side='left', padx=(0, 8))
            _mini_btn(btns, ('停用' if en else '启用'), lambda r=rr: self.on_toggle(r)).pack(side='left', padx=(0, 8))
            _mini_btn(btns, '删除', lambda r=rr: self.on_delete(r), danger=True).pack(side='left')
            left = tk.Frame(box, bg=SURFACE)
            left.pack(side='left', fill='x', expand=True, padx=14, pady=10)
            tk.Label(left, text=('● 规则 %d　·　%s' % (i + 1, '启用' if en else '停用')),
                     font=(F_UI, 10, 'bold'), fg=(TEXT if en else MUTED), bg=SURFACE).pack(anchor='w')
            tk.Label(left, text=flow_rule_desc(rr), font=(F_UI, 9), fg=(TEXT if en else DIM),
                     bg=SURFACE, anchor='w', justify='left',
                     wraplength=480).pack(anchor='w', pady=(4, 0))

    def add_rule(self):
        FlowRuleEditWindow(self, self.app, None)

    def on_edit(self, rr):
        FlowRuleEditWindow(self, self.app, rr)

    def on_delete(self, rr):
        if messagebox.askokcancel('删除流速规则', '删除这条流速规则？\n%s' % flow_rule_desc(rr),
                                  parent=self.winfo_toplevel()):
            self.app.delete_flow_rule(rr.get('id'))

    def on_toggle(self, rr):
        self.app.toggle_flow_rule(rr.get('id'))


class FlowRuleEditWindow(tk.Toplevel):
    """新建 / 编辑一条流速推荐重建规则：环比对比时间 / 已消耗金额前置条件 / 最低基准流速 / 触发条件。"""

    def __init__(self, parent, app, rule=None):
        super().__init__(parent)
        self.app = app
        self.orig = dict(rule) if rule else None
        self.result = None
        self.title('编辑流速规则' if rule else '新建流速规则')
        apply_icon(self)
        self.configure(bg=SURFACE)
        self.resizable(False, False)
        self.transient(parent)
        self._build()
        self.update_idletasks()
        w = max(660, self.winfo_reqwidth())
        h = max(430, self.winfo_reqheight())
        _center_popup(self, parent, w, h)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.protocol('WM_DELETE_WINDOW', self.destroy)
        self.bind('<Escape>', lambda e: self.destroy())

    def _build(self):
        wrap = tk.Frame(self, bg=SURFACE)
        wrap.pack(fill='both', expand=True, padx=26, pady=(18, 8))
        tk.Label(wrap, text=self.title(), font=(F_UI, 14, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        tk.Label(wrap, text='当下面条件满足时，该计划会在主界面预警列表显示「建议重建」。',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(3, 12))

        f1 = tk.Frame(wrap, bg=SURFACE)
        f1.pack(fill='x')
        tk.Label(f1, text='环比对比时间', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w', pady=(0, 6))
        r1 = tk.Frame(f1, bg=SURFACE)
        r1.pack(fill='x')
        self.win_pre = tk.Label(r1, text='最近', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.win_pre.pack(side='left')
        self.win_var = tk.StringVar()
        tk.Entry(r1, textvariable=self.win_var, width=6, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE, highlightthickness=1, bd=0,
                 justify='center').pack(side='left', padx=6, ipady=4)
        self.win_post = tk.Label(r1, text='', font=(F_UI, 9), fg=MUTED, bg=SURFACE)
        self.win_post.pack(side='left')

        f2 = tk.Frame(wrap, bg=SURFACE)
        f2.pack(fill='x', pady=(12, 0))
        tk.Label(f2, text='前置条件', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w', pady=(0, 6))
        r2 = tk.Frame(f2, bg=SURFACE)
        r2.pack(fill='x')
        tk.Label(r2, text='该计划已消耗金额（调控消耗）≥', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')
        self.mc_var = tk.StringVar()
        tk.Entry(r2, textvariable=self.mc_var, width=8, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE, highlightthickness=1, bd=0,
                 justify='center').pack(side='left', padx=6, ipady=4)
        tk.Label(r2, text='元 才判（0 = 不限制）', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')
        r2b = tk.Frame(f2, bg=SURFACE)
        r2b.pack(fill='x', pady=(8, 0))
        self.mv_pre = tk.Label(r2b, text='前一段流速基准 ≥', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.mv_pre.pack(side='left')
        self.mv_var = tk.StringVar()
        self.mv_entry = tk.Entry(r2b, textvariable=self.mv_var, width=6, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                                 insertbackground=TEXT, relief='flat', highlightbackground=LINE,
                                 highlightthickness=1, bd=0, justify='center')
        self.mv_entry.pack(side='left', padx=6, ipady=4)
        self.mv_post = tk.Label(r2b, text='', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.mv_post.pack(side='left')

        f3 = tk.Frame(wrap, bg=SURFACE)
        f3.pack(fill='x', pady=(12, 0))
        tk.Label(f3, text='触发条件（命中任一启用规则即推荐重建）', font=(F_UI, 10, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', pady=(0, 6))
        self.kind_var = tk.StringVar(value='pct')
        krow = tk.Frame(f3, bg=SURFACE)
        krow.pack(fill='x')
        for txt, val in (('环比下降比例（%）', 'pct'), ('环比下降金额（元/分钟）', 'amt'),
                         ('多轮每轮消耗金额过低（元）', 'low')):
            tk.Radiobutton(krow, text=txt, variable=self.kind_var, value=val, command=self._sync_kind,
                           font=(F_UI, 10), fg=TEXT, bg=SURFACE, activebackground=SURFACE,
                           activeforeground=TEXT, selectcolor=SURFACE, highlightthickness=0,
                           bd=0, padx=0, pady=3).pack(side='left', padx=(0, 14))
        trow = tk.Frame(f3, bg=SURFACE)
        trow.pack(fill='x', pady=(6, 0))
        self.val_pre = tk.Label(trow, text='下降 ≥', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.val_pre.pack(side='left')
        self.val_var = tk.StringVar(value='40')
        tk.Entry(trow, textvariable=self.val_var, width=7, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE, highlightthickness=1, bd=0,
                 justify='center').pack(side='left', padx=6, ipady=4)
        self.val_post = tk.Label(trow, text='%', font=(F_UI, 10), fg=TEXT, bg=SURFACE)
        self.val_post.pack(side='left')
        self.rnd_row = tk.Frame(f3, bg=SURFACE)
        tk.Label(self.rnd_row, text='连续', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')
        self.rnd_var = tk.StringVar(value='3')
        tk.Entry(self.rnd_row, textvariable=self.rnd_var, width=5, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE, highlightthickness=1, bd=0,
                 justify='center').pack(side='left', padx=6, ipady=4)
        tk.Label(self.rnd_row, text='轮都低于这个金额', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')

        self.hint_l = tk.Label(wrap, text='', font=(F_UI, 8), fg=MUTED, bg=SURFACE, justify='left',
                               wraplength=580)
        self.hint_l.pack(anchor='w', pady=(10, 0))

        self.en_var = tk.BooleanVar(value=True)
        tk.Checkbutton(wrap, text='启用这条流速规则', variable=self.en_var, font=(F_UI, 10),
                       fg=TEXT, bg=SURFACE, activebackground=SURFACE, selectcolor=SURFACE,
                       highlightthickness=0, bd=0).pack(anchor='w', pady=(10, 0))

        self.err_l = tk.Label(wrap, text='', font=(F_UI, 9), fg=ACCENT_D, bg=SURFACE, anchor='w')
        self.err_l.pack(fill='x', pady=(4, 0))

        brow = tk.Frame(self, bg=SURFACE)
        brow.pack(fill='x', padx=26, pady=(0, 16))
        _mini_btn(brow, '取消', self.destroy).pack(side='right')
        _mini_btn(brow, '保存规则', self.save, primary=True).pack(side='right', padx=(0, 10))

        if self.orig:
            rl = self.orig
            self.win_var.set('%g' % float(rl.get('win_min') or 15))
            self.mc_var.set('%g' % float(rl.get('min_cost') or 0))
            self.mv_var.set('%g' % float(rl.get('min_v') or 0))
            self.kind_var.set(str(rl.get('kind') or 'pct'))
            self.val_var.set('%g' % float(rl.get('value') or 40))
            self.rnd_var.set('%d' % int(rl.get('rounds') or 3))
            self.en_var.set(bool(rl.get('enabled', True)))
        else:
            self.win_var.set('15')
            self.mc_var.set('0')
            self.mv_var.set('0.5')
            self.kind_var.set('pct')
            self.val_var.set('40')
            self.rnd_var.set('3')
        self._sync_kind(first=True)

    def _sync_kind(self, first=False):
        k = self.kind_var.get()
        try:
            cur = float(str(self.val_var.get()).strip())
        except (TypeError, ValueError):
            cur = None
        if k == 'low':
            self.win_pre.configure(text='每轮时长：')
            self.win_post.configure(text='分钟 为 1 轮（多轮数据检测：看最近连续几轮每轮新增消耗）')
            self.mv_pre.configure(text='（消耗过低规则不使用基准流速）')
            self.mv_entry.configure(state='disabled', bg='#EEF1F4', fg=DIM)
            self.mv_post.configure(text='')
            self.val_pre.configure(text='每轮新增消耗 <')
            self.val_post.configure(text='元')
            if cur in (None, 40.0, 0.5):
                self.val_var.set('10')
            self.rnd_row.pack(anchor='w', pady=(8, 0))
            self.hint_l.configure(text='例子：每轮 5 分钟、连续 3 轮、每轮新增消耗 < 10 元 → 计划几乎不消耗 / 跑不动 → 推荐重建。')
        else:
            self.win_pre.configure(text='最近')
            self.win_post.configure(text='分钟（最近 X 分钟的流速 对比 之前 X 分钟的流速）')
            self.mv_pre.configure(text='前一段流速基准 ≥')
            self.mv_entry.configure(state='normal', bg=SURFACE2, fg=TEXT)
            self.mv_post.configure(text='元/分钟 才判（0 = 不限制；过滤小额噪音）')
            self.rnd_row.pack_forget()
            if k == 'amt':
                self.val_pre.configure(text='流速下降 ≥')
                self.val_post.configure(text='元/分钟')
                if cur in (None, 40.0):
                    self.val_var.set('0.5')
                self.hint_l.configure(text='例子：最近 15 分钟流速 比 之前 15 分钟 下降 ≥ 0.5 元/分钟 → 推荐重建。')
            else:
                self.val_pre.configure(text='下降 ≥')
                self.val_post.configure(text='%')
                if cur in (None, 0.5, 10.0):
                    self.val_var.set('40')
                self.hint_l.configure(text='例子：最近 15 分钟流速 比 之前 15 分钟 下降 ≥ 40% → 推荐重建。')

    def save(self):
        try:
            win = float(str(self.win_var.get()).strip())
        except (TypeError, ValueError):
            self.err_l.configure(text='⚠ 环比对比时间必须是数字（分钟）')
            return
        try:
            mc = float(str(self.mc_var.get()).strip() or '0')
            mv = 0.0 if self.kind_var.get() == 'low' else float(str(self.mv_var.get()).strip() or '0')
            val = float(str(self.val_var.get()).strip())
        except (TypeError, ValueError):
            self.err_l.configure(text='⚠ 金额 / 流速 / 阈值 必须是数字')
            return
        kind = self.kind_var.get() or 'pct'
        try:
            rnd = int(float(str(self.rnd_var.get()).strip() or '3'))
        except (TypeError, ValueError):
            self.err_l.configure(text='⚠ 连续轮数必须是数字')
            return
        rid = (self.orig or {}).get('id') or ''
        rule = normalize_flow_rule({'id': rid, 'enabled': bool(self.en_var.get()), 'win_min': win,
                                    'min_cost': mc, 'min_v': mv, 'kind': kind, 'value': val, 'rounds': rnd})
        if rule is None:
            self.err_l.configure(text='⚠ 参数无效：时间 1~720 分钟；比例 1~100；金额/过低阈值 > 0；轮数 2~30；前置金额≥0')
            return
        if not rule.get('id'):
            used = [x.get('id') for x in (store.get('flow_rules') or []) if isinstance(x, dict)]
            rule['id'] = new_flow_rule_id(used)
        self.app.save_flow_rule(rule)
        self.destroy()


class AlertFxPage(tk.Frame):
    """设置 → 预警效果：红色 / 橙色预警分别可开关多种提醒方式。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        tk.Label(self, text='预警效果', font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', padx=20, pady=(16, 2))
        tk.Label(self, text='红色预警、橙色预警分别可开关多种提醒方式（软件内列表高亮始终保留）',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(anchor='w', padx=20, pady=(0, 10))

        b1 = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        b1.pack(fill='x', padx=20, pady=(0, 12))
        i1 = tk.Frame(b1, bg=SURFACE)
        i1.pack(fill='x', padx=16, pady=14)
        tk.Label(i1, text='红色预警（命中红色预警线）', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        self.ring_var = tk.BooleanVar(value=True)
        self.popup_var = tk.BooleanVar(value=True)
        self.focus_var = tk.BooleanVar(value=True)
        for var, txt in ((self.ring_var, '全屏红色提醒：屏幕四周红色光晕（鼠标可穿透，不挡点击）'),
                         (self.popup_var, '软件弹窗提醒：顶部提醒条（命中清单 + 去改预算按钮）'),
                         (self.focus_var, '自动切到命中任务的浏览器：置前 + 定位调控页 + 圈选任务行')):
            tk.Checkbutton(i1, text=txt, variable=var, font=(F_UI, 10), fg=TEXT, bg=SURFACE,
                           activebackground=SURFACE, activeforeground=TEXT, selectcolor=SURFACE,
                           highlightthickness=0, bd=0, anchor='w').pack(anchor='w', pady=(6, 0))
        tk.Label(i1, text='三项全关时：红色预警只保留软件内列表红底高亮（及「音效设置」里的红色提示音）。',
                 font=(F_UI, 8), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(6, 0))

        b2 = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        b2.pack(fill='x', padx=20, pady=(0, 12))
        i2 = tk.Frame(b2, bg=SURFACE)
        i2.pack(fill='x', padx=16, pady=14)
        tk.Label(i2, text='橙色预警（命中橙色预警线）', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        self.orange_popup_var = tk.BooleanVar(value=False)
        tk.Checkbutton(i2, text='软件弹窗提醒：顶部橙色提醒条（命中清单 + 去改预算按钮）',
                       variable=self.orange_popup_var, font=(F_UI, 10), fg=TEXT, bg=SURFACE,
                       activebackground=SURFACE, activeforeground=TEXT, selectcolor=SURFACE,
                       highlightthickness=0, bd=0, anchor='w').pack(anchor='w', pady=(6, 0))
        tk.Label(i2, text='关闭则橙色预警只在软件内列表橙底高亮，不弹窗。',
                 font=(F_UI, 8), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(4, 0))

        btns = tk.Frame(self, bg=SURFACE)
        btns.pack(fill='x', padx=20, pady=(2, 10))
        Btn(btns, '应用', self.apply, primary=True, width=5).pack(side='left')
        self.saved_hint = tk.Label(btns, text='', font=(F_UI, 9), fg=GREEN, bg=SURFACE)
        self.saved_hint.pack(side='left', padx=(12, 0))

        tk.Label(self, text='提示：红色 / 橙色预警的提示音在「音效设置」里单独开关（可自定义 WAV）；「去改预算 →」定位与页面圈选 / 横幅属于定位流程，不受这里影响。',
                 font=(F_UI, 8), fg=DIM, bg=SURFACE, justify='left', wraplength=700,
                 anchor='w').pack(anchor='w', padx=20, pady=(4, 0))

    def on_show(self):
        fx = sanitize_alert_fx(store.get('alert_fx'))
        self.ring_var.set(bool(fx['red_ring']))
        self.popup_var.set(bool(fx['red_popup']))
        self.focus_var.set(bool(fx['red_focus']))
        self.orange_popup_var.set(bool(fx['orange_popup']))
        self.saved_hint.configure(text='')

    def apply(self):
        ok, msg = self.app.apply_alert_fx(bool(self.ring_var.get()), bool(self.popup_var.get()),
                                          bool(self.focus_var.get()), bool(self.orange_popup_var.get()))
        if ok:
            self.on_show()
        self.saved_hint.configure(text=('✓ ' + msg) if ok else ('⚠ ' + msg),
                                  fg=(GREEN if ok else ACCENT_D))


class SoundPage(tk.Frame):
    """设置 → 音效设置：软件内按键点击音效、红色 / 橙色预警提示音（系统默认或自定义 WAV，可试听）。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        tk.Label(self, text='音效设置', font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', padx=20, pady=(16, 2))
        tk.Label(self, text='软件内按键点击音效，以及红色 / 橙色预警时的提示音（系统默认提示音或自定义 WAV 文件）',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE, justify='left',
                 wraplength=700).pack(anchor='w', padx=20, pady=(0, 10))

        b0 = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        b0.pack(fill='x', padx=20, pady=(0, 12))
        i0 = tk.Frame(b0, bg=SURFACE)
        i0.pack(fill='x', padx=16, pady=14)
        self.click_var = tk.BooleanVar(value=True)
        tk.Checkbutton(i0, text='软件内按键点击音效（按钮点击时播放轻短「滴」声）', variable=self.click_var,
                       font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE, activebackground=SURFACE,
                       activeforeground=TEXT, selectcolor=SURFACE, highlightthickness=0, bd=0,
                       anchor='w').pack(anchor='w')
        tk.Label(i0, text='软件内各按钮点击时生效；不需要可取消勾选。',
                 font=(F_UI, 8), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(4, 0))

        self.red_var = tk.StringVar()
        self.orange_var = tk.StringVar()
        self.red_on = tk.BooleanVar(value=True)
        self.orange_on = tk.BooleanVar(value=False)
        self._fp = {}
        for key, title, on_var, fp_var in (
                ('red', '红色预警提示音', self.red_on, self.red_var),
                ('orange', '橙色预警提示音', self.orange_on, self.orange_var)):
            b = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
            b.pack(fill='x', padx=20, pady=(0, 12))
            inn = tk.Frame(b, bg=SURFACE)
            inn.pack(fill='x', padx=16, pady=14)
            tk.Checkbutton(inn, text='启用' + title, variable=on_var, font=(F_UI, 10, 'bold'), fg=TEXT,
                           bg=SURFACE, activebackground=SURFACE, activeforeground=TEXT, selectcolor=SURFACE,
                           highlightthickness=0, bd=0, anchor='w').pack(anchor='w')
            row = tk.Frame(inn, bg=SURFACE)
            row.pack(fill='x', pady=(8, 0))
            tk.Label(row, text='音效文件：', font=(F_UI, 10), fg=MUTED, bg=SURFACE).pack(side='left')
            lbl = tk.Label(row, text='系统默认提示音', font=(F_UI, 9), fg=TEXT, bg=SURFACE, anchor='w')
            lbl.pack(side='left')
            btns = tk.Frame(inn, bg=SURFACE)
            btns.pack(fill='x', pady=(8, 0))
            _mini_btn(btns, '选择 WAV…', lambda k=key: self.pick_file(k)).pack(side='left')
            _mini_btn(btns, '试听', lambda k=key: self.preview(k)).pack(side='left', padx=(8, 0))
            _mini_btn(btns, '恢复默认', lambda k=key: self.reset_file(k)).pack(side='left', padx=(8, 0))
            self._fp[key] = (fp_var, lbl)

        btns = tk.Frame(self, bg=SURFACE)
        btns.pack(fill='x', padx=20, pady=(2, 10))
        Btn(btns, '应用', self.apply, primary=True, width=5).pack(side='left')
        self.saved_hint = tk.Label(btns, text='', font=(F_UI, 9), fg=GREEN, bg=SURFACE)
        self.saved_hint.pack(side='left', padx=(12, 0))

        tk.Label(self, text='说明：自定义音效请选择本机 .wav 文件；「恢复默认」= 系统默认提示音。「试听」只播放当前选的音效，点「应用」才会保存生效。',
                 font=(F_UI, 8), fg=DIM, bg=SURFACE, justify='left', wraplength=700,
                 anchor='w').pack(anchor='w', padx=20, pady=(4, 0))

    def _refresh_lbl(self, k):
        fp_var, lbl = self._fp[k]
        v = str(fp_var.get() or '').strip()
        lbl.configure(text=(os.path.basename(v) + '　（' + v + '）') if v else '系统默认提示音')

    def on_show(self):
        cfg = sanitize_sound_cfg(store.get('sound_cfg'))
        self.click_var.set(bool(cfg['click']))
        self.red_on.set(bool(cfg['red_on']))
        self.red_var.set(str(cfg.get('red_file') or ''))
        self.orange_on.set(bool(cfg['orange_on']))
        self.orange_var.set(str(cfg.get('orange_file') or ''))
        for k in ('red', 'orange'):
            self._refresh_lbl(k)
        self.saved_hint.configure(text='')

    def pick_file(self, k):
        fp_var, lbl = self._fp[k]
        p = filedialog.askopenfilename(title='选择 WAV 音效文件', parent=self.winfo_toplevel(),
                                       filetypes=[('WAV 音频', '*.wav'), ('所有文件', '*.*')])
        if p:
            fp_var.set(p)
            self._refresh_lbl(k)

    def reset_file(self, k):
        fp_var, lbl = self._fp[k]
        fp_var.set('')
        self._refresh_lbl(k)

    def preview(self, k):
        p = str(self._fp[k][0].get() or '').strip()
        path = p if (p and os.path.isfile(p)) else ''
        threading.Thread(target=_win_sound_play, args=(path, k), daemon=True).start()

    def apply(self):
        ok, msg = self.app.apply_sound_settings(bool(self.click_var.get()),
                                                bool(self.red_on.get()), str(self.red_var.get() or '').strip(),
                                                bool(self.orange_on.get()), str(self.orange_var.get() or '').strip())
        if ok:
            self.on_show()
        self.saved_hint.configure(text=('✓ ' + msg) if ok else ('⚠ ' + msg),
                                  fg=(GREEN if ok else ACCENT_D))


class GeneralSettingsPage(tk.Frame):
    """设置 → 通用设置：重复提醒间隔、暂停全部预警、预览预警。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        tk.Label(self, text='通用设置', font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', padx=20, pady=(16, 2))
        tk.Label(self, text='影响提醒节奏的基础选项（和预算 / ROI 规则分开保存）', font=(F_UI, 9),
                 fg=MUTED, bg=SURFACE).pack(anchor='w', padx=20, pady=(0, 10))

        # ── 重复提醒间隔 ──
        box = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        box.pack(fill='x', padx=20, pady=(0, 12))
        inner = tk.Frame(box, bg=SURFACE)
        inner.pack(fill='x', padx=16, pady=14)
        tk.Label(inner, text='重复提醒间隔', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        r = tk.Frame(inner, bg=SURFACE)
        r.pack(anchor='w', pady=(8, 0))
        tk.Label(r, text='同一批红色任务持续没处理时，每隔', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')
        self.ded_var = tk.StringVar()
        tk.Entry(r, textvariable=self.ded_var, width=5, font=(F_NUM, 11), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE,
                 highlightthickness=1, bd=0, justify='center').pack(side='left', padx=6, ipady=4)
        tk.Label(r, text='分钟重新提醒一次', font=(F_UI, 10), fg=TEXT, bg=SURFACE).pack(side='left')
        tk.Label(inner, text='最小0.5分钟。只影响同一批任务重复弹提醒的频率；有新的任务变红会立刻提醒，采集与判断不受影响。',
                 font=(F_UI, 8), fg=MUTED, bg=SURFACE, justify='left',
                 wraplength=700).pack(anchor='w', pady=(6, 0))

        # ── 预警开关 ──
        box2 = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        box2.pack(fill='x', padx=20, pady=(0, 12))
        inner2 = tk.Frame(box2, bg=SURFACE)
        inner2.pack(fill='x', padx=16, pady=14)
        tk.Label(inner2, text='预警开关', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        self.pause_var = tk.BooleanVar(value=False)
        tk.Checkbutton(inner2, text='暂停全部预警（橙色软件内 + 红色全屏都不提醒；采集照常进行）',
                       variable=self.pause_var, font=(F_UI, 10), fg=TEXT, bg=SURFACE,
                       activebackground=SURFACE, activeforeground=TEXT, selectcolor=SURFACE,
                       highlightthickness=0, bd=0, anchor='w').pack(anchor='w', pady=(8, 0))
        tk.Label(inner2, text='单个直播间的「暂停预警」「暂停监控」仍在监控卡片上单独设置，不受这里影响。',
                 font=(F_UI, 8), fg=MUTED, bg=SURFACE, justify='left',
                 wraplength=700).pack(anchor='w', pady=(4, 0))

        # ── 按钮 ──
        btns = tk.Frame(self, bg=SURFACE)
        btns.pack(fill='x', padx=20, pady=(2, 10))
        Btn(btns, '应用', self.apply, primary=True, width=5).pack(side='left')
        Btn(btns, '预览预警', self.preview, width=7).pack(side='left', padx=(10, 0))
        self.saved_hint = tk.Label(btns, text='', font=(F_UI, 9), fg=GREEN, bg=SURFACE)
        self.saved_hint.pack(side='left', padx=(12, 0))

        tk.Label(self, text='提示：预算规则、ROI规则分别归类在左侧对应页面；主界面「预警规则」卡片随时显示当前生效的规则摘要。',
                 font=(F_UI, 8), fg=DIM, bg=SURFACE, justify='left', wraplength=700,
                 anchor='w').pack(anchor='w', padx=20, pady=(4, 0))

    def on_show(self):
        self.ded_var.set('%g' % store['dedup_min'])
        self.pause_var.set(bool(store.get('paused')))
        self.saved_hint.configure(text='')

    def apply(self):
        ok, msg = self.app.apply_general_settings(self.ded_var.get(), bool(self.pause_var.get()))
        if ok:
            self.on_show()
        self.saved_hint.configure(text=('✓ ' + msg) if ok else ('⚠ ' + msg),
                                  fg=(GREEN if ok else ACCENT_D))

    def preview(self):
        self.app.test_alert()


class UpdatePage(tk.Frame):
    """设置 → 版本与更新：当前版本、启动自动检测、手动检测、打开发布页 / 下载新版本。"""

    def __init__(self, parent, app, settings):
        super().__init__(parent, bg=SURFACE)
        self.app = app
        self.settings = settings
        tk.Label(self, text='版本与更新', font=(F_UI, 14, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', padx=20, pady=(16, 2))
        tk.Label(self, text='每次启动软件自动检测 GitHub 仓库是否有新版本；也可以随时在这里手动检测',
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(anchor='w', padx=20, pady=(0, 10))

        # ── 当前版本 ──
        box = tk.Frame(self, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        box.pack(fill='x', padx=20, pady=(0, 10))
        inner = tk.Frame(box, bg=SURFACE)
        inner.pack(fill='x', padx=16, pady=14)
        r1 = tk.Frame(inner, bg=SURFACE)
        r1.pack(fill='x')
        tk.Label(r1, text='当前软件版本', font=(F_UI, 10), fg=MUTED, bg=SURFACE).pack(side='left')
        tk.Label(r1, text='v' + APP_VERSION, font=(F_NUM, 13, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(side='left', padx=(10, 0))
        tk.Label(r1, text='配套扩展 v' + ext_expected_version(), font=(F_UI, 9), fg=MUTED,
                 bg=SURFACE).pack(side='right')
        tk.Label(inner, text='GitHub 仓库：%s' % GITHUB_REPO, font=(F_UI, 8), fg=DIM,
                 bg=SURFACE).pack(anchor='w', pady=(8, 0))
        tk.Label(inner, text='发布页：%s' % GITHUB_RELEASES_URL, font=(F_UI, 8), fg=DIM,
                 bg=SURFACE).pack(anchor='w', pady=(2, 0))

        # ── 启动自动检测 ──
        self.auto_var = tk.BooleanVar(value=bool(store.get('auto_check_update', True)))
        tk.Checkbutton(self, text='每次启动软件时自动检测 GitHub 是否有新版本',
                       variable=self.auto_var, command=self.on_toggle_auto,
                       font=(F_UI, 10), fg=TEXT, bg=SURFACE, activebackground=SURFACE,
                       activeforeground=TEXT, selectcolor=SURFACE, highlightthickness=0,
                       bd=0, anchor='w').pack(anchor='w', padx=20, pady=(0, 10))

        # ── 检测结果 ──
        box2 = tk.Frame(self, bg='#F8F9FB', highlightbackground=LINE, highlightthickness=1)
        box2.pack(fill='x', padx=20, pady=(0, 12))
        inner2 = tk.Frame(box2, bg='#F8F9FB')
        inner2.pack(fill='x', padx=16, pady=12)
        self.state_dot = tk.Label(inner2, text='●', font=(F_NUM, 12), fg=DIM, bg='#F8F9FB')
        self.state_dot.pack(side='left', anchor='n', pady=(2, 0))
        mid = tk.Frame(inner2, bg='#F8F9FB')
        mid.pack(side='left', fill='x', expand=True, padx=(8, 0))
        self.state_lbl = tk.Label(mid, text='尚未检测', font=(F_UI, 11, 'bold'), fg=TEXT,
                                  bg='#F8F9FB', anchor='w', justify='left')
        self.state_lbl.pack(anchor='w')
        self.detail_lbl = tk.Label(mid, text='', font=(F_UI, 9), fg=MUTED, bg='#F8F9FB',
                                   anchor='w', justify='left', wraplength=600)
        self.detail_lbl.pack(anchor='w', pady=(4, 0))

        btns = tk.Frame(self, bg=SURFACE)
        btns.pack(fill='x', padx=20, pady=(0, 10))
        self.check_btn = Btn(btns, '立即检测更新', self.check_now, primary=True, width=10)
        self.check_btn.pack(side='left')
        self.open_btn = Btn(btns, '打开发布页', self.open_release_page, width=8)
        self.open_btn.pack(side='left', padx=(10, 0))
        self.dl_btn = Btn(btns, '下载新版本', self.open_zip, primary=True, width=10)

        tk.Label(self, text='最新版本说明', font=(F_UI, 10, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(anchor='w', padx=20, pady=(4, 4))
        self.notes = tk.Text(self, height=7, font=(F_UI, 9), fg=TEXT, bg=SURFACE2, relief='flat',
                             bd=0, wrap='word', padx=10, pady=8, highlightthickness=0)
        self.notes.pack(fill='both', expand=True, padx=20, pady=(0, 14))
        self.notes.configure(state='disabled')

    def on_show(self):
        self.refresh_view()

    def on_toggle_auto(self):
        self.app.set_auto_check_update(bool(self.auto_var.get()))

    def refresh_view(self):
        info = get_update_info()
        state, msg = update_state()
        try:
            self.auto_var.set(bool(store.get('auto_check_update', True)))
        except Exception:
            pass
        col = {'checking': AMBER, 'error': ACCENT, 'latest': GREEN, 'newer': ACCENT, 'idle': DIM}[state]
        self.state_dot.configure(fg=col)
        self.state_lbl.configure(text=msg,
                                 fg=(ACCENT_D if state in ('newer', 'error') else TEXT))
        bits = []
        if info.get('checked_at'):
            bits.append('上次检测：' + datetime.fromtimestamp(info['checked_at']).strftime('%Y-%m-%d %H:%M:%S'))
        if info.get('ok') and info.get('name'):
            bits.append('GitHub 最新 Release：%s（%s）' % (info.get('name'), info.get('tag') or ''))
        if state == 'error':
            bits.append('请检查网络后重试（国内网络访问 GitHub 可能需要代理 / 加速）')
        self.detail_lbl.configure(text='　·　'.join(bits) if bits else '尚未检测过，点「立即检测更新」可手动检测')
        self.check_btn.configure(text=('检测中…' if state == 'checking' else '立即检测更新'))
        if state == 'newer' and info.get('zip_url'):
            # 按钮宽度固定 10 个字：文本别带版本号（版本号已在上面状态行显示），否则会被裁掉
            self.dl_btn.configure(text='下载新版本')
            if not self.dl_btn.winfo_ismapped():
                self.dl_btn.pack(side='left', padx=(10, 0))
        else:
            try:
                self.dl_btn.pack_forget()
            except Exception:
                pass
        body = (info.get('body') or '').strip() if state != 'error' else ''
        self.notes.configure(state='normal')
        self.notes.delete('1.0', 'end')
        if body:
            self.notes.insert('1.0', body)
        elif info.get('ok'):
            self.notes.insert('1.0', '这个 Release 没有填写更新说明。')
        else:
            self.notes.insert('1.0', '还没有检测到最新版本说明（尚未检测或检测失败）。')
        self.notes.configure(state='disabled')

    def check_now(self):
        self.app.check_update_manual()

    def open_release_page(self):
        info = get_update_info()
        self.app.open_url(info.get('html_url') or GITHUB_RELEASES_URL)

    def open_zip(self):
        info = get_update_info()
        if info.get('zip_url'):
            self.app.open_url(info['zip_url'])


def same_live_room(a, b):
    """两个监控条目是否属于同一「直播间」：千川户 ID 相同，或直播间名 / 标识名相同（同一或不同浏览器打开的同一直播间）。"""
    try:
        aa = str((a or {}).get('aavid') or '').strip()
        ab = str((b or {}).get('aavid') or '').strip()
        if aa and aa == ab:
            return True
        na = live_label(a or {}).strip()
        nb = live_label(b or {}).strip()
        if na and nb and na == nb:
            return True
        ia = _ident_name(a or {}).strip()
        ib = _ident_name(b or {}).strip()
        if ia and ib and ia == ib:
            return True
    except Exception:
        pass
    return False


def live_page_tick_state(mon, page):
    """该网页是否允许扩展刷新 / 采集 / 改动。
    v1.16.0：以 bind_tabs 绑定为准（只有绑定的标签页允许；未绑定保护）；旧数据 bind_tabs=None 走旧 mon_urls 逻辑。"""
    try:
        bt = (mon or {}).get('bind_tabs')
        if isinstance(bt, list):
            tid = (page or {}).get('tab_id')
            if tid is None:
                return False
            for x in bt:
                if isinstance(x, dict) and x.get('tab_id') is not None and int(x.get('tab_id')) == int(tid) and x.get('kind', 'monitor') == 'monitor':
                    return True
            return False
        mus = [str(x) for x in ((mon or {}).get('mon_urls') or [])]
        if not mus:
            return True
        ku = page_url_key((page or {}).get('url') or '')
        if ku in mus:
            return True
        tid = (page or {}).get('tab_id')
        if tid is None:
            return False
        live_ids = set(p.get('tab_id') for p in ((mon or {}).get('pages') or []) if isinstance(p, dict))
        for k in mus:
            i = k.find('@t')
            if i < 0 or k[:i] != ku:
                continue
            try:
                etid = int(k[i + 2:])
            except (TypeError, ValueError):
                continue
            if etid == tid or etid not in live_ids:
                return True      # 精确勾了这个标签；或当时勾的标签已不存在（重启 / 关闭）→ 按整条网址生效
        return False
    except Exception:
        return True


def tab_kind_of(page):
    """区分绑定标签页类型：调控页 / 素材页 / 其他。"""
    p = page if isinstance(page, dict) else {}
    if p.get('monitor') or p.get('cand'):
        return 'monitor'
    t = (str(p.get('title') or '') + ' ' + str(p.get('url') or '')).lower()
    if ('素材' in t and '素材id' not in t) or 'material' in t or 'creative' in t or '/tools/' in t and 'material' in t:
        return 'material'
    return 'other'


def tab_kind_label(k):
    return {'monitor': '调控页', 'material': '素材页'}.get(str(k or ''), '其他页')


def effective_bound_tabs(mon):
    """该直播间当前生效的绑定标签页列表；旧数据 bind_tabs=None 时按旧勾选设置 / 监控页迁移推导。"""
    if not isinstance(mon, dict):
        return []
    bt = mon.get('bind_tabs')
    if isinstance(bt, list):
        out = []
        for x in bt:
            if isinstance(x, dict) and x.get('tab_id') is not None:
                try:
                    out.append({'tab_id': int(x.get('tab_id')), 'url': str(x.get('url') or ''),
                                'title': str(x.get('title') or ''),
                                'kind': ('monitor' if x.get('kind') == 'monitor' else ('material' if x.get('kind') == 'material' else 'other'))})
                except (TypeError, ValueError):
                    pass
        return out
    # 旧数据（v1.15 及以前）：按旧 mon_urls 勾选 + 监控页推导一次（之后 process_report 会写回 bind_tabs 固化）
    out = []
    seen = set()
    for p in (mon.get('pages') or []):
        if not isinstance(p, dict) or not p.get('monitor'):
            continue
        try:
            if not live_page_tick_state(mon, p):
                continue
        except Exception:
            pass
        tid = p.get('tab_id')
        if tid is None:
            continue
        try:
            tid = int(tid)
        except (TypeError, ValueError):
            continue
        if tid in seen:
            continue
        seen.add(tid)
        out.append({'tab_id': tid, 'url': str(p.get('url') or ''), 'title': str(p.get('title') or '')[:80], 'kind': 'monitor'})
    if not out:
        for ent in (mon.get('mon_urls') or []):
            i = str(ent).find('@t')
            if i < 0:
                continue
            try:
                tid = int(str(ent)[i + 2:])
            except (TypeError, ValueError):
                continue
            if tid not in seen:
                seen.add(tid)
                out.append({'tab_id': tid, 'url': '', 'title': '', 'kind': 'monitor'})
    return out


def classify_layout_tabs(bid, tabs):
    """给 /tab_layout 上报的浏览器标签页补上类型与控制信息（按已有监控页信息 / 绑定关系）。"""
    out = []
    with lock:
        page_hint = {}
        for mm in store['monitors'].values():
            if str(mm.get('browser_id') or '') != str(bid or ''):
                continue
            for p in (mm.get('pages') or []):
                if isinstance(p, dict) and p.get('tab_id') is not None:
                    page_hint[int(p.get('tab_id'))] = p
        bound_map = {}
        for mk, mm in store['monitors'].items():
            if str(mm.get('browser_id') or '') != str(bid or ''):
                continue
            for bt in effective_bound_tabs(mm):
                bound_map[int(bt['tab_id'])] = (mk, mm.get('acct') or '', bt.get('kind') or 'monitor')
    for t in tabs:
        try:
            tid = int(t.get('id'))
        except (TypeError, ValueError):
            continue
        hint = page_hint.get(tid) or {}
        kind = bound_map.get(tid, (None, None, None))[2] if tid in bound_map else None
        if kind is None:
            kind = tab_kind_of(hint) if hint else ('material' if ('素材' in (str(t.get('title') or '') + str(t.get('url') or '')) or 'material' in str(t.get('url') or '').lower()) else 'other')
        bm = bound_map.get(tid)
        out.append({'id': tid, 'window_id': int(t.get('windowId') or -1), 'index': int(t.get('index') or 0),
                    'tab_no': int(t.get('index') or 0) + 1,
                    'title': str(t.get('title') or '')[:80], 'url': str(t.get('url') or '')[:400],
                    'active': bool(t.get('active')), 'kind': kind,
                    'bound_mon': bm[0] if bm else '', 'bound_label': mon_display(store['monitors'].get(bm[0])) if bm and store['monitors'].get(bm[0]) else ''})
    out.sort(key=lambda x: (x['window_id'], x['index']))
    return out


def apply_tab_layout(payload):
    """扩展上报浏览器标签页顺序（移动/增删标签页触发）：更新布局缓存与各直播间显示编号。"""
    bid = str(payload.get('browserId') or '').strip()
    tabs = payload.get('tabs') if isinstance(payload.get('tabs'), list) else []
    if not bid:
        return
    info = classify_layout_tabs(bid, tabs)
    store['tab_layout'][bid] = {'ts': time.time(), 'tabs': info}
    idx = {t['id']: t for t in info}
    with lock:
        for k, mon in store['monitors'].items():
            if str(mon.get('browser_id') or '') != bid:
                continue
            pick = None
            pid = int(mon.get('primary_tab_id') or 0)
            if pid and pid in idx:
                pick = idx[pid]
            else:
                for bt in effective_bound_tabs(mon):
                    if bt['kind'] == 'monitor' and int(bt['tab_id']) in idx:
                        pick = idx[int(bt['tab_id'])]
                        mon['primary_tab_id'] = pick['id']
                        break
                if pick is None:
                    for bt in effective_bound_tabs(mon):
                        if int(bt['tab_id']) in idx:
                            pick = idx[int(bt['tab_id'])]
                            break
            if pick is not None:
                mon['tab_no'] = int(pick['tab_no'])
                mon['tab_win'] = int(pick['window_id'])
    try:
        save_snapshot()
    except Exception:
        pass


def collect_live_room_pages(key):
    """v1.16.0：列出该直播间所在浏览器的全部千川标签页（按浏览器标签顺序编号），
    调控页 / 素材页都可绑定；标记是否已绑定到本直播间 / 其他直播间 / 未绑定（受保护）。"""
    out = []
    with lock:
        base = store['monitors'].get(key)
        if not base:
            return out
        bids = []
        profiles = {}
        for mk, mm in list(store['monitors'].items()):
            try:
                if mk != key and not same_live_room(base, mm):
                    continue
            except Exception:
                continue
            bid = str(mm.get('browser_id') or '')
            if not bid:
                continue
            if bid not in bids:
                bids.append(bid)
            prof = str(mm.get('profile_name') or '') or ('浏览器 ' + (bid[-6:] if bid else '当前'))
            profiles[bid] = {'profile': prof, 'online': mon_is_online(mm), 'label': mon_display(mm),
                             'mon_key': mk, 'mon': mm}
        global_bound = {}
        for mk, mm in store['monitors'].items():
            if str(mm.get('browser_id') or '') not in bids:
                continue
            for bt in effective_bound_tabs(mm):
                global_bound[int(bt['tab_id'])] = (mk, mm, bt)
        for bid in bids:
            pfb = profiles.get(bid) or {}
            lay = (store.get('tab_layout') or {}).get(bid) or {}
            tabs = lay.get('tabs') if isinstance(lay.get('tabs'), list) else []
            if tabs:
                for t in tabs:
                    tid = int(t.get('id') or 0)
                    bm = global_bound.get(tid)
                    bmk = bm[0] if bm else ''
                    blabel = mon_display(bm[1]) if bm and bm[1] else ''
                    kind = (bm[2].get('kind') if bm else None) or t.get('kind') or 'other'
                    out.append({'url': t.get('url') or '', 'title': t.get('title') or '', 'tab_id': tid,
                                'tab_no': int(t.get('tab_no') or (int(t.get('index') or 0) + 1)),
                                'window_id': int(t.get('window_id') or -1), 'kind': kind,
                                'monitor': kind == 'monitor', 'cand': kind == 'monitor',
                                'bound_mon': bmk, 'bound_label': blabel,
                                'ticked': bmk == key, 'bound_here': bmk == key,
                                'bound_other': bool(bmk and bmk != key),
                                'mon_key': bmk or key, 'same_card': (bmk == key) if bmk else False,
                                'browser_id': bid, 'profile': pfb.get('profile') or ('浏览器 ' + bid[-6:]),
                                'label': blabel or pfb.get('label') or '', 'online': bool(pfb.get('online'))})
            else:
                # 尚未收到标签布局：退回已上报的页面（旧数据）
                for mk, mm in store['monitors'].items():
                    if str(mm.get('browser_id') or '') != bid:
                        continue
                    for p in (mm.get('pages') or []):
                        if not isinstance(p, dict) or not str(p.get('url') or '').startswith('http'):
                            continue
                        tid = p.get('tab_id')
                        if tid is None:
                            continue
                        try:
                            tid = int(tid)
                        except (TypeError, ValueError):
                            continue
                        bm = global_bound.get(tid)
                        bmk = bm[0] if bm else ''
                        blabel = mon_display(bm[1]) if bm and bm[1] else ''
                        kind = (bm[2].get('kind') if bm else None) or tab_kind_of(p)
                        tn = int(p.get('tab_no') or 0)
                        if not tn:
                            try:
                                l2 = (store.get('tab_layout') or {}).get(bid) or {}
                                for tt in (l2.get('tabs') or []):
                                    if int(tt.get('id') or 0) == tid:
                                        tn = int(tt.get('tab_no') or 0)
                            except Exception:
                                pass
                        out.append({'url': p.get('url') or '', 'title': p.get('title') or '', 'tab_id': tid,
                                    'tab_no': tn, 'window_id': -1, 'kind': kind,
                                    'monitor': kind == 'monitor', 'cand': kind == 'monitor' or bool(p.get('cand')),
                                    'bound_mon': bmk, 'bound_label': blabel,
                                    'ticked': bmk == key, 'bound_here': bmk == key,
                                    'bound_other': bool(bmk and bmk != key),
                                    'mon_key': bmk or key, 'same_card': (bmk == key) if bmk else (mk == key),
                                    'browser_id': bid, 'profile': pfb.get('profile') or ('浏览器 ' + bid[-6:]),
                                    'label': blabel or pfb.get('label') or '', 'online': bool(pfb.get('online'))})
        # 去重并按浏览器 / 窗口 / 标签顺序排序（标签编号用 tab_no）
        seen = {}
        for x in out:
            k = (x.get('browser_id'), x.get('tab_id'))
            if k not in seen:
                seen[k] = x
        out = list(seen.values())
        out.sort(key=lambda x: (bids.index(x.get('browser_id')) if x.get('browser_id') in bids else 99,
                                x.get('window_id', -1), x.get('tab_no') or 999, str(x.get('title') or '')[:30]))
    return out


class LiveRoomSettingsWindow(tk.Toplevel):
    """直播间设置：绑定直播间网址（保存后自动跳转；点开始监控时也自动绑定 / 打开）+
    列出同一直播间在同一个 / 不同浏览器里打开的监控网页（标记区分、点击跳转）+ 勾选要刷新、采集的网页。"""

    def __init__(self, parent, app, data):
        super().__init__(parent)
        self.app = app
        self.data = dict(data or {})
        self.key = str(self.data.get('key') or '')
        self.title('直播间设置')
        apply_icon(self)
        self.configure(bg=BG)
        self.transient(parent)
        self.resizable(False, False)
        self._rows = []          # [{'url','tab_id','mon_key','var','page'}]
        self._tick_labels = []   # [(var, Label)]
        self._build()
        self.update_idletasks()
        w = 840
        # 列表高度按屏幕剩余空间收紧（网页多时用滚动条），再按实际需要的高度定窗口大小，避免底部按钮被裁掉
        try:
            other = self.winfo_reqheight() - self._canvas.winfo_reqheight()
            room = min(420, max(120, self.winfo_screenheight() - 170 - other))
            if room < int(self._canvas.cget('height')):
                self._canvas.configure(height=room)
                self.update_idletasks()
        except Exception:
            pass
        maxh = max(480, self.winfo_screenheight() - 90)
        h = max(520, min(self.winfo_reqheight(), maxh))
        _center_popup(self, parent, w, h)
        self.protocol('WM_DELETE_WINDOW', self.destroy)
        self.bind('<Escape>', lambda e: self.destroy())

    def _build(self):
        wrap = tk.Frame(self, bg=BG)
        wrap.pack(fill='both', expand=True, padx=22, pady=(18, 10))
        d = self.data
        tk.Label(wrap, text='直播间设置 · %s' % (d.get('live') or d.get('name') or '未命名'),
                 font=(F_UI, 13, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
        tk.Label(wrap, text='绑定标签页：勾选要绑定到该直播间的浏览器标签页（调控页、素材页都能绑定；按浏览器标签顺序显示编号 #，移动标签页编号自动更新）。'
                            '只有已绑定的标签页会被扩展刷新 / 采集 / 改动；其他未绑定标签页受保护，不刷新、不采集、不改动。',
                 font=(F_UI, 9), fg=MUTED, bg=BG, justify='left', wraplength=760).pack(anchor='w', pady=(3, 8))
        b1 = tk.Frame(wrap, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        b1.pack(fill='x', pady=(0, 12))
        i1 = tk.Frame(b1, bg=SURFACE)
        i1.pack(fill='x', padx=14, pady=12)
        r1 = tk.Frame(i1, bg=SURFACE)
        r1.pack(fill='x')
        tk.Label(r1, text='直播间网址', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(side='left')
        tk.Label(r1, text='（保存后自动跳转 · 开始监控时自动绑定）', font=(F_UI, 8), fg=DIM, bg=SURFACE).pack(side='left', padx=(6, 0))
        r2 = tk.Frame(i1, bg=SURFACE)
        r2.pack(fill='x', pady=(8, 0))
        self.bind_var = tk.StringVar(value=str(d.get('bind_url') or ''))
        tk.Entry(r2, textvariable=self.bind_var, font=(F_UI, 9), bg=SURFACE2, fg=TEXT,
                 insertbackground=TEXT, relief='flat', highlightbackground=LINE, highlightthickness=1,
                 bd=0).pack(side='left', fill='x', expand=True, ipady=4)
        _mini_btn(r2, '清空', self.clear_bind).pack(side='left', padx=(8, 0))
        r3 = tk.Frame(i1, bg=SURFACE)
        r3.pack(fill='x', pady=(6, 0))
        self.jump_var = tk.BooleanVar(value=True)
        tk.Checkbutton(r3, text='保存后让该直播间的浏览器自行跳转到上面绑定的网址（切到同网址标签，没有就新开；浏览器不在线则按该账号资料启动）',
                       variable=self.jump_var, font=(F_UI, 8), fg=MUTED, bg=SURFACE, activebackground=SURFACE,
                       selectcolor=SURFACE, highlightthickness=0, bd=0, anchor='w', justify='left',
                       wraplength=740).pack(anchor='w')
        tk.Label(i1, text='留空 = 不绑定（按原来的方式：上次监控页 / 按户ID 进入投放管理）。只接受 http(s) 网址。',
                 font=(F_UI, 8), fg=DIM, bg=SURFACE).pack(anchor='w', pady=(6, 0))

        tk.Label(wrap, text='浏览器标签页（按标签顺序编号 · 调控页 / 素材页都可绑定）', font=(F_UI, 11, 'bold'),
                 fg=TEXT, bg=BG).pack(anchor='w', pady=(2, 2))
        tk.Label(wrap, text='勾选 = 把这个标签页绑定给本直播间（一个标签页只能绑定一个直播间，已绑定到别的直播间的需先在那边取消）；'
                            '未勾选的标签页受保护：扩展不会 F5 刷新、不会切日期 / 筛选、不会圈选、不会采集或改动。点「跳转」= 切到该标签页并置前（不刷新）。',
                 font=(F_UI, 8), fg=MUTED, bg=BG, justify='left', wraplength=760).pack(anchor='w', pady=(0, 6))
        b2 = tk.Frame(wrap, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        b2.pack(fill='both', expand=True)
        self._canvas = tk.Canvas(b2, bg=SURFACE, highlightthickness=0, bd=0, height=160)
        self._vsb = ttk.Scrollbar(b2, orient='vertical', command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)
        self._vsb.pack(side='right', fill='y')
        self._canvas.pack(side='left', fill='both', expand=True)
        self.list_box = tk.Frame(self._canvas, bg=SURFACE)
        self._lwin = self._canvas.create_window((12, 10), window=self.list_box, anchor='nw')
        self.list_box.bind('<Configure>', self._on_list_cfg)
        self._canvas.bind('<Configure>', self._on_canvas_cfg)
        self._fill_pages()
        self._fit_list()

        self.err_l = tk.Label(self, text='', font=(F_UI, 9), fg=ACCENT_D, bg=BG, anchor='w')
        self.err_l.pack(fill='x', padx=22, pady=(0, 2))
        brow = tk.Frame(self, bg=BG)
        brow.pack(fill='x', padx=22, pady=(0, 16))
        _mini_btn(brow, '取消', self.destroy).pack(side='right')
        _mini_btn(brow, '保存设置', self.save, primary=True).pack(side='right', padx=(0, 10))

    def _on_list_cfg(self, _e=None):
        try:
            self._canvas.configure(scrollregion=self._canvas.bbox('all'))
        except Exception:
            pass

    def _on_canvas_cfg(self, ev):
        try:
            self._canvas.itemconfigure(self._lwin, width=max(100, ev.width - 20))
        except Exception:
            pass

    def _bind_wheel(self, w):
        try:
            w.bind('<MouseWheel>', self._on_wheel)
            for c in w.winfo_children():
                self._bind_wheel(c)
        except Exception:
            pass

    def _on_wheel(self, ev):
        try:
            self._canvas.yview_scroll(int(-1 * (ev.delta / 120.0)), 'units')
        except Exception:
            pass

    def _fit_list(self):
        """列表高度随网页数量自适应（最多 420，超出出现滚动条 + 支持鼠标滚轮），避免网页多时被窗口底部裁掉。"""
        try:
            self.list_box.update_idletasks()
            need = self.list_box.winfo_reqheight() + 24
            self._canvas.configure(height=min(max(need, 110), 420))
            self._canvas.configure(scrollregion=self._canvas.bbox('all'))
            self._bind_wheel(self._canvas)
            self._bind_wheel(self.list_box)
        except Exception:
            pass

    def clear_bind(self):
        self.bind_var.set('')

    def _set_status(self, text, warn=False):
        try:
            self.err_l.configure(text=text, fg=(ACCENT_D if warn else '#2F6F4F'))
        except Exception:
            pass

    def _fill_pages(self):
        for w in self.list_box.winfo_children():
            w.destroy()
        self._rows = []
        self._tick_labels = []
        pages = [p for p in (self.data.get('pages') or [])
                 if isinstance(p, dict) and str(p.get('url') or '').startswith('http')]
        if not pages:
            tk.Label(self.list_box,
                     text='当前没有检测到这个直播间的浏览器标签页（先在对应浏览器打开千川调控页 / 素材页，或确认扩展在线后重试）。',
                     font=(F_UI, 9), fg=DIM, bg=SURFACE, justify='left', wraplength=720).pack(anchor='w')
            return
        groups = []
        gmap = {}
        for p in pages:
            bid = str(p.get('browser_id') or '')
            if bid not in gmap:
                gmap[bid] = []
                groups.append((bid, gmap[bid]))
            gmap[bid].append(p)
        for gi, (bid, rows) in enumerate(groups):
            p0 = rows[0]
            if gi > 0:
                tk.Frame(self.list_box, bg=LINE, height=1).pack(fill='x', pady=(8, 4))
            prof = str(p0.get('profile') or bid or '当前浏览器')
            head = '【浏览器 · %s】%s共 %d 个千川标签页（编号按浏览器标签顺序，移动标签会跟着变）' % (
                prof, '' if p0.get('online') else '当前不在线 · ', len(rows))
            tk.Label(self.list_box, text=head, font=(F_UI, 9, 'bold'), fg=BRAND_D, bg=BRAND_SOFT,
                     anchor='w', padx=6, pady=3).pack(fill='x', pady=(2, 3))
            for p in rows:
                self._page_row(p)

    def _page_row(self, p):
        u = str(p.get('url') or '')
        bound_here = bool(p.get('bound_here'))
        bound_other = bool(p.get('bound_other'))
        var = tk.BooleanVar(value=bound_here)
        row = tk.Frame(self.list_box, bg=SURFACE)
        row.pack(fill='x', pady=3)
        cb = tk.Checkbutton(row, text='', variable=var, bg=SURFACE, activebackground=SURFACE,
                            selectcolor=SURFACE, highlightthickness=0, bd=0)
        if bound_other:
            cb.configure(state='disabled')
        cb.pack(side='left', anchor='n')
        if p.get('online') and p.get('tab_id') is not None:
            _mini_btn(row, '跳转', lambda _p=p: self.jump_page(_p)).pack(side='right', anchor='n', padx=(6, 4))
        txt = tk.Frame(row, bg=SURFACE)
        txt.pack(side='left', fill='x', expand=True)
        tn = p.get('tab_no') or 0
        kind = tab_kind_label(p.get('kind'))
        l1 = tk.Frame(txt, bg=SURFACE)
        l1.pack(fill='x')
        title = str(p.get('title') or '千川页面')[:30]
        t_lab = tk.Label(l1, text=('#%d  ' % tn if tn else '#?  ') + title, font=(F_UI, 10, 'bold'),
                         fg=TEXT, bg=SURFACE, anchor='w', cursor='hand2')
        t_lab.pack(side='left')
        tk.Label(l1, text=' %s ' % kind, font=(F_UI, 8, 'bold'),
                 fg=(BRAND_D if p.get('kind') == 'monitor' else ('#7A5B00' if p.get('kind') == 'material' else MUTED)),
                 bg=(BRAND_SOFT if p.get('kind') == 'monitor' else ('#FFF6E0' if p.get('kind') == 'material' else SURFACE2)),
                 padx=4).pack(side='left', padx=(6, 0))
        if bound_here:
            btxt, bfg, bbg = '✔ 已绑定本直播间', '#1F7A4D', '#E4F6EE'
        elif bound_other:
            btxt, bfg, bbg = '🔒 已绑定：%s' % (p.get('bound_label') or '其他直播间'), '#7A5B00', '#FFF6E0'
        else:
            btxt, bfg, bbg = '🛡 未绑定 · 受保护', DIM, SURFACE2
        tk.Label(l1, text=' %s ' % btxt, font=(F_UI, 8, 'bold'), fg=bfg, bg=bbg, padx=4).pack(side='left', padx=(6, 0))
        if p.get('tab_id') is not None:
            tk.Label(l1, text='  标签ID %s' % p.get('tab_id'), font=(F_UI, 8), fg=DIM, bg=SURFACE).pack(side='left', padx=(6, 0))
        u_lab = tk.Label(txt, text=u[:190], font=(F_UI, 8), fg=MUTED, bg=SURFACE, anchor='w',
                         justify='left', wraplength=520, cursor='hand2')
        u_lab.pack(anchor='w')
        st = tk.Label(txt, text='', font=(F_UI, 8), bg=SURFACE, anchor='w')
        st.pack(anchor='w')

        def _upd(_lab=st, _var=var, _bother=bound_other, _bl=(p.get('bound_label') or '')):
            try:
                if _bother:
                    _lab.configure(text='🔒 已绑定到「%s」：本直播间不会刷新 / 采集 / 改动它（先在对方直播间设置里取消绑定）' % _bl, fg='#A8661B')
                elif _var.get():
                    _lab.configure(text='✔ 已绑定本直播间：扩展会刷新 / 采集 / 改动这个标签页', fg='#1F7A4D')
                else:
                    _lab.configure(text='🛡 未绑定：受保护，扩展不会刷新 / 采集 / 改动这个标签页', fg='#5D7F76')
            except Exception:
                pass
        _upd()
        var.trace_add('write', lambda *a, f=_upd: f())
        self._tick_labels.append((var, st))
        for wdg in (t_lab, u_lab):
            wdg.bind('<Button-1>', lambda e, _p=p: self.jump_page(_p) if (_p.get('online') and _p.get('tab_id') is not None) else None)
        self._rows.append({'url': u, 'tab_id': p.get('tab_id'), 'title': str(p.get('title') or ''),
                           'kind': p.get('kind') or 'other', 'mon_key': str(p.get('bound_mon') or self.key),
                           'var': var, 'page': p, 'bound_other': bound_other})

    def jump_page(self, p):
        prof = str(p.get('profile') or p.get('browser_id') or '浏览器')
        if not p.get('online'):
            self._set_status('⚠ 该网页所在的浏览器（%s）当前不在线，无法跳转 —— 请先打开它（上线后再点「跳转」）' % prof, warn=True)
            return
        cmd = self.app.activate_page(p.get('browser_id') or '', p.get('tab_id'), p.get('mon_key') or '',
                                     p.get('url') or '', p.get('label') or '')
        if cmd:
            self._set_status('已发送跳转指令 #%d：%s（%s）→ 该浏览器会切到这张网页并置前（不刷新、不改动）'
                             % (cmd['seq'], str(p.get('title') or '监控网页')[:28], prof))
        else:
            self._set_status('⚠ 该网页缺少标签编号，无法跳转 —— 等扩展下一轮上报后再试', warn=True)

    def save(self):
        b = str(self.bind_var.get() or '').strip()
        if b and not (b.lower().startswith('http://') or b.lower().startswith('https://')):
            self._set_status('⚠ 直播间网址需以 http:// 或 https:// 开头（留空 = 不绑定）', warn=True)
            return
        checked = [r for r in self._rows if r['var'].get() and r.get('tab_id') is not None and not r.get('bound_other')]
        bts = []
        for r in checked:
            try:
                tid = int(r['tab_id'])
            except (TypeError, ValueError):
                continue
            bts.append({'tab_id': tid, 'url': str(r.get('url') or '')[:400],
                        'title': str(r.get('title') or '')[:80],
                        'kind': (r.get('kind') if r.get('kind') in ('monitor', 'material') else 'other')})
        checked_ids = set(x['tab_id'] for x in bts)
        with lock:
            mon = store['monitors'].get(self.key)
            if not mon:
                self.destroy(); return
            mon['bind_url'] = b
            mon['bind_tabs'] = bts
            mon['mon_urls'] = [('%s@t%s' % (page_url_key(x['url']), x['tab_id'])) if x.get('url') else ('@t%d' % x['tab_id']) for x in bts]
            prim = next((x for x in bts if x['kind'] == 'monitor'), (bts[0] if bts else None))
            mon['primary_tab_id'] = int(prim['tab_id']) if prim else 0
            bid = str(mon.get('browser_id') or '')
            lay = ((store.get('tab_layout') or {}).get(bid) or {}).get('tabs') or []
            idx = {int(t.get('id') or 0): int(t.get('tab_no') or (int(t.get('index') or 0) + 1)) for t in lay}
            if prim and int(prim['tab_id']) in idx:
                mon['tab_no'] = idx[int(prim['tab_id'])]
            # 一个标签页只能绑定一个直播间：从同浏览器其他直播间里移除刚绑定的标签
            removed_other = 0
            for mk, mm in store['monitors'].items():
                if mk == self.key:
                    continue
                if bid and str(mm.get('browser_id') or '') != bid:
                    continue
                ebt = effective_bound_tabs(mm)
                nb = [x for x in ebt if int(x['tab_id']) not in checked_ids]
                if len(nb) != len(ebt):
                    removed_other += (len(ebt) - len(nb))
                    mm['bind_tabs'] = nb
                    mm['mon_urls'] = [('%s@t%s' % (page_url_key(x['url']), x['tab_id'])) if x.get('url') else ('@t%d' % x['tab_id']) for x in nb] or ['#none']
                    if int(mm.get('primary_tab_id') or 0) in checked_ids:
                        np = next((x for x in nb if x['kind'] == 'monitor'), (nb[0] if nb else None))
                        mm['primary_tab_id'] = int(np['tab_id']) if np else 0
                        if np and int(np['tab_id']) in idx:
                            mm['tab_no'] = idx[int(np['tab_id'])]
        try:
            save_snapshot()
        except Exception:
            pass
        live = self.data.get('live') or self.data.get('name') or self.key
        bound_txt = '、'.join('#%s %s' % (r['page'].get('tab_no') or '?', tab_kind_label(r.get('kind'))) for r in checked) or '无'
        log('直播间设置已保存：%s · 绑定标签页 %d 个（%s）%s · 绑定网址=%s'
            % (live, len(bts), bound_txt, (' · 从其他直播间解绑 %d 个' % removed_other) if removed_other else '', b[:70] or '（未绑定）'))
        cmd = None
        if b and self.jump_var.get():
            try:
                cmd = self.app.open_bound_url(self.key, b)
            except Exception:
                cmd = None
        try:
            request_report()
        except Exception:
            pass
        try:
            self.app.refresh()
        except Exception:
            pass
        lines = ['「%s」的直播间设置已保存。' % live]
        if bts:
            lines.append('• 已绑定 %d 个标签页：%s（只有这些标签页会被扩展刷新 / 采集 / 改动）' % (len(bts), bound_txt))
        else:
            lines.append('• 未绑定任何标签页：该直播间所有网页都受保护，扩展不会刷新 / 采集 / 改动。')
        lines.append('• 其他未绑定标签页受保护：不刷新、不采集、不改动。')
        if removed_other:
            lines.append('• 已从其他直播间解除 %d 个相同标签页的绑定（一个标签页只属于一个直播间）。' % removed_other)
        if b:
            lines.append('• 直播间网址已绑定：%s' % b[:140])
            if cmd:
                lines.append('  已发送跳转指令 #%d：该直播间的浏览器会自动打开 / 切到这个网址并置前。' % cmd['seq'])
            else:
                lines.append('  未发送跳转（已取消勾选「保存后跳转」）。')
        else:
            lines.append('• 直播间网址：未绑定（留空）。')
        try:
            messagebox.showinfo('已保存直播间设置', '\n'.join(lines), parent=self)
        except Exception:
            pass
        self.destroy()


class AssistantWindow(tk.Toplevel):
    """追投助手（已集成进本软件扩展的「千川追投批量助手」）：选择直播间所在浏览器，
    打开完整工作台（账户看板 / 任务记录 / 素材搜索 / 追投队列 / 流速监控 / 日志 / 设置 / 数据备份）
    或打开 / 收起该浏览器当前千川页面的「追投」悬浮面板。"""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.title('追投助手 · 千川追投批量助手')
        apply_icon(self)
        self.configure(bg=BG)
        self.transient(parent)
        self.resizable(False, False)
        self._build()
        self.update_idletasks()
        w = 820
        h = max(360, min(self.winfo_reqheight(), 760))
        _center_popup(self, parent, w, h)
        self.protocol('WM_DELETE_WINDOW', self.destroy)
        self.bind('<Escape>', lambda e: self.destroy())

    def _build(self):
        wrap = tk.Frame(self, bg=BG)
        wrap.pack(fill='both', expand=True, padx=22, pady=(18, 10))
        tk.Label(wrap, text='追投助手 · 千川追投批量助手', font=(F_UI, 13, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
        tk.Label(wrap, text='同事做的「千川追投批量助手」已合并进本软件的浏览器扩展，不用再单独安装。\n'
                            '助手的数据（任务记录、追投队列、流速监控等）保存在每个浏览器各自的扩展里：\n'
                            '请选择直播间所在浏览器，再打开完整工作台或页面上的「追投」悬浮面板。',
                 font=(F_UI, 9), fg=MUTED, bg=BG, justify='left', wraplength=760).pack(anchor='w', pady=(3, 10))

        b1 = tk.Frame(wrap, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        b1.pack(fill='both', expand=True)
        inner = tk.Frame(b1, bg=SURFACE)
        inner.pack(fill='both', expand=True, padx=12, pady=10)
        rows = []
        with lock:
            now = time.time()
            for k, m in store['monitors'].items():
                if not isinstance(m, dict):
                    continue
                bid = str(m.get('browser_id') or '')
                rows.append({
                    'key': k,
                    'label': mon_display(m) or '未命名直播间',
                    'profile': str(m.get('profile_name') or '') or ('浏览器 ' + (bid[-6:] or '-')),
                    'online': mon_is_online(m, now),
                    'ext': str(m.get('ext_ver') or ''),
                    'acct': str(m.get('acct') or ''),
                })
        rows.sort(key=lambda r: (0 if r['online'] else 1, r['label'], r['profile']))
        if not rows:
            tk.Label(inner, text='还没有已保存的直播间。先在浏览器打开千川后台「投放管理 → 调控」页并启用本扩展，软件会自动识别直播间。',
                     font=(F_UI, 9), fg=DIM, bg=SURFACE, justify='left', wraplength=720).pack(anchor='w')
        for r in rows:
            self._row(inner, r)

        self.status_l = tk.Label(self, text='', font=(F_UI, 9), fg=MUTED, bg=BG, anchor='w')
        self.status_l.pack(fill='x', padx=22, pady=(4, 2))
        brow = tk.Frame(self, bg=BG)
        brow.pack(fill='x', padx=22, pady=(0, 16))
        _mini_btn(brow, '关闭', self.destroy).pack(side='right')
        tk.Label(brow, text='也可以直接在千川页面右下角点「追投」小球，或点浏览器工具栏的扩展图标。',
                 font=(F_UI, 8), fg=DIM, bg=BG).pack(side='left')

    def _row(self, parent, r):
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill='x', pady=4)
        # 先占住右侧按钮，避免文字把它挤出边界
        b2 = _mini_btn(row, '页面追投面板', lambda rr=r: self._act('toggle', rr))
        b2.pack(side='right', padx=(6, 2))
        b1 = _mini_btn(row, '完整工作台', lambda rr=r: self._act('open', rr))
        b1.pack(side='right', padx=(6, 0))
        txt = tk.Frame(row, bg=SURFACE)
        txt.pack(side='left', fill='x', expand=True)
        l1 = tk.Frame(txt, bg=SURFACE)
        l1.pack(fill='x')
        tk.Label(l1, text=r['label'][:30], font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(side='left')
        tk.Label(l1, text=' 在线 ' if r['online'] else ' 离线 ', font=(F_UI, 8),
                 fg=('#1F7A4D' if r['online'] else DIM), bg=('#E8F7EF' if r['online'] else SURFACE2),
                 padx=3).pack(side='left', padx=(6, 0))
        if r['ext']:
            tk.Label(l1, text='  扩展 %s' % r['ext'], font=(F_UI, 8), fg=DIM, bg=SURFACE).pack(side='left')
        tk.Label(txt, text='浏览器：%s' % r['profile'], font=(F_UI, 8), fg=MUTED, bg=SURFACE,
                 anchor='w').pack(anchor='w')
        self._rows = getattr(self, '_rows', [])
        self._rows.append(r)

    def _set_status(self, text, warn=False):
        try:
            self.status_l.configure(text=text, fg=(ACCENT_D if warn else '#2F6F4F'))
        except Exception:
            pass

    def _act(self, kind, r):
        key = r.get('key') or ''
        with lock:
            m = store['monitors'].get(key)
            online = bool(m and mon_is_online(m))
        if not online:
            self._set_status('⚠「%s」的浏览器当前不在线 —— 先打开它（或在里面刷新千川页面）后再打开追投助手。' % r.get('label'), warn=True)
            return
        cmd, msg = self.app.assistant_action(kind, key)
        if cmd is None:
            self._set_status('⚠ ' + (msg or '发送失败'), warn=True)
            return
        if kind == 'open':
            self._set_status('已发送指令 #%d：%s 的浏览器将打开「追投工作台」（已打开会直接切过去）'
                             % (cmd['seq'], r.get('profile')))
        else:
            self._set_status('已发送指令 #%d：%s 的浏览器将打开 / 收起当前千川页面的「追投」面板'
                             % (cmd['seq'], r.get('profile')))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('千川调控预算监控')
        apply_icon(self)
        # 固定每次打开都为同一尺寸（与截图一致，完整显示账号卡片 / 统计 / 规则 / 预警列表）
        self.geometry('1240x1766')
        self.minsize(1060, 780)
        self.configure(bg=BG)
        self.alert_win = None
        self.orange_win = None
        self._orange_key = ''
        self.settings_win = None
        store['cmd_seq'] = int(time.time() * 1000)   # 序号用毫秒时间戳起算，重启后扩展也不会漏指令
        load_snapshot()
        self.protocol('WM_DELETE_WINDOW', self.quit_app)
        self._dark_titlebar()
        self._style()
        self.build()
        self.after(200, self.drain)
        self.after(1000, self.tick)
        self.after(900, self._asst_tick)
        threading.Thread(target=serve, daemon=True).start()
        self.after(420, self._initial_sync)
        self.after(2500, self._startup_update_check)
        log('等待扩展推送 · 每 5 分钟自动刷新采集 · 当前版本 v%s' % APP_VERSION)

    def _initial_sync(self):
        """窗口显示后：请扩展立刻上报一次（只读采集）；运行日志小窗不自动打开，点「运行日志」才显示。"""
        try:
            request_report()
        except Exception:
            write_crash_log('request_report://n' + traceback.format_exc())

    def toggle_log(self):
        if self.log_win.visible:
            self.log_win.hide()
        else:
            self.log_win.open_beside()

    def report_callback_exception(self, exc, val, tb):
        """界面回调里的异常只记日志，不让主窗口闪退。"""
        text = ''.join(traceback.format_exception(exc, val, tb))
        write_crash_log('UI 回调异常：\n' + text)
        try:
            log('界面操作出错：%s（详见 monitor_error.log）' % val)
        except Exception:
            pass

    def _dark_titlebar(self):
        """Windows 11：把系统标题栏染成同色，避免白色割裂"""
        self.after(200, self._apply_dwm)

    def _apply_dwm(self):
        try:
            hwnd = ctypes.windll.user32.GetAncestor(self.winfo_id(), 2)  # GA_ROOT
            dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
            dwm(hwnd, 20, ctypes.byref(ctypes.c_int(0)), 4)   # 浅色标题栏
            caption = ctypes.c_uint32(0x00F9F8F6) # COLORREF = 0x00BBGGRR for #F6F8F9
            textc = ctypes.c_uint32(0x0030241B)   # #1B2430
            dwm(hwnd, 35, ctypes.byref(caption), 4)
            dwm(hwnd, 36, ctypes.byref(textc), 4)
        except Exception:
            pass

    def _style(self):
        st = ttk.Style()
        try:
            st.theme_use('clam')
        except tk.TclError:
            pass
        st.configure('Q.Treeview', background=SURFACE, fieldbackground=SURFACE,
                     foreground=TEXT, borderwidth=0, rowheight=36,
                     font=(F_UI, 10))
        st.configure('Q.Treeview.Heading', background=SURFACE, foreground=MUTED,
                     borderwidth=0, relief='flat', font=(F_UI, 9))
        st.map('Q.Treeview', background=[('selected', SELECT_BG)],
               foreground=[('selected', TEXT)])
        try:
            st.layout('Q.Treeview', [('Q.Treeview.treearea', {'sticky': 'nswe'})])
        except tk.TclError:
            pass
        st.configure('Q.Vertical.TScrollbar', background='#DFE4EA', troughcolor=SURFACE,
                     bordercolor=SURFACE, arrowcolor=MUTED, gripcount=0,
                     lightcolor=SURFACE, darkcolor=SURFACE)
        st.map('Q.Vertical.TScrollbar', background=[('active', '#C9D0D9')])

    def _header_single(self, dot_fg, text, text_fg):
        """右上角只显示一个状态图标（全部在线 / 全部掉线 / 预警暂停 / 未连接）。"""
        self.dot_off.pack_forget()
        self.status_off.pack_forget()
        self.dot.configure(fg=dot_fg)
        self.status.configure(text=text, fg=text_fg)

    def _header_split(self, online_n, offline_n):
        """右上角分开显示在线 / 掉线：绿点 ● = 在线，红点 ● = 掉线，一眼区分。"""
        self.dot.configure(fg=(GREEN if online_n > 0 else DIM))
        self.status.configure(text='%d 在线' % online_n, fg=(TEXT if online_n > 0 else MUTED))
        if not self.dot_off.winfo_ismapped():
            self.dot_off.pack(side='left', padx=(16, 5))
            self.status_off.pack(side='left')
        self.dot_off.configure(fg=(ACCENT if offline_n > 0 else DIM))
        self.status_off.configure(text='%d 掉线' % offline_n,
                                  fg=(ACCENT_D if offline_n > 0 else DIM))

    def build(self):
        # 顶部品牌区
        head = tk.Frame(self, bg=BG)
        head.pack(fill='x', padx=30, pady=(20, 14))
        mark = tk.Frame(head, bg=BRAND, width=8, height=30)
        mark.pack(side='left', padx=(0, 14))
        titles = tk.Frame(head, bg=BG)
        titles.pack(side='left')
        tk.Label(titles, text='千川调控预算监控', font=(F_UI, 19, 'bold'),
                 fg=TEXT, bg=BG).pack(anchor='w')
        tk.Label(titles, text='清爽看板 · 多直播间实时预警', font=(F_UI, 9), fg=MUTED, bg=BG).pack(anchor='w', pady=(3, 0))

        self.pill = Card(head, radius=18, fill=SURFACE2, pad=12, height=38, width=430)
        self.pill.pack(side='right')
        pb = self.pill.body
        # 右上角连接状态：在线（绿点 ●）与掉线（红点 ●）分开显示，颜色 + 文案都区分
        self.dot = tk.Label(pb, text='●', font=(F_NUM, 10), fg=GREEN, bg=SURFACE2)
        self.dot.pack(side='left', padx=(2, 5))
        self.status = tk.Label(pb, text='等待数据', font=(F_UI, 10),
                               fg=TEXT, bg=SURFACE2)
        self.status.pack(side='left')
        self.dot_off = tk.Label(pb, text='●', font=(F_NUM, 10), fg=ACCENT, bg=SURFACE2)
        self.status_off = tk.Label(pb, text='', font=(F_UI, 10), fg=ACCENT_D, bg=SURFACE2)
        self.clock = tk.Label(pb, text='', font=(F_NUM, 9), fg=MUTED, bg=SURFACE2)
        self.clock.pack(side='right', padx=(10, 2))
        for wdg in (pb, self.dot, self.status, self.dot_off, self.status_off, self.clock):
            wdg.configure(cursor='hand2')
            wdg.bind('<Button-1>', lambda e: self.show_help())

        # 监控账号区标题 + 「⟳ 立即刷新」/「＋ 添加账号」（已保存账号一直保留，可删除 / 未打开可开始监控）
        acc_head = tk.Frame(self, bg=BG)
        acc_head.pack(fill='x', padx=30, pady=(0, 8))
        tk.Label(acc_head, text='监控账号', font=(F_UI, 11, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        # 先占住右侧按钮，避免提示文字过长把按钮挤出窗口
        Btn(acc_head, '＋ 添加账号', self.open_add_dialog, width=8).pack(side='right')
        # 手动刷新：点一下立刻让各在线浏览器的扩展 F5 刷新监控页再采集上报，不用等 5 分钟一次的自动刷新
        self.refresh_btn = Btn(acc_head, '⟳ 立即刷新', self.manual_refresh, width=9)
        self.refresh_btn.pack(side='right', padx=(0, 8))
        # 自动更新扩展：通知各浏览器的扩展自行重载（读取磁盘上的最新版扩展文件），不用逐个点刷新图标
        self.ext_btn = Btn(acc_head, '⟳ 自动更新扩展', self.auto_update_extensions, width=11)
        self.ext_btn.pack(side='right', padx=(0, 8))
        # 一键识别：扫描本机装了本扩展的浏览器个人资料，并请它们扫描当前打开的千川网页来区分直播间
        self.scan_btn = Btn(acc_head, '🔍 一键识别', self.scan_browsers_identify, width=8)
        self.scan_btn.pack(side='right', padx=(0, 8))
        self._ext_update = None      # 正在进行的自动更新任务状态（见 auto_update_extensions）
        self._ext_gen = 0            # 自动更新轮次编号：旧轮次的回调自动作废
        self._ext_update_at = 0
        self.acc_hint = tk.Label(acc_head, text='',
                                 font=(F_UI, 9), fg=MUTED, bg=BG)
        self.acc_hint.pack(side='left', padx=(10, 0))

        # 多直播间 / 多浏览器 独立监控卡（打开即可见；每个浏览器一个直播间）
        self.ov = tk.Frame(self, bg=BG)
        self.ov.pack(fill='x', padx=30, pady=(0, 12))
        self.mon_cards = {}
        self._mon_keys = None
        self._mon_cols = 0
        self._mon_sig = ''


        # 统计卡片
        stats = tk.Frame(self, bg=BG)
        stats.pack(fill='x', padx=30, pady=(0, 12))
        for i in range(6):
            stats.grid_columnconfigure(i, weight=1)
        self.stat_labels = {}
        self.stat_hints = {}
        for i, (key, name, hint) in enumerate([
            ('rooms', '监控直播间', '在线/总数'),
            ('plans', '发现计划', 'PLANS'),
            ('rows', '调控任务', 'TASKS'),
            ('orange', '橙色预警', '预算/ROI'),
            ('red', '红色预警', '预算/ROI'),
            ('rebuild', '推荐重建', '流速↓'),
        ]):
            c = Card(stats, height=126, pad=14)
            c.grid(row=0, column=i, sticky='nsew', padx=(0 if i == 0 else 12, 0))
            b = c.body
            hl = tk.Label(b, text='%s · %s' % (name, hint), font=(F_UI, 8), fg=MUTED,
                          bg=SURFACE)
            hl.pack(anchor='w')
            self.stat_hints[key] = hl
            v = tk.Label(b, text='—', font=(F_NUM, 21, 'bold'), fg=TEXT, bg=SURFACE)
            v.pack(anchor='w', pady=(4, 0))
            self.stat_labels[key] = v
        self.stat_labels['orange'].configure(fg=ORANGE)
        self.stat_labels['red'].configure(fg=ACCENT)
        self.stat_labels['rooms'].configure(fg=GREEN)
        self.stat_labels['rebuild'].configure(fg=FLOW_TAG_COLOR)

        # 预警规则卡片：规则设置全部归类到「⚙ 设置」窗口（预算规则 / ROI 规则 / 通用设置 / 版本与更新）
        cfg = Card(self, height=134, pad=12)
        cfg.pack(fill='x', padx=30, pady=(0, 12))
        b = cfg.body
        row1 = tk.Frame(b, bg=SURFACE)
        row1.pack(fill='x')
        tk.Label(row1, text='预警规则', font=(F_UI, 11, 'bold'), fg=TEXT,
                 bg=SURFACE).pack(side='left')
        self.update_badge = tk.Label(row1, text='', font=(F_UI, 10, 'bold'), fg=ACCENT_D,
                                     bg=SURFACE, cursor='hand2')
        self.update_badge.bind('<Button-1>', lambda e: self.open_settings('update'))
        self._rule_hint = tk.Label(row1, text='',
                                   font=(F_UI, 8), fg=DIM, bg=SURFACE)
        self._rule_hint.pack(side='left', padx=(12, 0))
        self.settings_btn = Btn(row1, '⚙ 设置', self.open_settings, primary=True, width=6)
        self.settings_btn.pack(side='right')
        Btn(row1, '预览预警', self.test_alert, width=5).pack(side='right', padx=(0, 8))

        row2 = tk.Frame(b, bg=SURFACE)
        row2.pack(fill='x', pady=(8, 0))
        self.rule_label = tk.Label(row2, text=rules_brief(), font=(F_UI, 8), fg=MUTED,
                                   bg=SURFACE, anchor='w', justify='left')
        self.rule_label.pack(side='left', fill='x', expand=True, padx=(0, 10))

        # 主体：预警 / 接近阈值列表（整行铺满，运行日志已独立为小窗）
        main = tk.Frame(self, bg=BG)
        main.pack(fill='both', expand=True, padx=30, pady=(0, 12))
        listc = Card(main, pad=18)
        listc.pack(fill='both', expand=True)
        lb = listc.body
        lh = tk.Frame(lb, bg=SURFACE)
        lh.pack(fill='x', pady=(2, 12))
        tk.Label(lh, text='各直播间预警任务（预算档位 / 占比 / 调控支付ROI）', font=(F_UI, 12, 'bold'),
                 fg=TEXT, bg=SURFACE).pack(side='left')
        self.go_btn = Btn(lh, '去改预算 →', self.jump_selected, primary=True)
        self.go_btn.pack(side='right')
        self.list_hint = tk.Label(lh, text='', font=(F_UI, 9),
                                  fg=DIM, bg=SURFACE)
        self.list_hint.pack(side='right', padx=(0, 12))
        hairline(lb, LINE).pack(fill='x', pady=(0, 8))
        cols = ('直播间', '任务', '预算', '消耗', '占比', 'ROI', '余额', '流速', '触发规则')
        tw = tk.Frame(lb, bg=SURFACE)
        tw.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(tw, columns=cols, show='headings', style='Q.Treeview',
                                 selectmode='browse')
        for c, w, a in zip(cols, (108, 196, 82, 82, 64, 50, 84, 70, 215),
                           ('w', 'w', 'center', 'center', 'center', 'center', 'center', 'center', 'w')):
            self.tree.heading(c, text=c)
            self.tree.column(c, width=w, minwidth=56 if c not in ('任务', '触发规则') else 110,
                             anchor=a, stretch=True)
        self.tree_sb = ttk.Scrollbar(tw, orient='vertical', command=self.tree.yview,
                                     style='Q.Vertical.TScrollbar')
        self.tree.configure(yscrollcommand=self.tree_sb.set)
        self.tree_sb.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.bind('<Double-Button-1>', self.on_tree_double)
        self.tree_rows = {}
        self.tree.tag_configure('red', background='#FDECEC', foreground=ACCENT_D)
        self.tree.tag_configure('orange', background=ORANGE_BG, foreground=ORANGE_D)
        self.tree.tag_configure('near', background='#FAFBFC', foreground=MUTED)
        self.tree.tag_configure('rebuild', background=FLOW_TAG_BG, foreground=FLOW_TAG_COLOR)

        # 底部
        hairline(self, LINE).pack(fill='x', padx=30)
        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill='x', padx=30, pady=10)
        tk.Label(bottom, text='v%s  ·  数据仅在本机流转  ·  扩展复用现有登录态，无需重新登录' % APP_VERSION,
                 font=(F_UI, 9), fg=DIM, bg=BG).pack(side='left')
        Btn(bottom, '退出', self.quit_app, width=6).pack(side='right')
        Btn(bottom, '使用说明', self.show_help, width=8).pack(side='right', padx=(0, 8))
        self.log_btn = Btn(bottom, '运行日志', self.toggle_log, width=8)
        self.log_btn.pack(side='right', padx=(0, 8))

        self.log_win = LogWindow(self)

    def _reset_refresh_btn(self):
        try:
            btn = getattr(self, 'refresh_btn', None)
            if btn is not None:
                btn.configure(text='⟳ 立即刷新')
        except Exception:
            pass

    def manual_refresh(self):
        """「⟳ 立即刷新」：不等每 5 分钟一次的自动采集，立刻请各在线浏览器的扩展先 F5 刷新
        监控页再采集上报一次（与定时轮次同一套流程：刷新后自动切到今天 + 调控中再读取）。"""
        now = time.time()
        if now - float(getattr(self, '_manual_refresh_at', 0) or 0) < 2.0:
            return
        self._manual_refresh_at = now
        with lock:
            _on = [m for m in store['monitors'].values() if mon_is_online(m, now)]
            online_n = len(set(str(m.get('browser_id') or '') for m in _on))
            total = len(store['monitors'])
        try:
            request_report(refresh=True)
        except Exception:
            write_crash_log('manual_refresh://n' + traceback.format_exc())
        if online_n:
            log('手动刷新：已通知 %d 个在线浏览器先 F5 刷新监控页再采集上报（约 10~25 秒后更新，不用等 5 分钟）'
                % online_n)
        else:
            log('手动刷新：当前没有在线的浏览器扩展%s——请确认对应浏览器开着、扩展已启用并停在千川调控页'
                % (('（已保存 %d 个账号）' % total) if total else ''))
        try:
            btn = getattr(self, 'refresh_btn', None)
            if btn is not None:
                btn.configure(text='⟳ 刷新中…')
                self.after(20000, self._reset_refresh_btn)
        except Exception:
            pass
        self.refresh()

    def auto_update_extensions(self):
        """「⟳ 自动更新扩展」：通知每个绑定账号的浏览器扩展立刻从磁盘重载到最新版，
        然后逐个核对扩展上报的版本号（扩展 1.9.8+ 每次上报都带 extVer）：
          · 自动重载成功的 → 日志逐个打 ✓；
          · 还是旧版扩展（旧版不认识重载指令，无法远程更新）→ 自动在对应浏览器打开
            chrome://extensions 扩展管理页，只需点一下卡片上的刷新图标（↻），
            软件会持续观察并自动识别，以后更新就全自动了。"""
        now = time.time()
        if now - float(getattr(self, '_ext_update_at', 0) or 0) < 4.0:
            return
        self._ext_update_at = now
        exp = ext_expected_version()
        with lock:
            targets = []
            offline = []
            seen = set()
            for k, m in store['monitors'].items():
                b = str(m.get('browser_id') or '').strip()
                if not b or b in seen:
                    continue
                seen.add(b)
                t = {'key': k, 'bid': b,
                     'label': mon_display(m) or m.get('name') or b,
                     'ver': str(m.get('ext_ver') or ''),
                     'ua': str(m.get('ua') or '')}
                # 离线浏览器（已关闭/超过一轮没上报）不参与自动更新，也不要去打开它的浏览器
                if mon_is_online(m, now):
                    targets.append(t)
                else:
                    offline.append(t)
        try:
            bids = enqueue_extension_reload([t['bid'] for t in targets])
            with lock:
                seqs = dict(store.get('ext_reload_seq') or {})
        except Exception:
            write_crash_log('auto_update_extensions:\n' + traceback.format_exc())
            bids, seqs = [], {}
        btn = getattr(self, 'ext_btn', None)
        if offline:
            log('自动更新扩展：%d 个绑定浏览器当前离线/未上报，已跳过（不会自动打开它们的浏览器）：%s'
                % (len(offline), '、'.join(t['label'] for t in offline)))
        if not targets or not bids:
            if btn is not None:
                btn.configure(text=('⚠ 没有在线浏览器可更新' if offline else '⚠ 没有可更新的浏览器'))
                self.after(2500, self._reset_ext_btn)
            log('自动更新扩展：当前没有在线浏览器可下发更新；请先打开需要更新的浏览器再点此按钮')
            self.refresh()
            return
        # 每个在线浏览器都重新下发一次重载：即使卡片上显示的版本号已是最新，也让扩展从磁盘重新加载
        # 一次（修复个别浏览器读到的还是旧代码、但版本号已变的情况）；重载后扩展会立刻上报 /hello 版本
        already = []
        pending = {t['bid']: t for t in targets}
        self._ext_gen = int(getattr(self, '_ext_gen', 0) or 0) + 1
        gen = self._ext_gen
        st = {'gen': gen, 'start': now, 'exp': exp, 'targets': targets,
              'pending': pending, 'ok': {t['bid']: t for t in already},
              'offline_n': len(offline),
              'seqs': seqs, 'stale_opened': set(),
              'kicks': [2.0, 4.5, 7.5, 11.0, 15.0, 19.0], 'watch_until': 0,
              'watch_kick': 0.0}
        self._ext_update = st
        if btn is not None:
            btn.configure(text='⟳ 更新中 %d/%d' % (len(already), len(targets)))
        log('自动更新扩展：目标版本 %s，已通知 %d 个在线浏览器重载扩展，正在逐个核对结果…'
            % (exp, len(bids)))
        if already:
            log('自动更新扩展：%d 个在线浏览器已是 %s（无需更新）' % (len(already), exp))
        if not pending:
            self._ext_update = None
            off_n = len(offline)
            if btn is not None:
                if off_n:
                    btn.configure(text='✓ 在线 %d 个已是最新' % len(targets))
                else:
                    btn.configure(text='✓ 全部 %d 个已是最新' % len(targets))
                self.after(4000, self._reset_ext_btn)
            if off_n:
                log('✓ 自动更新完成：%d 个在线浏览器均已是 %s（%d 个离线浏览器已跳过）'
                    % (len(targets), exp, off_n))
            else:
                log('✓ 自动更新完成：%d/%d 个绑定浏览器的扩展均已是 %s' % (len(targets), len(targets), exp))
            self.refresh()
            return
        self.refresh()
        self.after(700, lambda g=gen: self._ext_update_tick(g))

    def _ext_update_pick(self, st):
        """核对 pending 里的浏览器：本次点击后已上报目标版本的，移入 ok 并返回。"""
        exp = st['exp']
        newly = []
        with lock:
            for bid in list(st['pending'].keys()):
                t = st['pending'].get(bid) or {}
                m = store['monitors'].get(t.get('key'))
                if m is None:
                    m = next((x for x in store['monitors'].values()
                              if str(x.get('browser_id') or '') == bid), None)
                if m is None:
                    continue
                if (str(m.get('ext_ver') or '') == exp and
                        float(m.get('ext_ver_ts') or 0) >= st['start'] - 2):
                    st['pending'].pop(bid, None)
                    st['ok'][bid] = t
                    newly.append(t)
        return newly

    def _ext_reload_acked(self, st, bid):
        """该浏览器的扩展是否已经确认收到重载指令（1.9.6+ 的扩展会即时回 ack；
        旧版扩展不认识重载指令，永远不会有 ack）。"""
        seq = (st.get('seqs') or {}).get(bid)
        if seq is None:
            return False
        with lock:
            a = store['acks'].get(str(seq))
        return bool(isinstance(a, dict) and a.get('action') == 'reload_extension')

    def _ext_update_tick(self, gen=None):
        st = getattr(self, '_ext_update', None)
        if not st or (gen is not None and gen != st.get('gen')):
            return
        try:
            now = time.time()
            el = now - st['start']
            for t in self._ext_update_pick(st):
                log('✓ 扩展已更新：%s → %s' % (t['label'], st['exp']))
            kicks = st.get('kicks') or []
            while kicks and el >= kicks[0]:
                kicks.pop(0)
                try:
                    request_report()
                except Exception:
                    pass
            n_all = len(st['ok']) + len(st['pending'])
            btn = getattr(self, 'ext_btn', None)
            if btn is not None and st['pending']:
                btn.configure(text='⟳ 更新中 %d/%d' % (len(st['ok']), n_all))
            # 6 秒后仍没有重载确认（ack）的 → 一定是旧版扩展，立刻打开扩展管理页引导手动刷新一次
            if el >= 6.0:
                due = []
                for bid in st['pending']:
                    if bid in st['stale_opened']:
                        continue
                    if not self._ext_reload_acked(st, bid):
                        due.append(bid)
                if due:
                    self._ext_update_stale(st, due, final=False)
            if st['pending'] and el < 22.0:
                self.after(800, lambda g=st['gen']: self._ext_update_tick(g))
                return
            if st['pending']:
                left = [b for b in st['pending'] if b not in st['stale_opened']]
                self._ext_update_stale(st, left or None, final=True)
                return
            self._ext_update = None
            off_n = int(st.get('offline_n') or 0)
            if btn is not None:
                if off_n:
                    btn.configure(text='✓ 在线 %d 个已更新' % n_all)
                else:
                    btn.configure(text='✓ 全部 %d 个已更新' % n_all)
                self.after(4500, self._reset_ext_btn)
            if off_n:
                log('✓ 自动更新完成：%d 个在线浏览器已更新到 %s（%d 个离线浏览器已跳过，未自动打开）'
                    % (n_all, st['exp'], off_n))
            else:
                log('✓ 自动更新完成：%d/%d 个绑定浏览器的扩展均已更新到 %s' % (n_all, n_all, st['exp']))
            try:
                request_report()
            except Exception:
                pass
        except Exception:
            write_crash_log('_ext_update_tick:\n' + traceback.format_exc())
            self._ext_update = None
            self.after(1500, self._reset_ext_btn)

    def _ext_update_stale(self, st, only_bids=None, final=False):
        """有一部分浏览器没自动更新成功（旧版扩展不认识重载指令）：
        为这些浏览器自动打开 chrome://extensions（各自对应的个人资料窗口），并持续观察结果。"""
        exp = st['exp']
        bids = list(only_bids) if only_bids else list(st['pending'].keys())
        fresh = [st['pending'][b] for b in bids if b in st['pending'] and b not in st['stale_opened']]
        if fresh:
            log('自动更新扩展：%d 个已成功更新到 %s；有 %d 个浏览器未自动生效（里面是旧版扩展，旧版不支持远程重载）'
                % (len(st['ok']), exp, len(fresh)))
            for t in fresh:
                st['stale_opened'].add(t['bid'])
            log('  → 正在为这 %d 个浏览器打开 chrome://extensions 扩展管理页：请点「千川调控预算监控」卡片上的刷新图标（↻）一次'
                % len(fresh))
            log('  （只需手动刷新这一次；升到 %s 后，以后再点「⟳ 自动更新扩展」全部都能自动完成）' % exp)
            try:
                threading.Thread(target=_ext_page_worker, daemon=True,
                                 args=([{'label': t['label'], 'ua': t['ua'], 'bid': t['bid']}
                                        for t in fresh],)).start()
            except Exception:
                pass
        if not fresh and not final:
            return
        btn = getattr(self, 'ext_btn', None)
        if btn is not None and st['pending']:
            btn.configure(text='⚠ %d 个待手动刷新' % len(st['pending']))
        if final:
            st['watch_until'] = time.time() + 300
            st['watch_kick'] = 0.0
            self._ext_update = st
            self.after(2500, lambda g=st['gen']: self._ext_watch_tick(g))

    def _ext_watch_tick(self, gen=None):
        """等待用户给旧版扩展点刷新图标期间：每 2.5 秒核对一次版本（并催新扩展上报），
        全部更新后自动汇总提示。"""
        st = getattr(self, '_ext_update', None)
        if not st or (gen is not None and gen != st.get('gen')) or not st.get('watch_until'):
            return
        try:
            now = time.time()
            for t in self._ext_update_pick(st):
                log('✓ 扩展已更新：%s → %s' % (t['label'], st['exp']))
            n_all = len(st['ok']) + len(st['pending'])
            btn = getattr(self, 'ext_btn', None)
            if not st['pending']:
                self._ext_update = None
                off_n = int(st.get('offline_n') or 0)
                if btn is not None:
                    if off_n:
                        btn.configure(text='✓ 在线 %d 个已更新' % n_all)
                    else:
                        btn.configure(text='✓ 全部 %d 个已更新' % n_all)
                    self.after(5000, self._reset_ext_btn)
                if off_n:
                    log('✓ %d 个在线浏览器的扩展均已更新到 %s（%d 个离线浏览器已跳过，未自动打开）'
                        % (n_all, st['exp'], off_n))
                else:
                    log('✓ 全部 %d 个绑定浏览器的扩展均已更新到 %s，以后可完全自动更新' % (n_all, st['exp']))
                try:
                    request_report()
                except Exception:
                    pass
                return
            if btn is not None:
                btn.configure(text='⚠ %d 个待手动刷新' % len(st['pending']))
            # 每 4 秒催一次上报：刚手动刷新完的浏览器，新扩展会立刻上报版本号被识别
            if now - float(st.get('watch_kick') or 0) >= 4.0:
                st['watch_kick'] = now
                try:
                    request_report()
                except Exception:
                    pass
            if now > st['watch_until']:
                left = '、'.join(t['label'] for t in st['pending'].values())
                log('自动更新扩展：仍有 %d 个浏览器未刷新到 %s（%s）。请到对应浏览器 chrome://extensions 点一下本扩展的刷新图标（↻）；软件保持运行，刷新后会自动识别'
                    % (len(st['pending']), st['exp'], left))
                self._ext_update = None
                self.after(4000, self._reset_ext_btn)
                return
            self.after(2500, lambda g=st['gen']: self._ext_watch_tick(g))
        except Exception:
            write_crash_log('_ext_watch_tick:\n' + traceback.format_exc())
            self._ext_update = None
            self.after(1500, self._reset_ext_btn)

    def _reset_ext_btn(self):
        if getattr(self, '_ext_update', None):
            return
        try:
            self.ext_btn.configure(text='⟳ 自动更新扩展')
        except Exception:
            pass

    def _kick_report_safe(self):
        try:
            request_report()
        except Exception:
            pass

    def apply_general_settings(self, ded_str, paused):
        """设置 → 通用设置 的「应用」：重复提醒间隔 + 暂停全部预警。返回 (ok, msg)。"""
        try:
            d = float(str(ded_str).strip())
        except (TypeError, ValueError):
            log('通用设置无效：重复提醒间隔请输入数字')
            return False, '请输入数字'
        if not math.isfinite(d):
            return False, '请输入数字'
        d = max(0.5, d)
        paused = bool(paused)
        with lock:
            old_d, old_paused = store['dedup_min'], store['paused']
            store['dedup_min'] = d
            store['paused'] = paused
            dirty = (round(d, 4) != round(old_d, 4) or paused != old_paused)
        if dirty:
            try:
                save_snapshot()
            except Exception:
                pass
        log('通用设置已应用 · 重复提醒间隔 %.1f 分钟 · 暂停全部预警=%s' % (d, paused))
        self.refresh()
        return True, '已应用'

    def apply_flow_change(self, note='流速规则已更新'):
        """流速规则新建 / 编辑 / 删除 / 启停后：立即按当天样本重算全部直播间 → 刷新界面并保存。"""
        with lock:
            rules_now = [dict(x) for x in (store.get('flow_rules') or [])]
            _now = time.time()
            for _key, mon in store['monitors'].items():
                try:
                    apply_flow_rules_to_monitor(mon, _now, rules_now)
                except Exception:
                    pass
            rebuild_aggregates()
            _rb_n = len(store.get('rebuilds') or [])
        try:
            save_snapshot()
        except Exception:
            pass
        log('%s · %d 条流速规则 · 当前推荐重建 %d 条' % (note, len(rules_now), _rb_n))
        self.refresh()
        self.refresh_settings_page('flow')

    def save_flow_rule(self, rule):
        with lock:
            lst = [dict(x) for x in (store.get('flow_rules') or []) if isinstance(x, dict)]
            found = False
            for i, x in enumerate(lst):
                if x.get('id') == rule.get('id'):
                    lst[i] = dict(rule)
                    found = True
                    break
            if not found:
                lst.append(dict(rule))
            store['flow_rules'] = lst
        self.apply_flow_change('流速规则已保存：' + flow_rule_desc(rule))

    def delete_flow_rule(self, rid):
        with lock:
            store['flow_rules'] = [x for x in (store.get('flow_rules') or [])
                                   if not (isinstance(x, dict) and x.get('id') == rid)]
        self.apply_flow_change('流速规则已删除')

    def toggle_flow_rule(self, rid):
        on = None
        with lock:
            for x in (store.get('flow_rules') or []):
                if isinstance(x, dict) and x.get('id') == rid:
                    x['enabled'] = not bool(x.get('enabled', True))
                    on = x['enabled']
                    break
        self.apply_flow_change('流速规则已%s' % ('启用' if on else '停用'))

    def apply_alert_fx(self, ring, red_popup, red_focus, orange_popup):
        """设置 → 预警效果：保存开关并立即生效（关闭的提醒方式不再弹出；之后预警按新设置展示）。"""
        new_cfg = sanitize_alert_fx({'red_ring': bool(ring), 'red_popup': bool(red_popup),
                                     'red_focus': bool(red_focus), 'orange_popup': bool(orange_popup)})
        with lock:
            store['alert_fx'] = new_cfg
        try:
            save_snapshot()
        except Exception:
            pass
        try:
            self.close_alert_if_open()
        except Exception:
            pass
        log('预警效果已应用 · 全屏红色提醒=%s · 红色软件弹窗=%s · 自动切浏览器=%s · 橙色弹窗=%s'
            % (new_cfg['red_ring'], new_cfg['red_popup'], new_cfg['red_focus'], new_cfg['orange_popup']))
        self.refresh()
        self.refresh_settings_page('alertfx')
        return True, '已应用'

    def apply_sound_settings(self, click, red_on, red_file, orange_on, orange_file):
        """设置 → 音效设置：校验并保存按键点击音效 / 红橙预警提示音。"""
        for p, nm in ((red_file, '红色预警'), (orange_file, '橙色预警')):
            if p and not os.path.isfile(p):
                return False, '%s音效文件不存在（请重新选择或恢复默认）' % nm
            if p and not str(p).lower().endswith('.wav'):
                return False, '%s音效仅支持 WAV 文件' % nm
        new_cfg = sanitize_sound_cfg({'click': bool(click), 'red_on': bool(red_on),
                                      'red_file': str(red_file or '').strip(),
                                      'orange_on': bool(orange_on),
                                      'orange_file': str(orange_file or '').strip()})
        with lock:
            store['sound_cfg'] = new_cfg
        try:
            save_snapshot()
        except Exception:
            pass
        log('音效设置已应用 · 按键点击音效=%s · 红色提示音=%s（%s） · 橙色提示音=%s（%s）'
            % (new_cfg['click'], new_cfg['red_on'],
               os.path.basename(new_cfg['red_file']) if new_cfg['red_file'] else '系统默认',
               new_cfg['orange_on'],
               os.path.basename(new_cfg['orange_file']) if new_cfg['orange_file'] else '系统默认'))
        return True, '已应用'

    def set_auto_check_update(self, on):
        """设置 → 版本与更新：是否每次启动自动检测新版本。"""
        on = bool(on)
        with lock:
            changed = bool(store.get('auto_check_update', True)) != on
            store['auto_check_update'] = on
        if changed:
            try:
                save_snapshot()
            except Exception:
                pass
            log('启动时自动检测新版本：%s' % ('开' if on else '关'))

    def open_settings(self, page='budget'):
        """「⚙ 设置」：所有规则设置归类到这里（预算规则 / ROI 规则 / 通用设置 / 版本与更新）。"""
        w = getattr(self, 'settings_win', None)
        try:
            if w is not None and w.winfo_exists():
                w.show_page(page)
                w.deiconify()
                w.lift()
                w.focus_force()
                return
        except Exception:
            pass
        try:
            self.settings_win = SettingsWindow(self, self, page)
        except Exception:
            write_crash_log('open_settings:\n' + traceback.format_exc())

    def refresh_settings_page(self, key=None):
        """规则 / 更新状态变化后，刷新已打开的设置窗口（指定 page 或全部已建页面）。"""
        try:
            w = getattr(self, 'settings_win', None)
            if w is not None and w.winfo_exists():
                w.refresh(key)
        except Exception:
            pass

    def open_live_settings(self, key):
        """卡片「设置」：直播间设置（绑定直播间网址保存后跳转 + 同一直播间各浏览器的监控网页列出 / 点击跳转 / 勾选）。"""
        try:
            pages = collect_live_room_pages(key)
            with lock:
                mon = store['monitors'].get(key)
                if not mon:
                    return
                data = {'key': key, 'label': mon_display(mon),
                        'live': live_label(mon), 'name': mon.get('name') or '',
                        'bind_url': mon.get('bind_url') or '',
                        'mon_urls': list(mon.get('mon_urls') or []),
                        'pages': pages}
            LiveRoomSettingsWindow(self, self, data)
        except Exception:
            write_crash_log('open_live_settings:\n' + traceback.format_exc())

    def open_bound_url(self, key, url):
        """直播间设置保存后：让该直播间所在浏览器的扩展打开 / 激活绑定的网址（同网址标签优先；浏览器不在线则按该账号资料启动）。"""
        url = str(url or '').strip()
        if not (url.lower().startswith('http://') or url.lower().startswith('https://')):
            return None
        if 'qianchuan.jinritemai.com' in url:
            url = _today_monitor_url(url)
        now = time.time()
        with lock:
            mon = store['monitors'].get(key)
            if not mon:
                return None
            online = mon_is_online(mon, now)
            ua = mon.get('ua') or ''
            bid = str(mon.get('browser_id') or '')
            pdir = str(mon.get('profile_dir') or '')
            label = mon_display(mon)
            hints = self._open_hints(mon)
            mon_snap = {'key': key, 'browser_id': mon.get('browser_id') or '',
                        'aavid': mon.get('aavid') or '', 'name': mon.get('name') or '',
                        'pages': [dict(p) for p in (mon.get('pages') or [])]}
        cmd = enqueue_open(mon_snap, url, exact=True)
        log('绑定直播间网址 → 跳转：%s · 指令 #%d · %s' % (label, cmd['seq'], url[:90]))
        if online:
            log('已通知该直播间浏览器的扩展跳转到绑定网址（同网址标签直接激活，没有就新开）')
        else:
            log('该直播间浏览器当前不在线：按该账号自己的浏览器个人资料打开绑定网址…')
            threading.Thread(target=self._launch_browser_bg,
                             args=(key, url, ua, label, bid, hints, pdir), daemon=True).start()
        return cmd

    def activate_page(self, browser_id, tab_id, monitor_key='', url='', name=''):
        """直播间设置里点某张被标记的网页：通知该网页所在浏览器切到那个标签并置前（不刷新、不改动页面）。"""
        try:
            tid = int(tab_id)
        except (TypeError, ValueError):
            return None
        cmd = enqueue_activate(tid, browser_id, monitor_key, url, name)
        log('跳转到已标记的监控网页：%s · 浏览器 %s · 标签 #%s · 指令 #%d'
            % (name or (url[:60] if url else '监控网页'), (browser_id or '')[-6:] or '-', tid, cmd['seq']))
        return cmd

    def open_assistant_dialog(self, key=None):
        """主页直播间卡片点击入口：打开该直播间的追投助手（计划扫描 / 重建 / 暂停）。"""
        try:
            if not key:
                with lock:
                    now = time.time()
                    online = [k for k, mm in store['monitors'].items() if isinstance(mm, dict) and mon_is_online(mm, now)]
                    key = (online or list(store['monitors'].keys()) or [''])[0]
            if key:
                assistant_app.open_center(self, sys.modules[__name__], key)
        except Exception:
            write_crash_log('open_assistant_dialog:\n' + traceback.format_exc())

    def assistant_action(self, kind, key):
        """给指定直播间的浏览器发追投助手指令：kind='open' 打开完整工作台，'toggle' 打开 / 收起页面追投面板。"""
        with lock:
            mon = store['monitors'].get(key)
            if not mon:
                return None, '找不到该直播间'
            bid = str(mon.get('browser_id') or '')
            if not mon_is_online(mon):
                return None, '该直播间浏览器当前离线'
            label = mon_display(mon)
        action = 'assistant_open' if kind == 'open' else 'assistant_toggle'
        cmd = enqueue_assistant(action, bid, label)
        if kind == 'open':
            log('追投助手：已通知 %s 的浏览器打开完整工作台 · 指令 #%d' % (label, cmd['seq']))
        else:
            log('追投助手：已通知 %s 的浏览器打开 / 收起页面追投面板 · 指令 #%d' % (label, cmd['seq']))
        return cmd, ''

    def _startup_update_check(self):
        """启动后自动检测一次 GitHub 是否有新版本（后台线程，不阻塞界面；可在设置里关掉）。"""
        try:
            if not store.get('auto_check_update', True):
                log('启动检测更新：已关闭（可在「⚙ 设置 → 版本与更新」重新开启）')
                return
            if start_update_check(manual=False):
                log('启动检测更新：正在检测 GitHub 是否有新版本…')
        except Exception:
            write_crash_log('_startup_update_check:\n' + traceback.format_exc())

    def check_update_manual(self):
        """设置 → 版本与更新 →「立即检测更新」。"""
        ok = start_update_check(manual=True)
        log('正在检测 GitHub 最新版本…' if ok else '正在检测中，请稍候…')
        self.refresh_settings_page('update')

    def on_update_checked(self, ev):
        """后台检测完成：更新提示、刷新设置页；发现新版本时询问是否打开发布页。"""
        manual = bool((ev or {}).get('manual'))
        st, msg = update_state()
        info = get_update_info()
        log('检查更新：' + msg)
        self._render_update_badge()
        self.refresh_settings_page('update')
        try:
            w = getattr(self, 'settings_win', None)
            top = w if (w is not None and w.winfo_exists()) else self
        except Exception:
            top = self
        if st == 'newer':
            url = info.get('html_url') or GITHUB_RELEASES_URL
            try:
                yes = messagebox.askyesno(
                    '发现新版本',
                    '%s\n\n是否打开 GitHub 发布页查看更新说明并下载？\n%s\n\n'
                    '（下载新发布包后解压覆盖即可，已保存的账号、规则都会保留）' % (msg, url),
                    parent=top)
            except Exception:
                yes = False
            if yes:
                self.open_url(url)
        elif manual:
            if st == 'latest':
                messagebox.showinfo('检查更新', msg, parent=top)
            elif st == 'error':
                messagebox.showwarning(
                    '检查更新',
                    msg + '\n\n请检查网络后重试（国内网络访问 GitHub 可能需要代理 / 加速）。',
                    parent=top)

    def _render_update_badge(self):
        """主界面「预警规则」标题旁的新版本提示（只有发现新版本时才显示，点它进「设置 → 版本与更新」）。
        显示时先收起旁边那句灰色说明，避免文字挤在一起被按钮裁掉；恢复「已是最新」后再显示回来。"""
        try:
            st, _msg = update_state()
            hint = getattr(self, '_rule_hint', None)
            if st == 'newer':
                info = get_update_info()
                self.update_badge.configure(text='⬆ 发现新版本 %s · 查看' % (info.get('tag') or ''))
                if not self.update_badge.winfo_ismapped():
                    if hint is not None:
                        self.update_badge.pack(side='left', padx=(12, 0), before=hint)
                    else:
                        self.update_badge.pack(side='left', padx=(12, 0))
                if hint is not None:
                    hint.pack_forget()
            else:
                self.update_badge.pack_forget()
                if hint is not None and not hint.winfo_ismapped():
                    hint.pack(side='left', padx=(12, 0))
        except Exception:
            pass

    def open_url(self, url):
        """用系统默认浏览器打开链接（GitHub 发布页 / 下载地址）。"""
        try:
            webbrowser.open(str(url))
            return True
        except Exception:
            write_crash_log('open_url(%s):\n%s' % (url, traceback.format_exc()))
            return False

    def test_alert(self, auto_close_ms=20000):
        demo = [
            {'name': '【预览】20261217_素材追投_示例', 'id': 'TEST001', 'budget': 1100.0, 'cost': 836.0,
             'plan': '', 'page': '', 'live': '示例直播间 A', 'account': '示例千川户', 'monitor': 'demo'},
            {'name': '【预览】另一条计划任务', 'id': 'TEST002', 'budget': 300.0, 'cost': 228.0,
             'plan': '', 'page': '', 'live': '示例直播间 B', 'account': '示例千川户', 'monitor': 'demo'},
        ]
        # 用当前规则实时算示例任务的触发规则标签，改完规则后预览也同步变化
        classify(demo, store['warn_orange'], store['warn_red'])
        self.pop_alert(demo)
        log('已弹出预览红色全屏预警（示例数据，非真实命中）')
        if auto_close_ms:
            self.after(auto_close_ms, self.close_alert_if_open)

    def save_roi_rule(self, rule):
        """新增 / 更新一条 ROI 规则并立即重算。"""
        with lock:
            lst = [dict(x) for x in (store.get('roi_rules') or []) if isinstance(x, dict)]
            found = False
            for i, x in enumerate(lst):
                if x.get('id') == rule.get('id'):
                    lst[i] = dict(rule)
                    found = True
                    break
            if not found:
                lst.append(dict(rule))
            store['roi_rules'] = lst
        self.apply_roi_change('ROI 规则已保存：' + roi_rule_desc(rule))

    def delete_roi_rule(self, rid):
        with lock:
            store['roi_rules'] = [x for x in (store.get('roi_rules') or [])
                                  if not (isinstance(x, dict) and x.get('id') == rid)]
        self.apply_roi_change('ROI 规则已删除')

    def toggle_roi_rule(self, rid):
        on = None
        with lock:
            for x in (store.get('roi_rules') or []):
                if isinstance(x, dict) and x.get('id') == rid:
                    x['enabled'] = not bool(x.get('enabled', True))
                    on = x['enabled']
                    break
        self.apply_roi_change('ROI 规则已%s' % ('启用' if on else '停用'))

    def apply_roi_change(self, note='ROI 规则已更新'):
        """ROI 规则变化后：立即按新规则重算各直播间预警并刷新界面。"""
        with lock:
            o, r = store['warn_orange'], store['warn_red']
            rules_now = [dict(x) for x in (store.get('rules') or [])]
            for key, mon in store['monitors'].items():
                rows = mon.get('rows') or []
                if rows:
                    r_hits, o_hits = classify(rows, o, r, rules_now)
                    mon['hits'] = r_hits
                    mon['orange'] = o_hits
            rebuild_aggregates()
            hits_list = [dict(x) for x in store['hits']]
            red_pct = store['warn_red']
        try:
            save_snapshot()
        except Exception:
            pass
        try:
            self.rule_label.configure(text=rules_brief())
        except Exception:
            pass
        log(note)
        if not hits_list:
            self.close_alert_if_open()
        elif self.alert_win is not None:
            try:
                self.alert_win.update_hits(hits_list, red_pct)
            except Exception:
                pass
        self.refresh()
        self.refresh_settings_page('roi')
        try:
            request_report()
        except Exception:
            pass

    def apply_rules_change(self, note='规则已更新'):
        """规则新建 / 编辑 / 删除后：立即重算全部直播间、持久化、通知扩展重新采集并刷新界面。"""
        clears = []
        with lock:
            sync_warn_from_base()
            rules_now = [dict(x) for x in (store.get('rules') or [])]
            o, r = store['warn_orange'], store['warn_red']
            for key, mon in store['monitors'].items():
                rows = mon.get('rows') or []
                had = bool(mon.get('hits') or mon.get('hl_key') or mon.get('last_alert_key'))
                if rows:
                    r_hits, o_hits = classify(rows, o, r, rules_now)
                    mon['hits'] = r_hits
                    mon['orange'] = o_hits
                mon['last_alert_key'] = ''
                mon['last_alert_at'] = 0
                mon['hl_key'] = ''
                if had:
                    clears.append((key, mon.get('browser_id') or ''))
            rebuild_aggregates()
            hits_list = [dict(x) for x in store['hits']]
            red_pct = store['warn_red']
        for key, bid0 in clears:
            try:
                enqueue_clear(bid0, key)
            except Exception:
                pass
        try:
            save_snapshot()
        except Exception:
            pass
        self.refresh_settings_page('budget')
        try:
            self.rule_label.configure(text=rules_brief())
        except Exception:
            pass
        log('%s · 当前规则：%s'
            % (note, '；'.join(rule_line_short(x) for x in rules_now) or '无（所有任务不预警）'))
        if clears:
            log('规则变更后已清除 %d 个直播间的旧高亮标记，下一次上报按新规则重新判断' % len(clears))
        if not hits_list:
            self.close_alert_if_open()
        elif self.alert_win is not None:
            try:
                self.alert_win.update_hits(hits_list, red_pct)
            except Exception:
                write_crash_log('rules alert sync://n' + traceback.format_exc())
        self.refresh()
        try:
            request_report()
        except Exception:
            pass

    def show_help(self):
        """所有说明 / 关于已统一放到「⚙ 设置 → 使用说明」。"""
        try:
            self.open_settings('about')
        except Exception:
            pass


    def jump_and_mark(self, row, alert=None):
        """点击去改预算：关闭预警 → 登记指令（带监控标签 tab_id）→ 由该直播间的扩展
        直接切到监控的调控计划列表标签、保持最大化并圈选；不再用系统 API 拉窗口/改窗口状态。"""
        cmd = enqueue_command(row, action='focus', maximized=True)
        if alert is not None:
            alert.close()
        elif self.alert_win is not None:
            self.alert_win.close()
        name = row.get('name') or row.get('id') or '未命名任务'
        log('去改预算 #%d · %s · 余额 %s'
            % (cmd['seq'], name, ('%.2f' % row['balance']) if row.get('balance') is not None else '—'))
        log('已通知该直播间扩展：切到监控的调控计划列表标签并保持最大化 · 指令 #%d' % cmd['seq'])
        threading.Thread(target=_watch_jump, args=(cmd['seq'], name), daemon=True).start()

    def jump_selected(self):
        sel = self.tree.selection()
        row = self.tree_rows.get(sel[0]) if sel else None
        if row is None:
            kids = self.tree.get_children()
            row = self.tree_rows.get(kids[0]) if kids else None
        if row is None:
            log('暂无可跳转的命中任务')
            return
        self.jump_and_mark(row)

    def on_tree_double(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        row = self.tree_rows.get(sel[0])
        if row:
            self.jump_and_mark(row)

    # ── 顶部：每个已保存账号 / 直播间 一张独立监控卡 ──────────
    def _make_monitor_card(self, m):
        key = m['key']
        card = Card(self.ov, height=212, pad=14, radius=14)
        b = card.body
        top = tk.Frame(b, bg=SURFACE)
        top.pack(fill='x')
        dot = tk.Label(top, text='●', font=(F_NUM, 9), fg=DIM, bg=SURFACE)
        dot.pack(side='left', padx=(0, 6))
        live = tk.Label(top, text='—', font=(F_UI, 12, 'bold'), fg=TEXT, bg=SURFACE, cursor='hand2')
        live.pack(side='left')
        live.bind('<Button-1>', lambda e, k=key: self.open_assistant_dialog(k))
        pill = tk.Label(top, text='', font=(F_UI, 8, 'bold'), fg=MUTED, bg=SURFACE2, padx=5, pady=1)
        pill.pack(side='left', padx=(8, 0))
        del_l = tk.Label(top, text='删除', font=(F_UI, 8), fg=DIM, bg=SURFACE,
                         padx=4, pady=1, cursor='hand2')
        del_l.pack(side='right')
        del_l.bind('<Button-1>', lambda e, k=key: self.delete_account(k))
        del_l.bind('<Enter>', lambda e, w=del_l: w.configure(fg=ACCENT_D))
        del_l.bind('<Leave>', lambda e, w=del_l: w.configure(fg=DIM))
        set_l = tk.Label(top, text='设置', font=(F_UI, 8), fg=DIM, bg=SURFACE,
                         padx=4, pady=1, cursor='hand2')
        set_l.pack(side='right')
        set_l.bind('<Button-1>', lambda e, k=key: self.open_live_settings(k))
        set_l.bind('<Enter>', lambda e, w=set_l: w.configure(fg=TEXT))
        set_l.bind('<Leave>', lambda e, w=set_l: w.configure(fg=DIM))
        ren_l = tk.Label(top, text='✎ 改名', font=(F_UI, 8), fg=BRAND_D, bg=SURFACE,
                         padx=4, pady=1, cursor='hand2')
        ren_l.pack(side='right')
        ren_l.bind('<Button-1>', lambda e, k=key: self.rename_account(k))
        ren_l.bind('<Enter>', lambda e, w=ren_l: w.configure(fg=BRAND))
        ren_l.bind('<Leave>', lambda e, w=ren_l: w.configure(fg=BRAND_D))
        state = tk.Label(top, text='', font=(F_UI, 9), fg=MUTED, bg=SURFACE)
        state.pack(side='right', padx=(0, 8))

        mid = tk.Frame(b, bg=SURFACE)
        mid.pack(fill='x', pady=(7, 0))
        left = tk.Frame(mid, bg=SURFACE)
        left.pack(side='left')
        nmrow = tk.Frame(left, bg=SURFACE)
        nmrow.pack(anchor='w')
        acct = tk.Label(nmrow, text='—', font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE)
        acct.pack(side='left')
        mode = tk.Label(nmrow, text='', font=(F_UI, 8, 'bold'), fg=ACCENT_D, bg='#FDECEC', padx=5, pady=1)
        mode.pack(side='left', padx=(8, 0))
        aavid_l = tk.Label(left, text='', font=(F_UI, 8), fg=DIM, bg=SURFACE)
        aavid_l.pack(anchor='w', pady=(3, 0))

        right = tk.Frame(mid, bg=SURFACE)
        right.pack(side='right')
        bcol = tk.Frame(right, bg=SURFACE)
        bcol.pack(side='left', padx=(0, 10))
        tk.Label(bcol, text='可用余额(元)', font=(F_UI, 8), fg=DIM, bg=SURFACE).pack(anchor='e')
        bal = tk.Label(bcol, text='—', font=(F_NUM, 13, 'bold'), fg=TEXT, bg=SURFACE)
        bal.pack(anchor='e')
        dcol = tk.Frame(right, bg=SURFACE)
        dcol.pack(side='left')
        tk.Label(dcol, text='日预算(元)', font=(F_UI, 8), fg=DIM, bg=SURFACE).pack(anchor='e')
        day = tk.Label(dcol, text='—', font=(F_NUM, 10, 'bold'), fg=TEXT, bg=SURFACE)
        day.pack(anchor='e', pady=(3, 0))

        # 每个直播间单独操作：暂停预警（仍监控采集，只是不弹红/橙提醒）/ 暂停监控（不再采集上报）
        act = tk.Frame(b, bg=SURFACE)
        act.pack(fill='x', pady=(7, 0))
        alert_btn = tk.Label(act, text='暂停预警', font=(F_UI, 8), fg=MUTED, bg=SURFACE2,
                             padx=7, pady=2, cursor='hand2')
        alert_btn.pack(side='left')
        alert_btn.bind('<Button-1>', lambda e, k=key: self.toggle_alert_pause(k))
        mon_btn = tk.Label(act, text='暂停监控', font=(F_UI, 8), fg=MUTED, bg=SURFACE2,
                           padx=7, pady=2, cursor='hand2')
        mon_btn.pack(side='left', padx=(6, 0))
        mon_btn.bind('<Button-1>', lambda e, k=key: self.toggle_mon_pause(k))
        plan_l = tk.Label(act, text='', font=(F_UI, 8), fg=MUTED, bg=SURFACE)
        plan_l.pack(side='right')
        asst_l = tk.Label(act, text='追投助手 →', font=(F_UI, 8, 'bold'), fg=BRAND_D, bg=BRAND_SOFT,
                          padx=7, pady=2, cursor='hand2')
        asst_l.pack(side='right', padx=(0, 8))
        asst_l.bind('<Button-1>', lambda e, k=key: self.open_assistant_dialog(k))

        bottom = tk.Frame(b, bg=SURFACE)
        bottom.pack(fill='x', pady=(7, 0))
        upd = tk.Label(bottom, text='', font=(F_UI, 8), fg=DIM, bg=SURFACE)
        upd.pack(side='left')
        extv = tk.Label(bottom, text='', font=(F_UI, 8), fg=DIM, bg=SURFACE)
        extv.pack(side='left', padx=(8, 0))
        red_l = tk.Label(bottom, text='', font=(F_UI, 8, 'bold'), bg=SURFACE2, padx=5, pady=1)
        red_l.pack(side='right')
        orange_l = tk.Label(bottom, text='', font=(F_UI, 8, 'bold'), bg=SURFACE2, padx=5, pady=1)
        orange_l.pack(side='right', padx=(0, 6))
        tasks_l = tk.Label(bottom, text='', font=(F_UI, 8), fg=MUTED, bg=SURFACE)
        tasks_l.pack(side='right', padx=(0, 8))
        # 「开始监控」按钮：未打开 / 浏览器没开时显示（默认先不显示，由 _render_monitors 控制显隐）
        start_btn = tk.Label(bottom, text='▶ 开始监控', font=(F_UI, 9, 'bold'),
                             fg='#FFFFFF', bg=BRAND, padx=9, pady=2, cursor='hand2')
        start_btn.bind('<Button-1>', lambda e, k=key: self.start_monitor(k))
        start_btn.bind('<Enter>', lambda e, w=start_btn: w.configure(bg=BRAND_D)
                       if str(w.cget('cursor')) == 'hand2' else None)
        start_btn.bind('<Leave>', lambda e, w=start_btn: w.configure(bg=BRAND)
                       if str(w.cget('cursor')) == 'hand2' else None)
        return {
            'card': card, 'dot': dot, 'live': live, 'pill': pill, 'state': state, 'ren': ren_l,
            'acct': acct, 'mode': mode, 'aavid': aavid_l, 'bal': bal, 'day': day,
            'upd': upd, 'extv': extv, 'tasks': tasks_l, 'orange': orange_l, 'red': red_l,
            'start': start_btn, 'del': del_l,
            'alert_btn': alert_btn, 'mon_btn': mon_btn, 'plan': plan_l, 'asst': asst_l,
        }

    def _set_card_mode(self, w, start_shown, opening=False):
        """在「监控中」（显示 任务/橙/红 徽标）与「未监控」（显示 开始监控 按钮）间切换。"""
        if start_shown:
            for kk in ('tasks', 'orange', 'red'):
                if w[kk].winfo_manager():
                    w[kk].pack_forget()
            if not w['start'].winfo_manager():
                w['start'].pack(side='right')
            if opening:
                w['start'].configure(text='打开中…', bg=SURFACE2, fg=MUTED, cursor='watch')
            else:
                w['start'].configure(text='▶ 开始监控', bg=BRAND, fg='#FFFFFF', cursor='hand2')
        else:
            if w['start'].winfo_manager():
                w['start'].pack_forget()
            if not w['red'].winfo_manager():
                w['red'].pack(side='right')
                w['orange'].pack(side='right', padx=(0, 6))
                w['tasks'].pack(side='right', padx=(0, 8))

    def _render_monitors(self, mons, now):
        keys = [m['key'] for m in mons]
        if keys != self._mon_keys:
            for w in self.ov.winfo_children():
                w.destroy()
            self.mon_cards = {}
            self._mon_keys = keys
            n = len(mons)
            cols = 1 if n <= 1 else 2
            self._mon_cols = cols
            for c in range(2):
                self.ov.grid_columnconfigure(c, weight=1 if c < cols else 0, uniform='mon')
            if not mons:
                ph = Card(self.ov, height=96, pad=16)
                ph.grid(row=0, column=0, sticky='nsew')
                tk.Label(ph.body, text='暂无已保存账号 · 在浏览器打开千川「投放管理 → 调控」页并启用扩展会自动添加，也可点右上角「＋ 添加账号」',
                         font=(F_UI, 10), fg=DIM, bg=SURFACE).pack(anchor='w')
                return
            for i, m in enumerate(mons):
                card_w = self._make_monitor_card(m)
                r, c = divmod(i, cols)
                card_w['card'].grid(row=r, column=c, sticky='nsew',
                                    padx=(0 if c == 0 else 12, 0),
                                    pady=(0 if r == 0 else 12, 0))
                self.mon_cards[m['key']] = card_w

        for m in mons:
            w = self.mon_cards.get(m['key'])
            if not w:
                continue
            title = mon_display(m)
            if len(title) > 14:
                title = title[:13] + '…'
            w['live'].configure(text=title)

            online = bool(m.get('online'))
            has_mon = bool(m.get('has_monitor_page'))
            opening = bool(m.get('opening'))
            mon_paused = bool(m.get('mon_paused'))
            alert_paused = bool(m.get('alert_paused'))
            refreshing = bool(m.get('refreshing'))
            monitoring = online and has_mon
            last = m.get('last_ts') or 0
            age = (now - last) if last else None

            lives = m.get('lives') or []
            sts = [str(lv.get('status') or '') for lv in lives]
            live_on = any(('直播中' in s) or ('正在直播' in s) for s in sts)
            if live_on:
                w['pill'].configure(text=' 直播中 ', fg='#FFFFFF', bg=BRAND)
            elif lives:
                w['pill'].configure(text=' ' + (sts[0] or '在投')[:6] + ' ', fg=MUTED, bg=SURFACE2)
            elif mon_paused:
                w['pill'].configure(text=' 已暂停 ', fg=AMBER, bg=SURFACE2)
            elif last and not online:
                # 本轮没收到新数据（浏览器已关闭/扩展未运行）：不沿用旧的「直播中」
                w['pill'].configure(text=' 离线 ', fg=ACCENT_D, bg='#FDECEC')
            else:
                w['pill'].configure(text=' 未检测到 ', fg=MUTED, bg=SURFACE2)

            self._set_card_mode(w, start_shown=(not monitoring and not mon_paused),
                                opening=opening and not monitoring and not mon_paused)
            if mon_paused:
                w['dot'].configure(fg=AMBER)
                w['state'].configure(text='监控已暂停', fg=AMBER)
            elif monitoring and alert_paused:
                w['dot'].configure(fg=AMBER)
                w['state'].configure(text='监控中 · 预警已暂停', fg=AMBER)
            elif monitoring and refreshing:
                w['dot'].configure(fg=AMBER)
                w['state'].configure(text='本轮刷新中 · 等待新数据', fg=AMBER)
            elif monitoring:
                w['dot'].configure(fg=GREEN)
                w['state'].configure(text='监控中 · 每 %d 分钟 1 次' % SCAN_PERIOD_MIN, fg=GREEN)
            elif opening:
                w['dot'].configure(fg=AMBER)
                w['state'].configure(text='正在打开调控页…', fg=AMBER)
            elif online:
                w['dot'].configure(fg=AMBER)
                w['state'].configure(text='未打开调控页', fg=AMBER)
            elif last:
                w['dot'].configure(fg=ACCENT)
                w['state'].configure(text='离线 · 未检测到新数据', fg=ACCENT_D)
            else:
                w['dot'].configure(fg=DIM)
                w['state'].configure(text='未监控', fg=MUTED)

            nm = m.get('name') or '—'
            if len(nm) > 12:
                nm = nm[:11] + '…'
            w['acct'].configure(text=nm)
            mode = str(m.get('mode') or '')
            if mode:
                w['mode'].configure(text=' ' + mode + ' ', bg='#FDECEC', fg=ACCENT_D)
            else:
                w['mode'].configure(text='', bg=SURFACE, fg=SURFACE)
            aavid = m.get('aavid') or ''
            gtitle = str(m.get('group_title') or '').strip()
            atxt = ('户ID ' + aavid) if aavid else '户ID —'
            if gtitle:
                atxt += ' · 分组「%s」' % (gtitle[:10] + ('…' if len(gtitle) > 10 else ''))
            aname = mon_auto_name(m)
            if aname:
                atxt += ' · ' + aname[:14]
            atxt += ' · 绑定%d页' % len(effective_bound_tabs(m))
            w['aavid'].configure(text=atxt)

            bal = m.get('balance')
            if bal is not None:
                try:
                    bv = float(bal)
                    w['bal'].configure(text='¥ %s' % ('{:,.2f}'.format(bv) if abs(bv) >= 1000 else '%.2f' % bv))
                except (TypeError, ValueError):
                    w['bal'].configure(text='—')
            else:
                w['bal'].configure(text='—')
            daily = str(m.get('daily') or '')
            if daily == '不限':
                w['day'].configure(text='不限')
            elif daily:
                w['day'].configure(text=daily if daily.startswith('¥') else '¥ ' + daily)
            else:
                w['day'].configure(text='—')

            if last:
                if refreshing and not alert_paused:
                    w['upd'].configure(text='本轮刷新中 · 等待 %s 的新数据'
                                            % datetime.fromtimestamp(last).strftime('%H:%M:%S'))
                elif monitoring:
                    w['upd'].configure(text='更新于 %s · %s前 · 每 %d 分钟 1 次'
                                            % (datetime.fromtimestamp(last).strftime('%H:%M:%S'),
                                               fmt_age(age) if age is not None else '—', SCAN_PERIOD_MIN))
                elif online:
                    w['upd'].configure(text='%s 在线 · 未打开调控页'
                                            % datetime.fromtimestamp(last).strftime('%H:%M:%S'))
                else:
                    w['upd'].configure(text='上次上报 %s · %s前 · 未检测到新数据'
                                            % (datetime.fromtimestamp(last).strftime('%m-%d %H:%M'),
                                               fmt_age(age) if age is not None else '—'))
            else:
                w['upd'].configure(text='尚未收到上报 · 可点「开始监控」')
            w['tasks'].configure(text='任务 %d' % m.get('rows_n', 0))
            # 单独的暂停预警 / 暂停监控按钮
            if alert_paused:
                w['alert_btn'].configure(text='恢复预警', fg='#FFFFFF', bg=AMBER)
            else:
                w['alert_btn'].configure(text='暂停预警', fg=MUTED, bg=SURFACE2)
            if mon_paused:
                w['mon_btn'].configure(text='恢复监控', fg='#FFFFFF', bg=AMBER)
            else:
                w['mon_btn'].configure(text='暂停监控', fg=MUTED, bg=SURFACE2)
            # 每个账号单独显示：控成本计划 / 放量计划 各多少条
            pt = m.get('plan_types')
            if isinstance(pt, dict):
                w['plan'].configure(text='控成本计划 %d 条 · 放量计划 %d 条'
                                         % (int(pt.get('cost') or 0), int(pt.get('volume') or 0)))
            else:
                w['plan'].configure(text='控成本计划 — · 放量计划 —')
            # 该浏览器里正在运行的扩展版本（新扩展上报；没有版本号＝还是旧版扩展）
            ev = str(m.get('ext_ver') or '')
            exp = ext_expected_version()
            if ev:
                if exp and ev != exp:
                    w['extv'].configure(text='扩展 %s 待更新' % ev, fg=AMBER)
                else:
                    w['extv'].configure(text='扩展 %s' % ev, fg=DIM)
            elif last:
                w['extv'].configure(text='扩展旧版 · 待更新', fg=AMBER)
            else:
                w['extv'].configure(text='', fg=DIM)
            on, rn = m.get('orange_n', 0), m.get('red_n', 0)
            if on:
                w['orange'].configure(text=' 橙 %d ' % on, fg=ORANGE_D, bg=ORANGE_BG)
            else:
                w['orange'].configure(text=' 橙 0 ', fg=DIM, bg=SURFACE2)
            if rn:
                w['red'].configure(text=' 红 %d ' % rn, fg='#FFFFFF', bg=ACCENT)
            else:
                w['red'].configure(text=' 红 0 ', fg=DIM, bg=SURFACE2)

    def toggle_alert_pause(self, key):
        """单个直播间：暂停 / 恢复预警（继续监控采集，只是该直播间不弹红/橙提醒）。"""
        with lock:
            m = store['monitors'].get(key)
            if not m:
                return
            newv = not bool(m.get('alert_paused'))
            m['alert_paused'] = newv
            if newv:
                m['last_alert_key'] = ''
                m['last_alert_at'] = 0
            rebuild_aggregates()
            hits = list(store['hits'])
            red_pct = store['warn_red']
            label = mon_display(m)
        save_snapshot()
        if newv:
            log('[%s] 已单独暂停预警：该直播间不再弹红色/橙色提醒（仍继续监控采集）' % label)
        else:
            log('[%s] 已恢复预警：该直播间恢复红色/橙色提醒' % label)
        if not hits:
            self.close_alert_if_open()
        elif self.alert_win is not None:
            try:
                self.alert_win.update_hits(hits, red_pct)
            except Exception:
                pass
        self.refresh()

    def toggle_mon_pause(self, key):
        """单个直播间：暂停 / 恢复监控（暂停后该浏览器扩展停止采集上报，也不参与预警）。"""
        with lock:
            m = store['monitors'].get(key)
            if not m:
                return
            newv = not bool(m.get('mon_paused'))
            m['mon_paused'] = newv
            if newv:
                m['hits'] = []
                m['orange'] = []
                m['hl_key'] = ''
                m['last_alert_key'] = ''
                m['last_alert_at'] = 0
            rebuild_aggregates()
            hits = list(store['hits'])
            red_pct = store['warn_red']
            label = mon_display(m)
        save_snapshot()
        try:
            cmd = enqueue_monitor_pause(key, newv)
        except Exception as e:
            log('下发暂停/恢复监控指令失败：%s' % e)
            cmd = None
        if newv:
            log('[%s] 已单独暂停监控：该直播间不再采集上报，也不参与预警' % label)
            if not hits:
                self.close_alert_if_open()
            elif self.alert_win is not None:
                try:
                    self.alert_win.update_hits(hits, red_pct)
                except Exception:
                    pass
        else:
            log('[%s] 已恢复监控：等待该浏览器重新采集上报' % label)
            try:
                request_report()
            except Exception:
                pass
        self.refresh()

    # ── 已保存账号：开始监控 / 删除 / 添加与恢复 ─────────────
    @staticmethod
    def _open_hints(mon):
        """把账号对应到 Chrome 个人资料时用的候选名：直播间名、千川户名、已记录的个人资料名。"""
        hints = []
        for lv in (mon.get('lives') or []):
            if isinstance(lv, dict) and lv.get('name'):
                hints.append(str(lv.get('name')))
        for x in (mon.get('ident_name'), mon.get('name'), mon.get('profile_name')):
            if x:
                hints.append(str(x))
        return hints

    def start_monitor(self, key):
        """点击未监控账号卡片的「开始监控」：通知该直播间扩展打开/激活监控页；
        扩展不在线（浏览器没开）时按该账号自己的 Chrome 个人资料（Profile）自动启动对应浏览器。"""
        now = time.time()
        with lock:
            mon = store['monitors'].get(key)
            if not mon:
                return
            online = mon_is_online(mon, now)
            opening = (bool(mon.get('open_ts'))
                       and now - float(mon.get('open_ts') or 0) < 30
                       and not (online and mon_has_monitor_page(mon)))
            if opening:
                return
            url = monitor_entry_url(mon)
            if url and str(mon.get('bind_url') or '') != url:
                mon['bind_url'] = url          # 点击「开始监控」：当次启动网址自动绑定为直播间网址
            label = mon_display(mon)
            ua = mon.get('ua') or ''
            bid = str(mon.get('browser_id') or '')
            pdir = str(mon.get('profile_dir') or '')
            hints = self._open_hints(mon)
            mon['open_ts'] = now
            mon_snap = {'key': key, 'browser_id': mon.get('browser_id') or '',
                        'aavid': mon.get('aavid') or '', 'name': mon.get('name') or '',
                        'pages': [dict(p) for p in (mon.get('pages') or [])]}
        cmd = enqueue_open(mon_snap, url)
        log('开始监控：%s · 指令 #%d · 目标：%s' % (label, cmd['seq'], url[:90]))
        if online:
            log('该账号浏览器在线：已通知扩展打开/激活调控页标签（保持最大化）')
            threading.Thread(target=self._open_watchdog,
                             args=(key, url, ua, label, bid, hints, pdir, now), daemon=True).start()
        else:
            log('该账号浏览器当前不在线：按该账号自己的浏览器个人资料自动打开监控页…')
            threading.Thread(target=self._launch_browser_bg,
                             args=(key, url, ua, label, bid, hints, pdir), daemon=True).start()
        try:
            save_snapshot()
        except Exception:
            pass
        self.refresh()

    def _open_watchdog(self, key, url, ua, label, browser_id, hints, profile_dir, click_ts=0):
        """在线分支的保险：扩展若 10 秒内没把监控页打开并上报（扩展被禁用 / 浏览器刚好关掉但
        还没超过在线判定时间），就按该账号的浏览器个人资料直接启动 / 打开监控页。"""
        for delay in (4.0, 6.0):
            time.sleep(delay)
            now = time.time()
            with lock:
                mon = store['monitors'].get(key)
                if not mon or not mon.get('open_ts'):
                    return
                fresh = float(mon.get('last_ts') or 0) >= float(click_ts or 0) - 0.5
                if mon_is_online(mon, now) and fresh and mon_has_monitor_page(mon):
                    return
                still_online = mon_is_online(mon, now)
            if not still_online:
                break
        self._launch_browser_bg(key, url, ua, label, browser_id, hints, profile_dir)

    def _launch_browser_bg(self, key, url, ua, label, browser_id='', hints=None, profile_dir=''):
        if browser_id:
            try:
                if not any(p.get('browser_id') == browser_id for p in scan_extension_browsers()):
                    log('提示：「%s」的存档来自别的电脑（本机没找到对应的浏览器 / 扩展）—— 已改用本机默认浏览器打开监控页；'
                        '若不是你要的直播间，可「彻底删除」这个存档，或点顶部「🔍 一键识别」识别本机浏览器' % (label,))
            except Exception:
                pass
        ok, info = open_url_in_browser(url, ua, browser_id, hints, profile_dir)
        if ok:
            log('已用对应账号的浏览器个人资料打开监控页（%s）：%s' % (label, info))
            # 记住解析出的个人资料，下次直接使用；扩展随后加载并轮询到 open 指令会自动激活标签并上报
            if browser_id:
                try:
                    _kind, pdir, pname = resolve_browser_profile(browser_id, ua, hints)
                except Exception:
                    pdir, pname = '', ''
                changed = False
                if pdir:
                    with lock:
                        mon = store['monitors'].get(key)
                        if mon and (mon.get('profile_dir') != pdir
                                    or mon.get('profile_name') != pname):
                            mon['profile_dir'] = pdir
                            mon['profile_name'] = pname
                            changed = True
                    if changed:
                        save_snapshot()
        else:
            log('无法自动启动浏览器（%s）：%s —— 请手动打开该账号对应的 Chrome 个人资料窗口并进入千川调控页'
                % (label, info))
            with lock:
                mon = store['monitors'].get(key)
                if mon and not mon_is_online(mon):
                    mon['open_ts'] = 0
            ui_queue.put(('update', None))

    def _ask_delete_choice(self, label):
        """删除方式：'soft'=删除（可恢复） / 'hard'=彻底删除（不可恢复） / ''=取消。"""
        dlg = tk.Toplevel(self)
        dlg.title('删除直播间存档')
        dlg.configure(bg=BG)
        dlg.transient(self)
        dlg.resizable(False, False)
        apply_icon(dlg)
        body = tk.Frame(dlg, bg=BG)
        body.pack(padx=20, pady=16)
        tk.Label(body, text='删除直播间存档：%s' % (label or '未命名账号'),
                 font=(F_UI, 11, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
        tk.Label(body, justify='left', wraplength=470, font=(F_UI, 9), fg=MUTED, bg=BG,
                 text='· 删除（可恢复）：不再显示/监控；以后可在「＋ 添加账号」里恢复。\n'
                      '· 彻底删除（不可恢复）：把这个直播间的存档信息永久删掉，不留恢复记录；\n'
                      '  适合清理别人电脑带过来的存档 / 不再用的直播间\n'
                      '  （如果该直播间浏览器还开着，下次扫描上报会重新识别出来）。').pack(anchor='w', pady=(8, 14))
        row = tk.Frame(body, bg=BG)
        row.pack(fill='x')
        res = {'v': ''}
        def pick(v):
            res['v'] = v
            try:
                dlg.destroy()
            except Exception:
                pass
        Btn(row, '删除（可恢复）', lambda: pick('soft'), width=13).pack(side='left')
        Btn(row, '彻底删除（不可恢复）', lambda: pick('hard'), width=17).pack(side='left', padx=(8, 0))
        Btn(row, '取消', lambda: pick(''), width=5).pack(side='right')
        try:
            dlg.bind('<Escape>', lambda e: pick(''))
            dlg.grab_set()
            dlg.wait_window()
        except Exception:
            pass
        return res['v']

    def rename_account(self, key):
        """v1.15.0：修改直播间名称（卡片标题 / 追投助手「目标账号」显示用；留空 = 恢复默认）。"""
        with lock:
            mon = store['monitors'].get(key)
            if not mon:
                return
            cur_alias = str(mon.get('alias') or '')
            default_name = mon_display(mon) if cur_alias else ''
            # mon_display 在有 alias 时返回 alias；计算不带 alias 的默认名
            mm2 = dict(mon); mm2['alias'] = ''
            default_name = mon_display(mm2) or mon.get('name') or '未命名直播间'
            aavid = str(mon.get('aavid') or '')
        dlg = tk.Toplevel(self)
        dlg.title('修改直播间名称')
        try:
            apply_icon(dlg)
        except Exception:
            pass
        dlg.configure(bg=BG)
        dlg.transient(self)
        dlg.resizable(False, False)
        wrap = tk.Frame(dlg, bg=SURFACE)
        wrap.pack(fill='both', expand=True, padx=22, pady=(18, 14))
        tk.Label(wrap, text='修改直播间名称', font=(F_UI, 13, 'bold'), fg=TEXT, bg=SURFACE).pack(anchor='w')
        tk.Label(wrap, text='当前默认名称：%s%s' % (default_name, ('（户ID ' + aavid + '）') if aavid else ''),
                 font=(F_UI, 9), fg=MUTED, bg=SURFACE).pack(anchor='w', pady=(4, 10))
        tk.Label(wrap, text='新的直播间名称（卡片标题 / 追投助手目标账号都会同步；留空 = 恢复默认）',
                 font=(F_UI, 9), fg=TEXT, bg=SURFACE).pack(anchor='w')
        var = tk.StringVar(value=cur_alias or default_name)
        ent = tk.Entry(wrap, textvariable=var, font=(F_UI, 11), width=42, bg=SURFACE2, fg=TEXT,
                       relief='flat', highlightthickness=1, highlightbackground=LINE, highlightcolor=BRAND)
        ent.pack(fill='x', pady=(6, 4), ipady=6)
        err = tk.Label(wrap, text='', font=(F_UI, 8), fg=ACCENT_D, bg=SURFACE, anchor='w')
        err.pack(fill='x')
        row = tk.Frame(wrap, bg=SURFACE)
        row.pack(fill='x', pady=(8, 0))
        def _close():
            try:
                dlg.destroy()
            except Exception:
                pass
        def _ok(_e=None):
            val = re.sub(r'\s+', ' ', str(var.get() or '')).strip()[:24]
            if val == default_name:
                val = ''
            with lock:
                mon2 = store['monitors'].get(key)
                if not mon2:
                    _close(); return
                mon2['alias'] = val
            try:
                save_snapshot()
            except Exception:
                pass
            log('修改直播间名称：%s → %s' % (default_name, val or default_name))
            _close()
            try:
                self.refresh()
            except Exception:
                pass
            try:
                win_asst = getattr(self, 'asst_win', None)
                if win_asst is not None and win_asst.alive():
                    win_asst.refresh_all()
            except Exception:
                pass
            try:
                request_report()
            except Exception:
                pass
        _mini_btn(row, '取消', _close).pack(side='right')
        _mini_btn(row, '保存名称', _ok, primary=True).pack(side='right', padx=(0, 8))
        ent.bind('<Return>', _ok)
        dlg.bind('<Escape>', lambda e: _close())
        dlg.update_idletasks()
        _center_popup(dlg, self, 470, max(220, dlg.winfo_reqheight() + 10))
        try:
            dlg.grab_set()
            ent.focus_set(); ent.select_range(0, 'end')
        except Exception:
            pass

    def delete_account(self, key):
        with lock:
            mon = store['monitors'].get(key)
            if not mon:
                return
            live = live_label(mon)
            name = mon.get('name') or ''
            aavid = str(mon.get('aavid') or '')
        label = live or name or '未命名账号'
        choice = self._ask_delete_choice(label)
        if not choice:
            return
        self._remove_account(key, hard=(choice == 'hard'))

    def _remove_account(self, key, hard=False):
        """hard=False：软删除（进「已删除」可恢复）；hard=True：彻底删除（不留恢复记录）。"""
        now = time.time()
        with lock:
            mon = store['monitors'].pop(key, None)
            if mon is None:
                return
            if hard:
                aa = str(mon.get('aavid') or '')
                bb = str(mon.get('browser_id') or '')
                store['deleted'] = [d for d in (store.get('deleted') or [])
                                    if not (d.get('monitor_key') == key
                                            or (aa and str(d.get('aavid') or '') == aa
                                                and str(d.get('browser_id') or '') == bb))]
            else:
                store.setdefault('deleted', []).append({
                    'id': '%s-%d' % (key, int(now * 1000)),
                    'monitor_key': key,
                    'browser_id': mon.get('browser_id') or '',
                    'acct': mon.get('acct') or '',
                    'group_title': mon.get('group_title') or '',
                    'aavid': mon.get('aavid') or '',
                    'name': mon.get('name') or '',
                    'ident_name': mon.get('ident_name') or '',
                    'lives': list(mon.get('lives') or []),
                    'daily': mon.get('daily') or '',
                    'mode': mon.get('mode') or '',
                    'balance': mon.get('balance'),
                    'monitor_url': mon.get('monitor_url') or '',
                    'monitor_title': mon.get('monitor_title') or '',
                    'ua': mon.get('ua') or '',
                    'profile_dir': mon.get('profile_dir') or '',
                    'profile_name': mon.get('profile_name') or '',
                    'added_ts': mon.get('added_ts') or 0,
                    'last_ts': mon.get('last_ts') or 0,
                    'ts': now,
                })
                store['deleted'] = store['deleted'][-100:]
            rebuild_aggregates()
            left_hits = len(store['hits'])
            bid = mon.get('browser_id') or ''
            label = live_label(mon) or mon.get('name') or key
            aavid = str(mon.get('aavid') or '')
        # 页面上若还留着红色高亮：清掉；红色名单空了则收起提醒窗
        try:
            enqueue_clear(bid, key)
        except Exception:
            pass
        save_snapshot()
        if left_hits == 0:
            self.close_alert_if_open()
        if hard:
            log('已彻底删除直播间存档：%s%s（不可恢复）'
                % (label, (' · 户ID ' + aavid) if aavid else ''))
        else:
            log('已删除账号：%s%s（忽略该账号后续上报；可在「＋ 添加账号」恢复）'
                % (label, (' · 户ID ' + aavid) if aavid else ''))
        self.refresh()

    def purge_deleted_record(self, d):
        """把「已删除」里的一条记录也彻底删掉（不可恢复）。"""
        with lock:
            store['deleted'] = [x for x in (store.get('deleted') or []) if x.get('id') != d.get('id')]
        save_snapshot()
        log('已彻底删除已删记录：%s' % (d.get('name') or d.get('lives') or d.get('monitor_key') or ''))
        self.refresh()

    def purge_all_accounts(self):
        """彻底删除全部直播间存档（含「已删除」记录）——清空别人电脑带过来的存档时用。"""
        with lock:
            n = len(store['monitors'])
            nd = len(store.get('deleted') or [])
        if n == 0 and nd == 0:
            log('没有可删除的直播间存档')
            return
        if not messagebox.askokcancel(
                '彻底删除全部存档',
                '彻底删除全部 %d 个直播间存档（另有 %d 条已删除记录）？\n\n'
                '会把已保存的直播间全部清空（含「已删除」里的记录），不可恢复。' % (n, nd),
                parent=self):
            return
        with lock:
            store['monitors'].clear()
            store['deleted'] = []
            rebuild_aggregates()
        save_snapshot()
        self.close_alert_if_open()
        log('已彻底删除全部直播间存档（%d 个）' % n)
        self.refresh()

    def _open_qianchuan_home(self):
        ok, info = open_url_in_browser(QIANCHUAN_HOME, '')
        if ok:
            log('已用浏览器打开千川后台（%s）：登录要添加的账号并进入「投放管理 → 调控」页，扩展上报后自动保存' % info)
        else:
            log('无法自动打开浏览器：%s —— 请手动在浏览器打开 %s' % (info, QIANCHUAN_HOME))

    def scan_browsers_identify(self):
        """🔍 一键识别：扫描本机装了本扩展的浏览器个人资料 → 请它们立刻扫描当前打开的千川网页
        （同一 Chrome 个人资料内按标签分组区分直播间，一个分组 = 一个直播间）。"""
        try:
            found = scan_extension_browsers()
        except Exception:
            found = []
        with lock:
            known = set(str(m.get('browser_id') or '') for m in store['monitors'].values())
        if not found:
            msg = ('没有扫到装了本扩展的 Chrome / Edge 个人资料。\n\n'
                   '请先在要用的浏览器里加载本扩展（chrome://extensions → 加载已解压的扩展程序 → 选 extension 文件夹），\n'
                   '并打开千川「投放管理 → 调控」页，再点一次「🔍 一键识别」。')
            log('🔍 一键识别：' + msg.replace('\n', ' '))
            try:
                messagebox.showinfo('一键识别', msg, parent=self)
            except Exception:
                pass
            return
        parts = []
        for p in found:
            tag = '已识别' if str(p.get('browser_id') or '') in known else '新发现'
            parts.append('%s 个人资料「%s」(%s) · %s' % (
                p.get('browser'), p.get('profile_name') or p.get('profile_dir'), p.get('profile_dir'), tag))
        log('🔍 一键识别：扫到 %d 个装了本扩展的浏览器个人资料：%s' % (len(found), '；'.join(parts)))
        log('🔍 一键识别：已请这些浏览器立刻扫描当前打开的千川网页（一个个人资料 / 一个标签分组 = 一个直播间）…')
        try:
            request_report()
        except Exception:
            pass
        self.after(5000, self._scan_followup)

    def _scan_followup(self):
        now = time.time()
        with lock:
            mons = list(store['monitors'].values())
        on = sum(1 for m in mons if mon_is_online(m, now))
        log('🔍 一键识别完成：共 %d 个直播间，其中 %d 个在线。'
            '（浏览器没打开的个人资料，要打开它并进入千川后台，才能扫到直播间的网页）'
            % (len(mons), on))
        self.refresh()

    def open_add_dialog(self):
        dlg = tk.Toplevel(self)
        dlg.title('添加 / 恢复账号')
        dlg.configure(bg=BG)
        dlg.geometry('620x470')
        dlg.minsize(560, 400)
        dlg.transient(self)
        apply_icon(dlg)
        wrap = tk.Frame(dlg, bg=BG)
        wrap.pack(fill='both', expand=True, padx=18, pady=16)
        tk.Label(wrap, text='添加新账号', font=(F_UI, 12, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
        tk.Label(wrap, justify='left', wraplength=560, font=(F_UI, 9), fg=MUTED, bg=BG,
                 text='在浏览器打开千川后台（登录要添加的账号）→ 进入「投放管理 → 调控」列表页 → '
                      '扩展上报后软件会自动识别并保存该账号。\n'
                      '· 多个 Chrome 个人资料（多开 Profile，各装一次本扩展）：每个个人资料各自识别成一张卡片；\n'
                      '· 同一个个人资料里新建多个标签分组、各登录一个千川账号：每个分组也各自识别成一张卡片。'
                 ).pack(anchor='w', pady=(6, 8))
        brow = tk.Frame(wrap, bg=BG)
        brow.pack(fill='x')
        Btn(brow, '用浏览器打开千川后台', self._open_qianchuan_home, width=16).pack(side='left')
        tk.Label(brow, text='（直接在浏览器打开也行）', font=(F_UI, 9), fg=DIM, bg=BG).pack(side='left', padx=(10, 0))
        brow2 = tk.Frame(wrap, bg=BG)
        brow2.pack(fill='x', pady=(8, 0))
        Btn(brow2, '🔍 一键识别已装扩展的浏览器', self.scan_browsers_identify).pack(side='left')
        tk.Label(brow2, text='（扫描本机装了本扩展的浏览器个人资料 + 它们已打开的千川网页）',
                 font=(F_UI, 8), fg=DIM, bg=BG).pack(side='left', padx=(8, 0))
        hairline(wrap, LINE).pack(fill='x', pady=14)
        tk.Label(wrap, text='已删除的账号（可恢复）', font=(F_UI, 12, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
        list_box = tk.Frame(wrap, bg=BG)
        list_box.pack(fill='both', expand=True, pady=(8, 0))

        def render_deleted():
            for w in list_box.winfo_children():
                w.destroy()
            with lock:
                dels = [dict(d) for d in (store.get('deleted') or [])]
            if not dels:
                tk.Label(list_box, text='没有已删除的账号', font=(F_UI, 9), fg=DIM, bg=BG).pack(anchor='w')
                return
            for d in reversed(dels):
                row = tk.Frame(list_box, bg=SURFACE)
                row.pack(fill='x', pady=3)
                inner = tk.Frame(row, bg=SURFACE)
                inner.pack(fill='x', padx=12, pady=8)
                txt = d.get('name') or d.get('lives') or d.get('monitor_key') or '未命名账号'
                if isinstance(txt, list):
                    txt = '、'.join(str(x.get('name') or '') for x in txt if isinstance(x, dict))
                aav = str(d.get('aavid') or '')
                sub = ('户ID ' + aav) if aav else str(d.get('browser_id') or '')
                try:
                    sub += ' · 删除于 ' + datetime.fromtimestamp(float(d.get('ts') or 0)).strftime('%m-%d %H:%M')
                except Exception:
                    pass
                tk.Label(inner, text=str(txt)[:24], font=(F_UI, 10, 'bold'), fg=TEXT, bg=SURFACE).pack(side='left')
                tk.Label(inner, text=sub, font=(F_UI, 8), fg=MUTED, bg=SURFACE).pack(side='left', padx=(10, 0))
                Btn(inner, '彻底删除', self._purge_deleted_and_refresh(d, render_deleted), width=6).pack(side='right', padx=(0, 6))
                Btn(inner, '恢复', self._restore_and_refresh(d, render_deleted), width=4).pack(side='right')
        render_deleted()
        dlg.render_deleted = render_deleted
        brow3 = tk.Frame(wrap, bg=BG)
        brow3.pack(fill='x', pady=(10, 0))
        Btn(brow3, '⚠ 彻底删除全部存档', self.purge_all_accounts).pack(side='left')
        tk.Label(brow3, text='（清空本机保存的全部直播间存档，不可恢复；换电脑/发给同事后清理用）',
                 font=(F_UI, 8), fg=DIM, bg=BG).pack(side='left', padx=(8, 0))

    def _restore_and_refresh(self, d, render_deleted):
        def go():
            self.restore_account(d)
            try:
                render_deleted()
            except Exception:
                pass
        return go

    def _purge_deleted_and_refresh(self, d, render_deleted):
        def go():
            self.purge_deleted_record(d)
            try:
                render_deleted()
            except Exception:
                pass
        return go

    def restore_account(self, d):
        key = str(d.get('monitor_key') or '')
        bid = str(d.get('browser_id') or '')
        if not key:
            key = ('b:' + bid) if bid else ('b:restore-%d' % int(time.time() * 1000))
        now = time.time()
        with lock:
            store['deleted'] = [x for x in (store.get('deleted') or []) if x.get('id') != d.get('id')]
            m = store['monitors'].get(key)
            if m is None:
                m = new_monitor(key, float(d.get('last_ts') or 0))
                store['monitors'][key] = m
            for fld in ('browser_id', 'acct', 'group_title', 'aavid', 'name', 'daily', 'mode',
                        'monitor_url', 'monitor_title', 'ua',
                        'profile_dir', 'profile_name', 'ident_name'):
                m[fld] = str(d.get(fld) or '')
            m['balance'] = d.get('balance')
            lvs = d.get('lives')
            m['lives'] = [lv for lv in lvs if isinstance(lv, dict) and lv.get('name')] if isinstance(lvs, list) else []
            if not m.get('ident_name') and m['lives']:
                m['ident_name'] = m['lives'][0].get('name') or ''
            m['added_ts'] = float(d.get('added_ts') or d.get('last_ts') or now)
            m['last_ts'] = float(d.get('last_ts') or 0)
            m['open_ts'] = 0
            rebuild_aggregates()
        save_snapshot()
        log('已恢复账号：%s（未打开的话点卡片上的「开始监控」自动打开调控页）'
            % (d.get('name') or d.get('lives') or key))
        try:
            request_report()
        except Exception:
            pass
        self.refresh()

    def refresh(self):
        now = time.time()
        with lock:
            pruned = prune_stale_runtime(now)
            if pruned:
                rebuild_aggregates()
            rows, hits, orange = list(store['rows']), list(store['hits']), list(store['orange'])
            plans = list(store['plans'])
            rebuilds = list(store.get('rebuilds') or [])
            orange_pct, red_pct = store['warn_orange'], store['warn_red']
            last, paused = store['last_ts'], store['paused']
            ndel = len(store.get('deleted') or [])
            mons = []
            fresh_n = 0
            for key, m in store['monitors'].items():
                mpaused = bool(m.get('mon_paused'))
                fresh = mon_is_online(m, now)
                if fresh:
                    fresh_n += 1
                online = False if mpaused else fresh
                has_mon = mon_has_monitor_page(m)
                op_ts = float(m.get('open_ts') or 0)
                opening = bool(op_ts and now - op_ts < 30 and not (online and has_mon)) and not mpaused
                mons.append({
                    'key': key,
                    'live': live_label(m),
                    'lives': list(m.get('lives') or []),
                    'name': m.get('name') or '',
                    'aavid': m.get('aavid') or '',
                    'acct': m.get('acct') or '',
                    'group_title': m.get('group_title') or '',
                    'balance': m.get('balance'),
                    'daily': m.get('daily') or '',
                    'mode': m.get('mode') or '',
                    'rows_n': 0 if mpaused else len(m.get('rows') or []),
                    'orange_n': 0 if mpaused else len(m.get('orange') or []),
                    'red_n': 0 if mpaused else len(m.get('hits') or []),
                    'last_ts': m.get('last_ts') or 0,
                    'online': online,
                    'refreshing': (not mpaused) and mon_is_refreshing(m, now),
                    'has_monitor_page': has_mon,
                    'opening': opening,
                    'monitor_url': m.get('monitor_url') or '',
                    'alert_paused': bool(m.get('alert_paused')),
                    'mon_paused': mpaused,
                    'plan_types': (dict(m.get('plan_types')) if (m.get('plan_types') is not None and m.get('last_ts')) else None),
                    'ext_ver': m.get('ext_ver') or '',
                    'ext_ver_ts': m.get('ext_ver_ts') or 0,
                    'alias': m.get('alias') or '',
                    'tab_no': int(m.get('tab_no') or 0),
                    'primary_tab_id': int(m.get('primary_tab_id') or 0),
                    'bind_tabs': (list(m.get('bind_tabs')) if isinstance(m.get('bind_tabs'), list) else None),
                    'pages': list(m.get('pages') or []),
                })
        mons.sort(key=lambda x: (x.get('tab_no') or 999, x['live'] or x['name'] or x['key']))
        if pruned:
            # 离线账号的旧红色命中被清掉后：提醒窗同步/收起
            if not hits:
                self.close_alert_if_open()
            elif self.alert_win is not None:
                try:
                    self.alert_win.update_hits(hits, red_pct)
                except Exception:
                    write_crash_log('prune alert://n' + traceback.format_exc())
        try:
            self.acc_hint.configure(
                text=('%d 个账号%s' % (len(mons), (' · 已删 %d' % ndel) if ndel else '')))
        except Exception:
            pass

        for i in self.tree.get_children():
            self.tree.delete(i)
        self.tree_rows = {}
        # 「推荐重建」（流速明显下降）的行：排在橙/红行之后、灰底「接近」行之前；已在橙/红里的不重复插入（在那一行上标建议重建）
        rebuild_rows, _rb_seen = [], set()
        for rr in rebuilds:
            _k2 = (rr.get('monitor') or '', rr.get('id') or rr.get('name') or '')
            if _k2 in _rb_seen:
                continue
            _rb_seen.add(_k2)
            rebuild_rows.append(rr)
        _hot_keys = set((r.get('monitor') or '', r.get('id') or r.get('name') or '') for r in hits + orange)
        show_reb = [r for r in rebuild_rows
                    if (r.get('monitor') or '', r.get('id') or r.get('name') or '') not in _hot_keys]
        near_scored = []
        for _r in rows:
            _k2 = (_r.get('monitor') or '', _r.get('id') or _r.get('name') or '')
            if _k2 in _rb_seen:
                continue
            _ok, _d = near_orange(_r, orange_pct, red_pct)
            if _ok:
                near_scored.append((_d, -(_r.get('pct') or 0), _r))
        near_scored.sort(key=lambda x: (x[0], x[1]))
        near = [r for _d, _p, r in near_scored[:5]]
        for r in hits + orange + show_reb + near:
            pct = r.get('pct')
            lvl = r.get('level') or ''
            is_rb = bool(r.get('rebuild')) and not lvl
            row = dict(r)
            row['level'] = lvl
            room = r.get('live') or r.get('account') or '—'
            tag = row.get('rule_tag') or ''
            rb_txt = ''
            if row.get('rebuild'):
                _hits = [str(x) for x in (row.get('flow_hits') or []) if x]
                rb_txt = '建议重建 · ' + ('；'.join(_hits[:2]) or '流速异常')
            if rb_txt and lvl:
                # 同时命中橙/红：保留橙/红底色，触发规则列最前面标「建议重建·XXX ｜ 原规则」
                _short = '建议重建·' + (str((row.get('flow_hits') or ['流速异常'])[0]))
                tag = ('%s ｜ %s' % (_short, tag)) if tag else _short
            elif rb_txt:
                tag = rb_txt
            elif not lvl:
                tag = ('接近 · ' + (row.get('rule_near_tag') or tag)) if tag else tag
            rv = row.get('roi')
            try:
                roi_txt = ('%.2f' % float(rv)) if rv is not None else '—'
            except (TypeError, ValueError):
                roi_txt = '—'
            fl = row.get('flow')
            try:
                flow_txt = ('%.2f' % float(fl)) if fl is not None else '—'
            except (TypeError, ValueError):
                flow_txt = '—'
            iid = self.tree.insert('', 'end',
                                   values=(room, (ptype_prefix(row) + str(row['name'] or row['id'])),
                                           '%.2f' % row['budget'],
                                           '%.2f' % row['cost'],
                                           ('%.1f%%' % pct) if pct is not None else '—',
                                           roi_txt,
                                           '%.2f' % row['balance'],
                                           flow_txt, tag or '—'),
                                   tags=((lvl or ('rebuild' if is_rb else 'near')),))
            self.tree_rows[iid] = row
        if not rows:
            self.list_hint.configure(text='未读到任务 · 请保留「投放管理→调控」列表页',
                                     fg=ACCENT_D)
        elif hits or orange or show_reb:
            _parts = []
            if hits or orange:
                _parts.append('橙 %d · 红 %d' % (len(orange), len(hits)))
            if show_reb:
                _parts.append('推荐重建 %d 条' % len(show_reb))
            self.list_hint.configure(text=' · '.join(_parts) + ' · 双击行跳转',
                                     fg=(ACCENT_D if hits else (ORANGE_D if orange else FLOW_TAG_COLOR)))
        elif near:
            self.list_hint.configure(text='暂无预警 · 灰底任务已接近橙色预警线', fg=DIM)
        else:
            self.list_hint.configure(text='全部直播间任务均未达到橙色预警线，预算充足', fg=DIM)

        online = fresh_n
        self.stat_hints['orange'].configure(text='橙色预警 · 预算/ROI')
        self.stat_hints['red'].configure(text='红色预警 · 预算/ROI')
        self.stat_hints['rebuild'].configure(text='推荐重建 · 流速↓')
        self.stat_labels['rebuild'].configure(text=str(len(rebuilds)))
        self.stat_labels['rooms'].configure(
            text=('%d/%d' % (online, len(mons))) if mons else '0',
            fg=(GREEN if mons and online == len(mons) else (AMBER if online else ACCENT)))
        self.stat_labels['plans'].configure(text=str(len(plans)))
        self.stat_labels['rows'].configure(text=str(len(rows)))
        self.stat_labels['orange'].configure(text=str(len(orange)))
        self.stat_labels['red'].configure(text=str(len(hits)))

        age = now - last if last else None
        self.clock.configure(text='每 %d 分钟 1 次' % SCAN_PERIOD_MIN)
        if paused:
            self._header_single(DIM, '预警已暂停', MUTED)
        elif not mons:
            if age is None:
                self._header_single(AMBER, '扩展未连接 · 点此安装', ACCENT_D)
            else:
                self._header_single(ACCENT, '已无在线直播间', ACCENT_D)
        elif online == 0:
            self._header_single(ACCENT, '直播间全部掉线 · %s未上报' % fmt_age(age or 0), ACCENT_D)
        elif online == len(mons):
            self._header_single(GREEN, ('监控中 · %d 个直播间' % len(mons)) if len(mons) > 1 else '监控中', TEXT)
            self.clock.configure(text='%s · %d秒前'
                                       % (datetime.fromtimestamp(last).strftime('%H:%M:%S'), int(age or 0)))
        else:
            # 有在线也有掉线：绿点 ● 在线数 + 红点 ● 掉线数分开显示
            self._header_split(online, len(mons) - online)
            self.clock.configure(text='%s · %d秒前'
                                       % (datetime.fromtimestamp(last).strftime('%H:%M:%S'), int(age or 0)))

        self._sync_orange_popup(orange)
        self._render_monitors(mons, now)


    def pop_alert(self, hits):
        fx = alert_fx_now()
        if self.alert_win is not None:
            try:
                self.alert_win.close()          # 用最新的红色命中清单重建预警窗
            except Exception:
                self.alert_win = None
        if fx.get('red_ring') or fx.get('red_popup'):
            self.alert_win = AlertWindow(self, hits, store['warn_red'], level='red',
                                         ring=bool(fx.get('red_ring')),
                                         tip=bool(fx.get('red_popup')))
        else:
            self.alert_win = None
        play_alert_sound('red')

    def _sync_orange_popup(self, orange):
        """橙色预警软件弹窗提醒（「设置 → 预警效果」可开关）：有橙色命中时弹顶部橙色提醒条，清空后自动关闭。"""
        try:
            fx = alert_fx_now()
            on = bool(fx.get('orange_popup')) and not store.get('paused')
            if (not on) or (not orange):
                if self.orange_win is not None:
                    try:
                        self.orange_win.close()
                    except Exception:
                        pass
                    self.orange_win = None
                self._orange_key = ''
                return
            key = '|'.join(sorted(str(r.get('id') or r.get('name') or '') for r in orange))
            if self.orange_win is None or getattr(self.orange_win, '_closed', True):
                self.orange_win = AlertWindow(self, orange, store['warn_orange'], level='orange',
                                              ring=False, tip=True)
                self._orange_key = key
                play_alert_sound('orange')
            elif key != getattr(self, '_orange_key', ''):
                self._orange_key = key
                self.orange_win.update_hits(orange)
                play_alert_sound('orange')
        except Exception:
            write_crash_log('_sync_orange_popup:\n' + traceback.format_exc())

    def close_alert_if_open(self):
        if self.alert_win is not None:
            self.alert_win.close()

    def drain(self):
        try:
            while True:
                kind, data = ui_queue.get_nowait()
                if kind == 'log':
                    self.log_win.append(data)
                elif kind == 'update':
                    self.refresh()
                elif kind == 'alert':
                    self.pop_alert(data)
                elif kind == 'sync_alert':
                    # 红色名单减少（有人加了预算）：原地刷新提醒条，不重建整窗外圈
                    if self.alert_win is not None:
                        try:
                            self.alert_win.update_hits(data, store['warn_red'])
                        except Exception:
                            write_crash_log('sync_alert:\n' + traceback.format_exc())
                elif kind == 'close_alert':
                    self.close_alert_if_open()
                elif kind == 'demo':
                    self.test_alert()
                elif kind == 'auto_update_ext':
                    self.auto_update_extensions()
                elif kind == 'update_checked':
                    self.on_update_checked(data)
                elif kind == 'asst_result':
                    try:
                        assistant_app.handle_asst_result(self, data, sys.modules[__name__])
                    except Exception:
                        write_crash_log('handle_asst_result:\n' + traceback.format_exc())
        except queue.Empty:
            pass
        self.after(200, self.drain)

    def _asst_tick(self):
        """每 1 秒检查一次追投助手：5 分钟联动周期（先后台采样 → 采样完成后再刷新调控页）。窗口最小化 / 在用别的软件时也照常跑。"""
        try:
            assistant_app.auto_tick(self, sys.modules[__name__])
        except Exception:
            write_crash_log('auto_tick:\n' + traceback.format_exc())
        try:
            self.after(1000, self._asst_tick)
        except Exception:
            pass

    def tick(self):
        self.refresh()
        self.after(5000, self.tick)

    def quit_app(self):
        self.destroy()


if __name__ == '__main__':
    if _already_running():
        bring_window_by_title('千川调控预算监控')
        print('监控软件已在运行，已为你切到已打开的窗口。')
        time.sleep(0.8)
        sys.exit(0)
    try:
        App().mainloop()
    except Exception:
        tb = traceback.format_exc()
        try:
            traceback.print_exc()
        except Exception:
            pass
        write_crash_log(tb)
        if getattr(sys, 'frozen', False):
            try:
                ctypes.windll.user32.MessageBoxW(
                    None, '软件遇到错误，已记录到 monitor_error.log：\n\n' + tb[-700:],
                    '千川调控预算监控', 0x10)
            except Exception:
                pass
        else:
            try:
                input('发生错误，按回车退出…')
            except Exception:
                pass
