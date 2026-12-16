# -*- coding: utf-8 -*-
"""
Furnace Control Web App
=======================
Local web app for the KJMTI tube furnace with Yudian AI-858 controller over
the TP5606 wireless transparent link (COM6, 19200 8N1, DTR/RTS on).

AIBUS protocol and the ramp/hold/cool state machine are ported verbatim from
the verified PowerShell skill scripts. One background sampler thread owns the
serial port; HTTP handlers never touch the port directly (all through a lock).
"""
import os, sys, csv, time, glob, threading, datetime, json
import serial
from flask import Flask, render_template, jsonify, request, send_from_directory, Response
import exporter

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, 'data')
os.makedirs(DATA, exist_ok=True)

# ---------------- configuration ----------------
# Resolution order: environment variable > config.json > built-in default.
# Built-in defaults match the original rig (COM6 / 19200 / addr 1 / TP5606
# wireless 8N1) so existing installs keep working unchanged. On another
# machine, edit config.json or set env vars — no source changes needed.
_DEFAULTS = {
    'port': 'COM6',       # serial device; on POSIX use e.g. /dev/ttyUSB0
    'baud': 19200,
    'addr': 1,
    'wireless': True,     # True: TP5606 transparent link, 8N1 + DTR/RTS
                          # False: direct cable, 8E1
    'sample_sec': 2.0,    # live sampling interval
    'host': '127.0.0.1',  # web server bind address
    'http_port': 8888,
}
_ENV = {
    'port': 'FURNACE_PORT', 'baud': 'FURNACE_BAUD', 'addr': 'FURNACE_ADDR',
    'wireless': 'FURNACE_WIRELESS', 'sample_sec': 'FURNACE_SAMPLE_SEC',
    'host': 'FURNACE_HOST', 'http_port': 'APP_PORT',
}
CONFIG_FILE = os.path.join(BASE, 'config.json')


def _load_config():
    cfg = dict(_DEFAULTS)
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, encoding='utf-8') as f:
                user = json.load(f)
            for k in cfg:
                if k in user:
                    cfg[k] = user[k]
    except Exception:
        pass
    for k, ev in _ENV.items():
        if ev not in os.environ:
            continue
        v = os.environ[ev]
        try:
            if k in ('baud', 'addr', 'http_port'):
                v = int(v)
            elif k == 'sample_sec':
                v = float(v)
            elif k == 'wireless':
                v = str(v).strip().lower() in ('1', 'true', 'yes', 'on')
        except ValueError:
            continue
        cfg[k] = v
    return cfg


CFG = _load_config()
DEFAULT_PORT   = CFG['port']
DEFAULT_BAUD   = CFG['baud']
DEFAULT_ADDR   = CFG['addr']
WIRELESS       = CFG['wireless']
SAMPLE_SEC     = CFG['sample_sec']
HTTP_HOST      = CFG['host']
HTTP_PORT      = CFG['http_port']

# ---------------- global state ----------------
lock = threading.Lock()
STATE = {
    'connected': False, 'port': DEFAULT_PORT, 'addr': DEFAULT_ADDR,
    'pv': None, 'sv': None, 'mv': None, 'st': None,
    'last_ok': None, 'comm_fail': 0, 'link_ok': False,
    'dpt_scale': 10,
}
RUN = {
    'active': False, 'phase': 'idle', 'start_ts': None, 'elapsed_s': 0.0,
    'logfile': None, 'target_c': None, 'hold_min': None, 'cool_to': None,
    'alert1_c': 0, 'alert2_c': 0, 'alert1_msg': '', 'alert2_msg': '',
    'fired1': False, 'fired2': False, 'abort': None, 'note': '',
}
ALERTS = []                      # in-memory alert feed for the UI
SERIES = []                      # live ring buffer [t, pv, sv, mv, phase]
MAX_SERIES = 1800
_stop_event = threading.Event()
_run_thread = None

app = Flask(__name__, template_folder='templates', static_folder='static')


