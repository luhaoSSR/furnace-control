# -*- coding: utf-8 -*-
"""
Heating-curve exporter.
Generates publication-style JPG/PNG figures from a run CSV.

Styles:
  literature - journal style: white bg, serif font, single dark temperature
               curve, phase labels, clean axes (default)
  color      - PV/SV/MV in three colors with a secondary power axis
  plain      - minimal black & white line only

All labels use English by default (journal convention) but can be switched to
Chinese via label_lang='zh' (requires a CJK font on the system).
"""
import io, csv, os
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import AutoLocator

PHASE_LABEL = {'ramp':'heating', 'hold':'holding', 'cool':'cooling', 'done':'done'}

# CJK fonts commonly present on Windows
CJK = ['Microsoft YaHei', 'SimHei', 'SimSun']

# font stacks — include a CJK fallback so user-supplied Chinese titles
# render correctly even when label language is English (e.g. "氧化铝曲线").
SERIF = ['Times New Roman', 'DejaVu Serif'] + CJK + ['serif']
SANS  = ['DejaVu Sans', 'Arial'] + CJK + ['sans-serif']


def load_points(path):
    pts = []
    with open(path, encoding='utf-8', errors='ignore') as f:
        for row in csv.DictReader(f):
            try:
                pts.append({
                    't': float(row['elapsed_s']) / 60.0,  # minutes
                    'pv': float(row['PV_C']),
                    'sv': float(row['SV_C']),
                    'mv': float(row['MV_pct']),
                    'phase': row.get('phase', ''),
                })
            except Exception:
                pass
    return pts


def _set_font(kind, size):
    if kind == 'serif':
        plt.rcParams['font.family'] = SERIF
    elif kind == 'sans':
        plt.rcParams['font.family'] = SANS
    else:  # cjk
        plt.rcParams['font.family'] = CJK
    plt.rcParams['font.size'] = size
    plt.rcParams['axes.titlesize'] = size + 2
    plt.rcParams['axes.labelsize'] = size + 1
    plt.rcParams['legend.fontsize'] = size - 1
    plt.rcParams['xtick.labelsize'] = size - 1
    plt.rcParams['ytick.labelsize'] = size - 1
    plt.rcParams['axes.unicode_minus'] = False


def _phase_spans(pts):
    """Return contiguous (t0, t1, phase) segments."""
    spans = []
    if not pts: return spans
    start = pts[0]['t']; cur = pts[0]['phase']
    for p in pts[1:]:
        if p['phase'] != cur:
            spans.append((start, p['t'], cur))
            start = p['t']; cur = p['phase']
    spans.append((start, pts[-1]['t'], cur))
    return spans


def render(path, style='literature', dpi=300, title='', font_size=12,
           lang='en', show_mv=False, grid=True, figsize=(8, 5.2), fmt='jpg'):
    pts = load_points(path)
    if not pts:
        raise ValueError('no data points')

    font_kind = 'cjk' if lang == 'zh' else ('sans' if style == 'color' else 'serif')
    _set_font(font_kind, font_size)

    # labels
    if lang == 'zh':
        xlab, ylab = '时间 (min)', '温度 (°C)'
        lbl_pv, lbl_sv, lbl_mv = '实测温度', '目标温度', '加热功率'
        title_default = '加热曲线'
    else:
        xlab, ylab = 'Time (min)', 'Temperature (°C)'
        lbl_pv, lbl_sv, lbl_mv = 'PV (measured)', 'SV (setpoint)', 'MV (power)'
        title_default = 'Heating Profile'
    title = title or title_default

    t = [p['t'] for p in pts]
    pv = [p['pv'] for p in pts]
    sv = [p['sv'] for p in pts]
    mv = [p['mv'] for p in pts]

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    fig.patch.set_facecolor('white')
    ax.set_facecolor('white')

    spans = _phase_spans(pts)

    if style == 'literature':
        # Journal style: one dark temperature curve, light phase shading,
        # setpoint as thin dashed line, no power axis unless asked.
        colors = {'ramp':'#2b2b2b', 'hold':'#2b2b2b', 'cool':'#2b2b2b'}
        for t0, t1, ph in spans:
            if ph == 'hold':
                ax.axvspan(t0, t1, color='#e8e8e8', alpha=0.9, zorder=0)
        ax.plot(t, sv, color='#888888', lw=1.0, ls=(0,(4,3)), label=lbl_sv, zorder=2)
        ax.plot(t, pv, color='#1a1a1a', lw=1.6, label=lbl_pv, zorder=3)
        if show_mv:
            ax2 = ax.twinx()
            ax2.plot(t, mv, color='#999999', lw=0.9, alpha=0.7)
            ax2.set_ylabel('Power (%)', color='#666666')
            ax2.set_ylim(0, 105)
            ax2.tick_params(axis='y', colors='#666666', labelsize=font_size-1)
        # annotate each phase at its midpoint (top area)
        ymax = max(pv) if pv else 1
        for t0, t1, ph in spans:
            if t1 - t0 < (t[-1]-t[0])*0.04 or ph not in PHASE_LABEL: continue
            mid = (t0+t1)/2
            ax.text(mid, ymax*0.93, PHASE_LABEL[ph], ha='center', va='top',
                    fontsize=font_size-1, color='#444444', style='italic')
        leg = ax.legend(loc='lower left', frameon=False, ncol=2)
        for line in leg.get_lines(): line.set_linewidth(1.4)

    elif style == 'color':
        ax.plot(t, sv, color='#2f7fd1', lw=1.5, label=lbl_sv, zorder=2)
        ax.plot(t, pv, color='#e05535', lw=1.9, label=lbl_pv, zorder=3)
        for t0, t1, ph in spans:
            if ph == 'hold':
                ax.axvspan(t0, t1, color='#ffd966', alpha=0.25, zorder=0)
        if show_mv:
            ax2 = ax.twinx()
            ax2.fill_between(t, 0, mv, color='#3fb27f', alpha=0.30)
            ax2.plot(t, mv, color='#2f9e6b', lw=1.0)
            ax2.set_ylabel('Power (%)', color='#2f9e6b')
            ax2.set_ylim(0, 105)
            ax2.tick_params(axis='y', colors='#2f9e6b', labelsize=font_size-1)
        ax.legend(loc='lower left', frameon=True, framealpha=0.9, ncol=2)

    else:  # plain
        ax.plot(t, pv, color='black', lw=1.5, label=lbl_pv)
        ax.legend(loc='lower left', frameon=False)

    ax.set_xlabel(xlab)
    ax.set_ylabel(ylab)
    ax.set_title(title, pad=10)
    ax.set_xlim(t[0], t[-1])
    if grid:
        ax.grid(True, color='#dddddd', lw=0.6, alpha=0.7)
    ax.tick_params(direction='in', top=True, right=show_mv)
    for spine in ax.spines.values():
        spine.set_linewidth(0.9)
        spine.set_color('#333333')

    fig.tight_layout()
    buf = io.BytesIO()
    if fmt == 'png':
        fig.savefig(buf, format='png', dpi=dpi, bbox_inches='tight', facecolor='white')
        mime = 'image/png'
    else:
        fig.savefig(buf, format='jpeg', dpi=dpi, bbox_inches='tight',
                    facecolor='white', pil_kwargs={'quality': 94})
        mime = 'image/jpeg'
    plt.close(fig)
    buf.seek(0)
    return buf, mime