# ================= AIBUS link =================
class AibusLink:
    def __init__(self, port, baud=DEFAULT_BAUD, addr=DEFAULT_ADDR, wireless=WIRELESS):
        self.port, self.baud, self.addr, self.wireless = port, baud, addr, wireless
        self.sp = None

    def open(self):
        if self.sp and self.sp.is_open:
            return
        self.sp = serial.Serial(
            port=self.port, baudrate=self.baud,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE if self.wireless else serial.PARITY_EVEN,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.1, write_timeout=1.0,
            dsrdtr=False,
        )
        self.sp.dtr = self.wireless
        self.sp.rts = self.wireless
        time.sleep(0.2)

    def close(self):
        if self.sp and self.sp.is_open:
            try: self.sp.close()
            except Exception: pass
        self.sp = None

    @staticmethod
    def _read_frame(addr, code):
        cs = (code * 256 + 0x52 + addr) & 0xFFFF
        return bytes([0x80 + addr, 0x80 + addr, 0x52, code & 0xFF, 0, 0,
                      cs & 0xFF, (cs >> 8) & 0xFF])

    @staticmethod
    def _write_frame(addr, code, value):
        v = value & 0xFFFF
        cs = (code * 256 + 0x43 + addr + v) & 0xFFFF
        return bytes([0x80 + addr, 0x80 + addr, 0x43, code & 0xFF,
                      v & 0xFF, (v >> 8) & 0xFF, cs & 0xFF, (cs >> 8) & 0xFF])

    def _drain(self, rx_ms=2800, silence_ms=350):
        acc = bytearray(); last = 0.0; t0 = time.monotonic()
        while (time.monotonic() - t0) * 1000 < rx_ms:
            try: n = self.sp.in_waiting
            except Exception: n = 0
            if n:
                chunk = self.sp.read(n)
                if chunk:
                    acc.extend(chunk); last = time.monotonic()
            else:
                if acc and (time.monotonic() - last) * 1000 > silence_ms:
                    break
                time.sleep(0.01)
        return bytes(acc)

    def _scan(self, r, addr):
        if len(r) < 10: return None
        for o in range(len(r) - 9):
            pv  = r[o] + 256 * r[o+1]
            sv  = r[o+2] + 256 * r[o+3]
            mv  = r[o+4]
            st  = r[o+5]
            dat = r[o+6] + 256 * r[o+7]
            crc = r[o+8] + 256 * r[o+9]
            if ((pv + sv + mv + st * 256 + dat + addr) & 0xFFFF) == crc:
                if mv > 127: mv -= 256
                return {'PV': pv, 'SV': sv, 'MV': mv, 'ST': st, 'DAT': dat}
        return None

    def read(self, code):
        """Read a register. 0x00 also returns live PV/SV/MV/ST in the reply."""
        if not self.sp or not self.sp.is_open: return None
        try:
            self.sp.reset_input_buffer()
            self.sp.write(self._read_frame(self.addr, code))
            rx = self._drain()
            return self._scan(rx, self.addr)
        except Exception:
            return None

    def write(self, code, value):
        if not self.sp or not self.sp.is_open: return False
        try:
            self.sp.reset_input_buffer()
            self.sp.write(self._write_frame(self.addr, code, value))
            self._drain()
            return True
        except Exception:
            return False

    def read_live(self):
        return self.read(0x00)


link = AibusLink(DEFAULT_PORT)


# ================= helpers =================
def now_str():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

def push_alert(msg, pv=None, kind='info'):
    item = {'time': now_str(), 'msg': msg, 'pv': pv, 'kind': kind, 'id': len(ALERTS)}
    ALERTS.append(item)
    if len(ALERTS) > 200: ALERTS.pop(0)
    # persist to data/alerts.log
    try:
        with open(os.path.join(DATA, 'alerts.log'), 'a', encoding='utf-8') as f:
            f.write('%s\t%s\tPV=%s\n' % (item['time'], msg, pv))
    except Exception: pass


# ================= background sampler / state machine =================
def sampler():
    global link, SERIES
    while not _stop_event.is_set():
        with lock:
            d = None
            if STATE['connected']:
                try: d = link.read_live()
                except Exception: d = None
            if d and d.get('PV') is not None:
                scale = STATE['dpt_scale']
                STATE['pv'] = round(d['PV'] / scale, 2)
                STATE['sv'] = round(d['SV'] / scale, 2)
                STATE['mv'] = d['MV']
                STATE['st'] = d['ST']
                STATE['last_ok'] = now_str()
                STATE['comm_fail'] = 0
                STATE['link_ok'] = True
                pv = STATE['pv']; sv = STATE['sv']; mv = STATE['mv']
            else:
                STATE['comm_fail'] += 1
                STATE['link_ok'] = False
                pv = STATE['pv']; sv = STATE['sv']; mv = STATE['mv']

            # append live point
            if STATE['connected'] and pv is not None:
                SERIES.append([round(time.time(), 1), pv, sv, mv, RUN['phase']])
                if len(SERIES) > MAX_SERIES: SERIES = SERIES[-MAX_SERIES:]

            # drive the control state machine if a run is active
            if RUN['active'] and STATE['link_ok']:
                _step_state_machine(pv, sv, mv)
            elif RUN['active'] and STATE['comm_fail'] >= 15:
                RUN['active'] = False
                RUN['abort'] = 'comm lost'
                push_alert('通信中断超过15次，实验中止（请检查无线链路/供电）', None, 'error')
                _restore_params()
        _stop_event.wait(SAMPLE_SEC)


def _current_log_writer():
    if not RUN.get('logfile'): return None
    try:
        return open(RUN['logfile'], 'a', encoding='utf-8', newline='')
    except Exception:
        return None


def _step_state_machine(pv, sv, mv):
    """Runs inside the lock, called by the sampler once per sample."""
    t0 = RUN['start_ts'] or time.time()
    el = time.time() - t0
    RUN['elapsed_s'] = round(el, 1)
    phase = RUN['phase']

    # write CSV sample
    f = _current_log_writer()
    if f:
        csv.writer(f).writerow([round(el,1), pv, sv, mv, phase]); f.close()

    target = RUN['target_c'] or 0

    if phase == 'ramp' and pv >= target - 2.0:
        RUN['phase'] = 'hold'
        RUN['hold_start'] = time.time()
        push_alert('达到目标温度 %.1f°C，开始保温 %s 分钟' % (pv, RUN['hold_min']), pv, 'phase')

    elif phase == 'hold':
        hs = RUN.get('hold_start') or time.time()
        if (time.time() - hs) / 60.0 >= RUN['hold_min']:
            link.write(0x1B, 1)  # Srun = stop
            RUN['phase'] = 'cool'
            push_alert('保温结束，停止加热，进入随炉冷却', pv, 'phase')

    elif phase == 'cool':
        # descending threshold alerts (fire once each)
        a1 = RUN.get('alert1_c') or 0
        a2 = RUN.get('alert2_c') or 0
        if a1 and not RUN['fired1'] and pv <= a1:
            RUN['fired1'] = True
            push_alert('⚠ 降温到 %.0f°C：%s' % (a1, RUN['alert1_msg'] or '请操作'), pv, 'action')
        if a2 and not RUN['fired2'] and pv <= a2:
            RUN['fired2'] = True
            push_alert('⚠ 降温到 %.0f°C：%s' % (a2, RUN['alert2_msg'] or '请操作'), pv, 'action')
        if pv <= (RUN['cool_to'] or 40):
            RUN['active'] = False
            RUN['phase'] = 'done'
            push_alert('实验完成：降到 %.1f°C' % pv, pv, 'done')
            _restore_params()
            _finalize_run_name()

    if el >= RUN.get('max_run_min', 300) * 60:
        RUN['active'] = False; RUN['abort'] = 'MaxRunMin'
        push_alert('达到最大运行时间，自动停止', pv, 'error')
        _restore_params()


def _restore_params():
    """Restore pre-experiment instrument state (best-effort, fault tolerant)."""
    if not link.sp or not link.sp.is_open: return
    seq = [
        (0x1B, 1), (0x2A, 0), (0x00, 0), (0x2B, 50),
        (0x18, 1), (0x1B, 0), (0x1B, 1), (0x18, 2),
    ]
    # restore OPH if a full-power run changed it
    orig = RUN.get('orig_oph')
    if orig is not None:
        seq.insert(0, (0x13, int(orig)))
    for code, val in seq:
        try: link.write(code, val)
        except Exception: pass
        time.sleep(0.15)
    push_alert('参数已恢复（Pno=50, SPr=0, SV=0, AUTO/stop%s）'
               % (', OPH=%d' % orig if orig is not None else ''), None, 'phase')


_CN_NUM = ['零','一','二','三','四','五','六','七','八','九','十']
def _cn_number(n):
    """1->一, 10->十, 11->十一 ... 29->二十九."""
    if n <= 10: return _CN_NUM[n]
    if n < 20: return '十' + _CN_NUM[n - 10]
    t, o = divmod(n, 10)
    return _CN_NUM[t] + '十' + ('' if o == 0 else _CN_NUM[o])


def _finalize_run_name():
    """Rename the finished run CSV to:
    YYYYMMDD-HHMMSS-第N炉-<peak>℃-<hold>min-<heat>-<cool>.csv
    Called once when a run reaches phase 'done'.
    """
    src = RUN.get('logfile')
    if not src or not os.path.exists(src):
        return
    try:
        peak = 0.0; hold_times = []
        with open(src, encoding='utf-8', errors='ignore') as f:
            for row in csv.reader(f):
                try:
                    if len(row) < 5: continue
                    t = float(row[0]); pv = float(row[1]); ph = row[4]
                    if pv > peak: peak = pv
                    if ph == 'hold': hold_times.append(t)
                except (ValueError, IndexError):
                    continue
        hold_min = (max(hold_times) - min(hold_times)) / 60.0 if len(hold_times) > 1 else 0.0
        start = datetime.datetime.fromtimestamp(RUN['start_ts'])
        date_str = start.strftime('%Y%m%d')
        time_str = start.strftime('%H%M%S')
        # ordinal = number of already-named runs on the same date + 1
        day_files = [fn for fn in os.listdir(DATA)
                     if fn.startswith(date_str) and fn.endswith('.csv')]
        ordinal = len(day_files) + 1
        heat = '全功率' if RUN.get('full_power') else '程序控制'
        cool = RUN.get('cool_mode') or '随炉冷'
        peak_s = ('%d' % round(peak)) + '℃'
        hold_s = ('%g' % round(hold_min)) + 'min'
        name = '%s-%s-第%s炉-%s-%s-%s-%s.csv' % (
            date_str, time_str, _cn_number(ordinal), peak_s, hold_s, heat, cool)
        dst = os.path.join(DATA, name)
        os.rename(src, dst)
        RUN['logfile'] = dst
        push_alert('数据已归档：%s' % name, None, 'phase')
    except Exception as e:
        push_alert('数据归档失败（保留原文件名）：%s' % e, None, 'error')


# ================= startup / shutdown =================
def start_sampler():
    t = threading.Thread(target=sampler, daemon=True)
    t.start()
    return t


@app.before_request
def _noop():
    pass


# ================= REST API =================
@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/state')
def api_state():
    with lock:
        s = dict(STATE)
    return jsonify(s)


@app.route('/api/live')
def api_live():
    with lock:
        pts = SERIES[-900:]
        r = {k: RUN.get(k) for k in ('active','phase','elapsed_s','target_c',
             'hold_min','cool_to','alert1_c','alert2_c','fired1','fired2','abort')}
    return jsonify({'points': pts, 'run': r, 'alerts': ALERTS[-30:]})


@app.route('/api/connect', methods=['POST'])
def api_connect():
    global link
    data = request.get_json(silent=True) or {}
    port = data.get('port', DEFAULT_PORT)
    addr = int(data.get('addr', DEFAULT_ADDR))
    baud = int(data.get('baud', DEFAULT_BAUD))
    wireless = data.get('wireless', WIRELESS)
    if isinstance(wireless, str):
        wireless = wireless.strip().lower() in ('1', 'true', 'yes', 'on')
    wireless = bool(wireless)
    with lock:
        try:
            link.close()
            link = AibusLink(port, baud, addr, wireless)
            link.open()
            # detect decimal-point scale from dPt register 0x0C
            d = link.read(0x0C)
            scale = 10
            if d and d.get('DAT') is not None:
                raw = int(d['DAT'])
                dec = (raw - 127) if raw >= 128 else raw
                if 0 <= dec <= 3: scale = 10 ** dec
            STATE['dpt_scale'] = scale
            live = link.read_live()
            STATE['connected'] = True
            STATE['port'] = port
            STATE['addr'] = addr
            STATE['baud'] = baud
            STATE['wireless'] = wireless
            STATE['link_ok'] = bool(live)
            if live:
                STATE['pv'] = round(live['PV'] / scale, 2)
                STATE['sv'] = round(live['SV'] / scale, 2)
                STATE['mv'] = live['MV']; STATE['st'] = live['ST']
                STATE['last_ok'] = now_str(); STATE['comm_fail'] = 0
            mode = '无线' if wireless else '直连'
            msg = '已连接 %s (%s %d 8%s1, addr=%d, scale=%d)' % (
                port, mode, baud, 'N' if wireless else 'E', addr, scale)
            if not live: msg += ' — 但暂未收到仪表回复，请检查频点/供电'
            return jsonify({'ok': True, 'msg': msg, 'live': bool(live)})
        except Exception as e:
            STATE['connected'] = False
            return jsonify({'ok': False, 'msg': '连接失败: %s' % e}), 500


@app.route('/api/disconnect', methods=['POST'])
def api_disconnect():
    with lock:
        link.close()
        STATE['connected'] = False; STATE['link_ok'] = False
        STATE['pv'] = STATE['sv'] = STATE['mv'] = STATE['st'] = None
    return jsonify({'ok': True, 'msg': '已断开串口'})


@app.route('/api/control/start', methods=['POST'])
def api_control_start():
    global RUN
    d = request.get_json(silent=True) or {}
    with lock:
        if RUN['active']:
            return jsonify({'ok': False, 'msg': '已有实验正在运行'}), 400
        if not STATE['connected'] or not STATE['link_ok']:
            return jsonify({'ok': False, 'msg': '仪表未连接，请先连接'}), 400
        target = float(d.get('target_c', 300))
        rate = float(d.get('rate_cpm', 20))
        hold = float(d.get('hold_min', 5))
        coolto = float(d.get('cool_to', 40))
        maxrun = int(d.get('max_run_min', 300))
        full_power = bool(d.get('full_power', False))
        cool_mode = d.get('cool_mode', '随炉冷') or '随炉冷'
        if cool_mode not in ('随炉冷', '空冷', '风冷', '水冷'):
            cool_mode = '随炉冷'
        pv0 = STATE['pv'] or 25
        if not (0 < target <= 1200): return jsonify({'ok':False,'msg':'目标温度超出范围'})
        # full-power mode: SPr=0 -> setpoint step -> instrument ramps at max rate;
        # OPH=100 -> no output limit (save original for restore).
        if full_power:
            rate = 0
            spr_raw = 0
        else:
            spr_raw = int(round(rate * 10))
        tgt_raw = int(round(target * STATE['dpt_scale']))

        fn = 'run-%s.csv' % datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        logpath = os.path.join(DATA, fn)
        with open(logpath, 'w', encoding='utf-8', newline='') as f:
            csv.writer(f).writerow(['elapsed_s','PV_C','SV_C','MV_pct','phase'])

        # write instrument params: Pno=0, SPr, SV, Srun=run
        orig_oph = None
        if full_power:
            try:
                o = link.read(0x13)  # OPH
                if o and o.get('DAT') is not None:
                    orig_oph = int(o['DAT'])
            except Exception:
                orig_oph = None
            link.write(0x13, 100)   # OPH=100% (full power)
        link.write(0x2B, 0)
        link.write(0x2A, spr_raw)
        link.write(0x00, tgt_raw)
        link.write(0x1B, 0)

        RUN.update({
            'active': True, 'phase': 'ramp', 'start_ts': time.time(),
            'elapsed_s': 0, 'logfile': logpath, 'target_c': target,
            'hold_min': hold, 'cool_to': coolto, 'max_run_min': maxrun,
            'full_power': full_power, 'orig_oph': orig_oph, 'cool_mode': cool_mode,
            'alert1_c': float(d.get('alert1_c', 0) or 0),
            'alert1_msg': d.get('alert1_msg', '请操作'),
            'alert2_c': int(d.get('alert2_c', 0) or 0),
            'alert2_msg': d.get('alert2_msg', ''),
            'fired1': False, 'fired2': False, 'abort': None,
            'hold_start': None,
        })
        mode_txt = '全功率最快升温(SPr=0, OPH=100)' if full_power else '%.1f°C/min' % rate
        push_alert('实验启动：升温到 %.0f°C (%s) → 保温 %g min → 冷却到 %.0f°C'
                   % (target, mode_txt, hold, coolto), pv0, 'phase')
        return jsonify({'ok': True, 'msg': '实验已启动', 'logfile': fn,
                        'full_power': full_power, 'orig_oph': orig_oph})


@app.route('/api/control/stop', methods=['POST'])
def api_control_stop():
    global RUN
    with lock:
        if not RUN['active']:
            return jsonify({'ok':False,'msg':'当前没有运行中的实验'})
        RUN['active'] = False
        RUN['abort'] = 'manual stop'
        link.write(0x1B, 1)
        _restore_params()
        push_alert('用户手动停止实验', STATE.get('pv'), 'action')
        return jsonify({'ok':True,'msg':'已停止并恢复参数'})


@app.route('/api/runs')
def api_runs():
    files = sorted(glob.glob(os.path.join(DATA, '*.csv')), key=os.path.getmtime, reverse=True)
    out = []
    for p in files:
        name = os.path.basename(p)
        st = os.stat(p)
        rows = 0; peak = None; last = None
        try:
            with open(p, encoding='utf-8', errors='ignore') as f:
                rd = csv.DictReader(f)
                pvs = []
                for row in rd:
                    rows += 1
                    try: pvs.append(float(row.get('PV_C') or 0))
                    except Exception: pass
                if pvs: peak = max(pvs); last = pvs[-1]
        except Exception: pass
        out.append({'name': name, 'size': st.st_size,
                    'mtime': datetime.datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M'),
                    'rows': rows, 'peak': peak, 'last': last})
    return jsonify(out)


@app.route('/api/runs/<name>')
def api_run_data(name):
    if '/' in name or '\\' in name or not name.endswith('.csv'):
        return jsonify({'error':'bad name'}), 400
    path = os.path.join(DATA, name)
    if not os.path.exists(path): return jsonify({'error':'not found'}), 404
    pts = []
    with open(path, encoding='utf-8', errors='ignore') as f:
        for row in csv.DictReader(f):
            try:
                pts.append([float(row['elapsed_s']), float(row['PV_C']),
                            float(row['SV_C']), float(row['MV_pct']), row.get('phase','')])
            except Exception: pass
    return jsonify({'name': name, 'points': pts})


@app.route('/api/export/<name>')
def api_export(name):
    """Export a run as publication-style JPG/PNG."""
    if '/' in name or '\\' in name or not name.endswith('.csv'):
        return jsonify({'error':'bad name'}), 400
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return jsonify({'error':'not found'}), 404
    style = request.args.get('style', 'literature')
    if style not in ('literature', 'color', 'plain'): style = 'literature'
    try: dpi = max(100, min(600, int(request.args.get('dpi', 300))))
    except Exception: dpi = 300
    title = request.args.get('title', '')
    lang = request.args.get('lang', 'en')
    show_mv = request.args.get('mv', '0') in ('1','true','yes')
    grid = request.args.get('grid', '1') not in ('0','false','no')
    fmt = request.args.get('fmt', 'jpg')
    if fmt not in ('jpg','png'): fmt = 'jpg'
    try:
        buf, mime = exporter.render(path, style=style, dpi=dpi, title=title,
                                    lang=lang, show_mv=show_mv, grid=grid, fmt=fmt)
    except Exception as e:
        return jsonify({'error': 'render failed: %s' % e}), 500
    base = name[:-4]
    fname = '%s-%s.%s' % (base, style, fmt)
    resp = Response(buf.getvalue(), mimetype=mime)
    resp.headers['Content-Disposition'] = 'attachment; filename="%s"' % fname
    return resp


@app.route('/api/download/<name>')
def api_download(name):
    """Download the raw CSV of a run."""
    if '/' in name or '\\' in name or not name.endswith('.csv'):
        return jsonify({'error':'bad name'}), 400
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return jsonify({'error':'not found'}), 404
    return send_from_directory(DATA, name, as_attachment=True,
                               download_name=name, mimetype='text/csv')


@app.route('/api/alerts')
def api_alerts():
    return jsonify(ALERTS[-100:])


@app.route('/api/ports')
def api_ports():
    ports = []
    try:
        import serial.tools.list_ports
        ports = [p.device for p in serial.tools.list_ports.comports()]
    except Exception: pass
    return jsonify(ports)


@app.route('/api/config')
def api_config():
    """Current connection defaults (env/file overrides baked in)."""
    return jsonify({
        'port': DEFAULT_PORT, 'baud': DEFAULT_BAUD, 'addr': DEFAULT_ADDR,
        'wireless': WIRELESS, 'sample_sec': SAMPLE_SEC,
        'http_host': HTTP_HOST, 'http_port': HTTP_PORT,
        'config_file': os.path.basename(CONFIG_FILE),
    })


if __name__ == '__main__':
    start_sampler()
    print('Furnace app starting on http://%s:%d' % (HTTP_HOST, HTTP_PORT), flush=True)
    print('config: port=%s baud=%d addr=%d mode=%s' % (
        DEFAULT_PORT, DEFAULT_BAUD, DEFAULT_ADDR,
        'wireless(8N1)' if WIRELESS else 'direct(8E1)'), flush=True)
    app.run(host=HTTP_HOST, port=HTTP_PORT, debug=False, threaded=True, use_reloader=False)
