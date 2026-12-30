#!/usr/bin/env python3
"""第一步：把 PDF 拆成可翻译的段落（带坐标和字体信息），并生成分段预览图。

用法: extract.py 论文.pdf 工作目录 [--lang zh] [--pages 1-3] [--translate-refs] [--batch-chars 9000]
产物: segments.json  batches/bNN.json  glossary.json  preview/pNNN.png
"""
import argparse, collections, json, os, re, sys
import fitz
from concurrent.futures import ProcessPoolExecutor

TERMINAL = tuple('.?!:;。？！：；')
CAPTION = re.compile(r'^\s*(Supplementary |Extended Data |Suppl\. )?(Fig(ure)?s?|Tables?|Schemes?|Box|Movie|Video)\b\.?\s*S?\d+(?![\w]*\s*[),;–\-])', re.I)
REFHEAD = re.compile(r'^\W*(\d+\.?\s*)?(references?( and notes)?|bibliography|literature cited|参考文献|参考資料)\s*:?\W*$', re.I)
AFTER_REF = re.compile(r'^\W*(acknowledge?ments?|author contributions?|competing interests?|methods|materials and methods|star\s*.?\s*methods|'
                       r'supplementary|supporting information|appendix|additional information|data availability|funding|figure legends?|extended data|'
                       r'publisher|reporting summary|highlights|online content|peer review)', re.I)
REFITEM = re.compile(r"^\[?\d{1,3}[\].]?\s+[A-Z][\w'’\-]+(\s[A-Z][\w'’\-]+)?,?\s+([A-Z]\.?[\s\-,]*){1,4}.*\b(19|20)\d\d\b", re.S)
# 分行列出的稿件日期（Submitted 6 March 2026 / Accepted …），每行各自成段
DATELINE = re.compile(r'^(re-?submitted|submitted|received|revised|accepted|published)\b[^.;]{0,30}\d.*\b(19|20)\d\d\W*$', re.I)
BULLET = '•●▪◦○◯❍■□◆◇➢►✓'
# 首页的刊名标志和本文引用行，留原文
MASTHEAD = re.compile(r'^(nature|cell|science|the lancet|lancet|jama|bmj|the bmj|blood|immunity|neuron|cancer cell|molecular cell|developmental cell|current biology|'
                      r'the embo journal|embo reports|genome biology|elife|pnas|plos \w+|npj [\w ]+)(\s+(?!line|type|cycle|death|fate)[a-z&]+){0,3}$', re.I)
CITELINE = re.compile(r'^.{2,60},\s*(19|20)\d\d,\s*[A-Z][\w &]+\s\d+,\s*\w+\b.*(©|published by)', re.I)
# PMC 等仓储页加在首页的说明，不属于论文内容
REPO = re.compile(r'^(author manuscript|hhs public access|published in final edited form as\b.*|.{0,80}\b(19|20)\d\d\b.{0,80}\bdoi:?\s*10\.\d{4}\S+)$', re.I)
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')       # 列表缩进等处夹带的不可见控制符，译文字体里没有，会报缺字
SPACES = re.compile(r'[\u00a0\u2000-\u200a\u202f\u205f\u3000\t\r\n ]+')
LIG = {'ﬁ': 'fi', 'ﬂ': 'fl', 'ﬀ': 'ff', 'ﬃ': 'ffi', 'ﬄ': 'ffl', 'ﬅ': 'st', 'ﬆ': 'st', '\u00ad': '-', '\u200b': '', '\ufeff': ''}

# Symbol 字体的私有区字符 → 真正的希腊字母和符号
SYMBOL = dict(zip(range(0xF061, 0xF07B), 'αβχδεφγηιϕκλμνοπθρστυϖωξψζ'))
SYMBOL.update({0xF044: 'Δ', 0xF046: 'Φ', 0xF047: 'Γ', 0xF04C: 'Λ', 0xF050: 'Π', 0xF053: 'Σ', 0xF057: 'Ω', 0xF0B1: '±', 0xF0B0: '°', 0xF0B4: '×',
               0xF0A3: '≤', 0xF0B3: '≥', 0xF0B7: '•', 0xF0A5: '∞', 0xF0AE: '→', 0xF0B9: '≠', 0xF0BB: '≈', 0xF02D: '−', 0xF0D7: '·'})
SYMBOL.update({0xF020 + i: chr(0x20 + i) for i in range(0x20) if 0xF020 + i not in SYMBOL})


def clean(t):
    t = CONTROL.sub('', t.translate(SYMBOL))
    for a, b in LIG.items():
        t = t.replace(a, b)
    return SPACES.sub(' ', t)


def is_bold(s):
    n = s['font'].split('+')[-1]
    return bool(s['flags'] & 16) or bool(re.search(r'bold|black|heavy|semibold|demi|\.B\b|\.B$', n, re.I))


def is_italic(s):
    n = s['font'].split('+')[-1]
    return bool(s['flags'] & 2) or bool(re.search(r'ital|obliq|\.I\b|\.BI?I\b', n, re.I))


def is_sans(s):
    n = s['font']
    if re.search(r'sans|helvet|arial|myriad|univers|frutiger|gothic|calibri|hei|verdana|roboto|gulliver.?sans', n, re.I):
        return True
    return False


def is_obscure(s):
    """出版社改名的字体（AdvOT…、CIDFont…）看不出粗细。"""
    n = s['font'].split('+')[-1]
    return bool(re.match(r'Adv(OT|P|TT|PS)?[0-9a-f]|AdvOT|CIDFont|[A-Z0-9]{6,}$|T\d+|TT\w{4,}', n))


def is_math(s):
    return bool(re.search(r'math|CMSY|CMMI|CMEX|MSBM|MTSY|MTEX|STIX.*Math', s['font'], re.I))


def union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def make_line(spans):
    """由同一行的 span 生成行对象。主字号取字符数最多的字号，基线取主字号 span 的基线。"""
    spans = [s for s in spans if s['text']]
    vis = [s for s in spans if s['text'].strip()]
    if not vis:
        return None
    w = collections.Counter()
    for s in vis:
        w[round(s['size'], 1)] += len(s['text'].strip())
    size = max(w, key=lambda k: (w[k], k))
    ys = collections.Counter()
    for s in vis:
        if round(s['size'], 1) == size:
            ys[round(s['origin'][1], 1)] += len(s['text'].strip())
    y = ys.most_common(1)[0][0]
    base = next(s['origin'][1] for s in vis if round(s['size'], 1) == size and round(s['origin'][1], 1) == y)
    bold = sum(len(s['text']) for s in vis if is_bold(s)) > .6 * sum(len(s['text']) for s in vis)
    col = collections.Counter()
    for s in vis:
        col[s['color']] += len(s['text'].strip())
    fonts = collections.Counter()
    for s in vis:
        if abs(s['size'] - size) < .2:
            fonts[re.sub(r'\+[0-9a-f]{2}$', '', s['font'])] += len(s['text'].strip())
    font, fn = fonts.most_common(1)[0]
    # 用基线和字号推行框，避免字体自带的超大行高（如 MyriadPro）把相邻段落算成重叠
    x0, x1 = min(s['bbox'][0] for s in vis), max(s['bbox'][2] for s in vis)
    return dict(spans=spans, hard=bool(vis[-1].get('hard')), font=font, pure=fn > .8 * sum(fonts.values()), size=size, base=base, bold=bold, color=col.most_common(1)[0][0],
                bbox=[x0, base - size * .78, x1, base + size * .22],
                text=clean(''.join(s['text'] for s in spans)).strip())


def hard_hyphens(spans):
    """有些出版社在真连字符后再放一个软连字符，行末断词则只有连字符。去掉多余的那个，并记住行末是真连字符。"""
    prev = None
    for s in spans:
        keep = []
        for c in s['chars']:
            if c['c'] == '\u00ad' and prev and prev[1]['c'] == '-':
                prev[0]['hard'] = prev[1]
                continue
            keep.append(c)
            if not c['c'].isspace():
                prev = (s, c)
        s['chars'] = keep
    for s in spans:
        if s.get('hard') is not None:
            s['hard'] = s['hard'] is prev[1]
    return spans


def peel_bullets(lines):
    """项目符号与后面的文字分开：符号留在原处不动，只翻译文字，颜色和大小就不会变。"""
    out = []
    for ln in lines:
        vis = [s for s in ln['spans'] if s['text'].strip()]
        if len(vis) > 1 and clean(vis[0]['text']).strip() in tuple(BULLET) and vis[1]['bbox'][0] - vis[0]['bbox'][0] > .7 * ln['size']:
            i = next(k for k, s in enumerate(ln['spans']) if s is vis[0])
            j = next(k for k, s in enumerate(ln['spans']) if s is vis[1])
            head = dict(vis[1], text=vis[1]['text'].lstrip())          # 去掉开头空格，文字起点才准
            if head.get('ink') is not None:
                head['bbox'] = (head['ink'], *vis[1]['bbox'][1:])
            for part in (ln['spans'][:i + 1], [head] + ln['spans'][j + 1:]):
                m = make_line(part)
                m.update({k: v for k, v in ln.items() if k not in m})
                out.append(m)
        else:
            out.append(ln)
    return out


def split_slant(s, level):
    """有些 PDF 用倾斜矩阵把正体字“推”成斜体，字体名和标志都看不出，一个片段里还会正斜混排。
    正体字形框的左边等于落笔点，倾斜后会偏左，据此逐字判断并拆开。"""
    runs = []
    for c in s.pop('chars'):
        sl = level and .03 * s['size'] < c['origin'][0] - c['bbox'][0] < .3 * s['size']
        if runs and (c['c'].isspace() or runs[-1][0] == sl and abs(runs[-1][1][0]['origin'][1] - c['origin'][1]) < .2 * s['size']):   # 同字号但抬高的角标也拆开
            runs[-1][1].append(c)
        else:
            runs.append((sl, [c]))
    out = []
    for sl, cs in runs:
        x = dict(s, text=''.join(c['c'] for c in cs), flags=s['flags'] | 2 if sl else s['flags'],
                 ink=next((c['bbox'][0] for c in cs if not c['c'].isspace()), None))
        if len(runs) > 1:
            x['origin'] = cs[0]['origin']
            x['bbox'] = (min(c['bbox'][0] for c in cs), min(c['bbox'][1] for c in cs), max(c['bbox'][2] for c in cs), max(c['bbox'][3] for c in cs))
        out.append(x)
    return out


def page_lines(page):
    """返回本页水平文字行；同一行被拆开的片段在这里合并。"""
    out, skipped = [], []
    icons = [im['bbox'] for im in page.get_image_info() if im['bbox'][2] - im['bbox'][0] < 30]
    flags = fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP
    for bi, b in enumerate(page.get_text('rawdict', flags=flags)['blocks']):
        if b['type'] != 0:
            continue
        for l in b['lines']:
            l['spans'] = [x for s in hard_hyphens(l['spans']) for x in split_slant(s, abs(l['dir'][0] - 1) < .01)]
        cur = []
        for l in b['lines']:
            if abs(l['dir'][0] - 1) > .01 or all(s.get('alpha', 255) == 0 for s in l['spans']):
                skipped.append(list(l['bbox']))
                continue
            sp = l['spans']
            for s in sp:
                # 空格与上标数字同属一个片段时，记录的基线是空格的，按字形顶部重新推算
                if s['text'][:1].isspace() and s['text'].strip() and s['bbox'][3] - s['bbox'][1] > 1.35 * s['size'] and \
                        s['size'] < .85 * max(x['size'] for x in sp):
                    s['origin'] = (s['origin'][0], s['bbox'][1] + .81 * s['size'])
            ln = make_line(sp)
            if not ln:
                continue
            ln['block'] = bi
            if cur:
                p = cur[-1]
                big = max(p['size'], ln['size'])
                gap = ln['bbox'][0] - p['bbox'][2]
                small = min(p['size'], ln['size']) < .8 * big          # 单独成行的上下标
                same = abs(ln['base'] - p['base']) < (.55 if small else .15) * big
                if same and -.6 * big < gap < .9 * big:
                    space = [dict(p['spans'][-1], text=' ')] if gap > .18 * big else []
                    m = make_line(p['spans'] + space + ln['spans'])
                    m['block'] = bi
                    cur[-1] = m
                    continue
            cur.append(ln)
        # 表格判断：同一文字块内多次出现“同一基线上有并排片段”
        rows = collections.Counter(round(x['base']) for x in cur)
        multi = sum(1 for v in rows.values() if v > 1)
        tab = multi >= 2 and multi >= .3 * len(rows)
        # 两端对齐把词距拉得很大时，一行正文会被拆成几截；非表格块里把它们接回去
        if not tab and len(rows) >= 3 and multi:
            joined = []
            for x in cur:
                p = joined[-1] if joined else None
                if p and rows[round(x['base'])] >= 3 and abs(p['base'] - x['base']) < 1 and 0 < x['bbox'][0] - p['bbox'][2] < 7 * x['size'] and abs(p['size'] - x['size']) < .3 and not any(
                        p['bbox'][2] - 2 < (i[0] + i[2]) / 2 < x['bbox'][0] + 2 and i[1] < x['base'] and i[3] > x['bbox'][1] for i in icons):
                    m = make_line(p['spans'] + [dict(p['spans'][-1], text=' ')] + x['spans'])
                    m['block'] = bi
                    joined[-1] = m
                else:
                    joined.append(x)
            cur = joined
            rows = collections.Counter(round(x['base']) for x in cur)
        for x in cur:
            x['tab'] = tab or rows[round(x['base'])] > 2
        out += peel_bullets(cur)
    return out, skipped


def figure_regions(page):
    """图片和密集矢量图形所在区域；里面的文字默认不翻译。"""
    area = abs(page.rect)
    rs = []
    for im in page.get_image_info():
        r = fitz.Rect(im['bbox']) & page.rect
        if r.width > 40 and r.height > 40:
            rs.append(r)
    # 10pt 网格连通域：每条路径只扫一遍，几十万条路径也能处理
    G = 10
    W, H = page.rect.width, page.rect.height
    grid, anchor = set(), collections.Counter()
    for d in page.get_cdrawings():
        x0, y0, x1, y1 = d['rect']
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, W), min(y1, H)
        if x1 < x0 or y1 < y0:
            continue
        if x1 - x0 >= .97 * W and y1 - y0 >= .5 * H:
            continue
        if y1 - y0 < 1.5 and x1 - x0 > 120:                         # 表格线和分栏线
            continue
        cx0, cy0, cx1, cy1 = int(x0 // G), int(y0 // G), int(x1 // G), int(y1 // G)
        anchor[cx0, cy0] += 1
        if cx0 == cx1 and cy0 == cy1:
            grid.add((cx0, cy0))
        else:
            grid.update((x, y) for x in range(cx0, cx1 + 1) for y in range(cy0, cy1 + 1))
    seen = set()
    for c in grid:
        if c in seen:
            continue
        st, comp = [c], []
        seen.add(c)
        while st:
            x, y = st.pop()
            comp.append((x, y))
            for dx in (-2, -1, 0, 1, 2):
                for dy in (-2, -1, 0, 1, 2):
                    q = (x + dx, y + dy)
                    if q in grid and q not in seen:
                        seen.add(q)
                        st.append(q)
        r = fitz.Rect(min(x for x, _ in comp) * G, min(y for _, y in comp) * G,
                      (max(x for x, _ in comp) + 1) * G, (max(y for _, y in comp) + 1) * G)
        if sum(anchor[q] for q in comp) >= 12 and r.width > 40 and r.height > 40:
            rs.append(r)
    ch = True
    while ch:
        ch = False
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                if (rs[i] + (-4, -4, 4, 4)).intersects(rs[j]):
                    rs[i] = rs[i] | rs[j]
                    del rs[j]
                    ch = True
                    break
            if ch:
                break
    return rs


def first_word_w(line):
    t = line['text']
    w = t.split(' ')[0]
    return (line['bbox'][2] - line['bbox'][0]) * len(w) / max(1, len(t))


def tail_plain(line):
    """这一行开头是粗体、结尾已转为正体。"""
    v = [s for s in line['spans'] if s['text'].strip()]
    return len(v) > 1 and is_bold(v[0]) and not is_bold(v[-1])


def head_bold(line):
    """这一行以粗体开头、后面多是正体（粗体标题的最后几个词）。"""
    v = [s for s in line['spans'] if s['text'].strip()]
    return len(v) > 1 and is_bold(v[0]) and len(v[0]['text'].strip()) > 2 and not is_bold(v[-1])


def continues(seg, ln, lead, rules=()):
    """ln 是否接在 seg 的最后一行后面、属于同一段。"""
    p = seg[-1]
    if p['tab'] or ln['tab']:
        return False
    if ln['text'][:1] in BULLET or p['text'] in BULLET:               # 项目符号总是新的一条
        return False
    if DATELINE.match(p['text']) and (DATELINE.match(ln['text']) or re.match(r'(doi:?\s*)?(https?://|10\.\d{4})', ln['text'], re.I)):
        return False
    # 脚注、单位按编号逐条另起：14These authors… / 15These authors…
    m, q = (re.match(r'^(\d{1,2}|[*†‡§¶#])\s?(?=[A-Z][a-z])', x['text']) for x in (ln, seg[0]))
    if m and q and (not q.group(1).isdigit() or not m.group(1).isdigit() or int(m.group(1)) == int(q.group(1)) + 1):
        return False
    # 图注的粗体标题常在一行中间结束：分界那一行粗细混排，前后仍是同一段，粗体由 <b> 标出
    runin = p['bold'] and not ln['bold'] and CAPTION.match(seg[0]['text']) and all(x['bold'] for x in seg) and (tail_plain(p) or head_bold(ln))
    if abs(p['size'] - ln['size']) > .07 * p['size'] + .05 or p['bold'] != ln['bold'] and not runin:
        return False
    if p['color'] != ln['color'] and len(ln['text']) > 12 and len(p['text']) > 12:
        return False
    # 全大写的彩色大标题下面紧跟另一种颜色的小标题（RESULTS / Wnt signaling…）：各自成段
    if p['bold'] and p['color'] != ln['color'] and len(seg) <= 2 and any(len(re.findall(r'[A-Z]', x['text'])) >= 4 and x['text'].isupper() for x in (p, ln)) and \
            all(s['color'] == x['color'] for x in (p, ln) for s in x['spans'] if s['text'].strip()):
        return False
    # 整行换了字体（常见于小标题接正文），即使字体名看不出粗细也断开
    if not runin and ln['pure'] and ln['font'] != seg[0]['font'] and all(l['pure'] and l['font'] == seg[0]['font'] for l in seg) and len(ln['text']) > 15 and \
            len(seg) <= 4 and (not re.search('ital|obliq|\\.I$', seg[0]['font'] + ln['font'], re.I) or max(l['bbox'][2] for l in seg + [ln]) - p['bbox'][2] > .8 * ln['size']):
        return False
    dy = ln['base'] - p['base']
    ref = seg[-1]['base'] - seg[-2]['base'] if len(seg) > 1 else None
    limit = ref * 1.13 + .3 if ref else max((1.62 if p['block'] == ln['block'] else 1.38) * ln['size'], lead * ln['size'] * 1.1)
    if not .6 * ln['size'] < dy <= limit:
        return False
    x0 = min(l['bbox'][0] for l in seg)
    x1 = max(l['bbox'][2] for l in seg)
    if any(p['base'] - 1 < q[1] and q[3] < ln['base'] - .5 * ln['size'] and q[0] < x1 and q[2] > x0 and q[3] - q[1] < 2 for q in rules):
        return False                                               # 中间隔着横线（表格线、分隔线）
    if ln['bbox'][0] > x1 or ln['bbox'][2] < x0:
        return False
    em = ln['size']
    body_x0 = min(l['bbox'][0] for l in seg[1:]) if len(seg) > 1 else None
    right = max(x1, ln['bbox'][2])
    centered = abs((p['bbox'][0] + p['bbox'][2]) - (ln['bbox'][0] + ln['bbox'][2])) < em and abs(p['bbox'][0] - ln['bbox'][0]) > em
    if not centered:
        if body_x0 is not None and ln['bbox'][0] - body_x0 > .6 * em:       # 首行缩进 → 新段
            return False
        if body_x0 is not None and body_x0 - ln['bbox'][0] > .6 * em:       # 悬挂缩进的下一条
            return False
        if body_x0 is None and abs(ln['bbox'][0] - p['bbox'][0]) > 3.2 * em:
            return False
        if body_x0 is None and ln['bbox'][0] - p['bbox'][0] > .6 * em and p['text'].endswith('.') and not re.match(r'^\W*\d', p['text']):
            return False
    # 上一行没排满而下一行首词本可放下 → 上一段已结束
    if p['text'].endswith(TERMINAL) and right - p['bbox'][2] > first_word_w(ln) + 1.2 * em:
        return False
    if re.match(r'^(\d+\.|[•●▪◦]|\(\d+\)|\[\d+\])\s', ln['text']) and p['text'].endswith(TERMINAL):
        return False
    return True


def render_text(lines):
    """拼接成带标记的文本。标记：<b> <i> <sup> <sub> <a>（与正文颜色不同的引文/链接）。"""
    n = sum(len(l['text']) for l in lines)
    seg_bold = sum(len(l['text']) for l in lines if l['bold']) > .6 * n
    if CAPTION.match(lines[0]['text']) and not lines[-1]['bold']:      # 图注：粗体标题接正体正文，逐处标 <b>，不整段加粗
        seg_bold = False
    main = collections.Counter()
    for l in lines:
        main[l['color']] += len(l['text'])
    main = main.most_common(1)[0][0]
    italic_all = all(is_italic(s) for l in lines for s in l['spans'] if s['text'].strip())
    runs = []                                                      # [标记元组, 文本, 颜色]
    for li, l in enumerate(lines):
        for s in l['spans']:
            t = clean(s['text'])
            if not t:
                continue
            tags = []
            if is_bold(s) and not seg_bold:
                tags.append('b')
            if is_italic(s) and not italic_all:
                tags.append('i')
            off = l['base'] - s['origin'][1]
            if s['size'] < .85 * l['size'] and off > .12 * l['size'] or off > .25 * l['size'] or (s['flags'] & 1 and s['size'] < .9 * l['size']):
                tags.append('sup')
            elif s['size'] < .85 * l['size'] and off < -.03 * l['size']:
                tags.append('sub')
            if s['color'] != main and t.strip():
                tags.append('a')
            if runs and (runs[-1][0] == tags or not t.strip()):
                runs[-1][1] += t
            else:
                runs.append([tags, t, s['color']])
        if li < len(lines) - 1 and runs:
            nxt = lines[li + 1]['text'][:1]
            last = runs[-1][1].rstrip()
            if re.search(r'[A-Za-z]-$', last) and nxt.islower() and not lines[li].get('hard'):
                runs[-1][1] = last[:-1]                             # 行末连字符
            elif re.search(r'[\u3040-\u9fff，。、；：）]$', last) and re.match(r'[\u3040-\u9fff（]', nxt):
                runs[-1][1] = last
            elif last.endswith(('-', '–', '/')):
                runs[-1][1] = last
            else:
                runs[-1][1] = last + ' '
    out, acol = '', None
    for tags, t, c in runs:
        t = t.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        lead_sp, core, tail = re.match(r'^(\s*)(.*?)(\s*)$', t, re.S).groups()
        if 'a' in tags and acol is None:
            acol = c
        if core:
            core = ''.join(f'<{x}>' for x in tags) + core + ''.join(f'</{x}>' for x in reversed(tags))
        out += lead_sp + core + tail
    n = None
    while n != out:                                                # 合并相邻同类标记，译者少抄一堆括号
        n = out
        out = re.sub(r'</(b|i|sup|sub)><\1>', '', out)
        out = re.sub(r'</b>([⁺⁻ ]*(?:ff?[il]?)?)<b>', r'\1', out)    # 连字、上标号借用了别的字体，粗体不算中断
    out = SPACES.sub(' ', out).strip()
    return out, seg_bold, italic_all, main, acol


def strip(t):
    return re.sub(r'</?(b|i|a|sup|sub)>', '', t).replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')


def parse_pages(spec, n):
    if not spec:
        return list(range(n))
    r = []
    for part in spec.split(','):
        a, _, b = part.partition('-')
        r += range(int(a) - 1, min(int(b or a), n))
    return [p for p in r if 0 <= p < n]


def build_segment(lines, pno):
    text, bold, ital, color, acol = render_text(lines)
    bb = lines[0]['bbox']
    for l in lines:
        bb = union(bb, l['bbox'])
    size = collections.Counter()
    for l in lines:
        size[l['size']] += len(l['text'])
    size = size.most_common(1)[0][0]
    em = size
    cx = [(l['bbox'][0] + l['bbox'][2]) / 2 for l in lines]
    align = 'left'
    if len(lines) > 1:
        lefts = [l['bbox'][0] for l in lines[1:]] + [lines[0]['bbox'][0]]
        rights = [l['bbox'][2] for l in lines[:-1]]
        mid = [l['bbox'][0] for l in lines[1:]]
        if max(cx) - min(cx) < em * .6 and max(lefts) - min(lefts) > em and (len(lines) < 4 or max(mid) - min(mid) > em):
            align = 'center'
        elif len(lines) >= 3 and max(rights) - min(rights) < em * .7:
            align = 'justify'
    ind = lines[0]['bbox'][0] - min(l['bbox'][0] for l in lines[1:]) if len(lines) > 1 and align != 'center' else 0
    lead = (lines[-1]['base'] - lines[0]['base']) / (len(lines) - 1) if len(lines) > 1 else 0
    sp = [s for l in lines for s in l['spans'] if s['text'].strip()]
    n = sum(len(s['text']) for s in sp)
    return dict(font=lines[0]['font'], page=pno, bbox=[round(v, 2) for v in bb], size=size, bold=bold, italic=ital, align=align,
                sans=sum(len(s['text']) for s in sp if is_sans(s)) > .5 * n,
                math=round(sum(len(s['text']) for s in sp if is_math(s)) / n, 2),
                obscure=sum(len(s['text']) for s in sp if is_obscure(s)) > .5 * n,
                color=color, link_color=acol, indent=round(ind, 2) if abs(ind) > .4 * em else 0,
                leading=round(lead, 2), nlines=len(lines), first_base=round(lines[0]['base'], 2),
                tab=lines[0]['tab'], text=text,
                erase=[[round(s['bbox'][0], 2), round(s['origin'][1] - s['size'] * .30, 2), round(s['bbox'][2], 2),
                        round(s['origin'][1] - s['size'] * .12, 2)] for s in sp])


def classify(segs, regions, areas, npages, refs_on):
    body = collections.Counter()
    for s in segs:
        if s['nlines'] >= 3:
            body[s['size']] += len(s['text'])
    body = body.most_common(1)[0][0] if body else 10
    fonts = collections.Counter()
    for s in segs:
        if s['nlines'] >= 3 and abs(s['size'] - body) < .2:
            fonts[s['font']] += len(s['text'])
    body_font = fonts.most_common(1)[0][0] if fonts else ''
    # 页眉页脚：处于页面上下边缘且跨页重复（数字归一）
    rep = collections.Counter()
    for s in segs:
        s['_k'] = re.sub(r'\d+', '#', strip(s['text']))[:60]
        if s['_edge']:
            rep[s['_k']] += 1
    first = segs[0]['page'] if segs else 0
    p1 = [s for s in segs if s['page'] == first and first == 0]
    title = max((s for s in p1 if len(strip(s['text'])) > 25 or len(re.findall(r'[\u3040-\u9fff\uac00-\ud7af]', s['text'])) >= 8), key=lambda s: s['size'], default=None)
    absY = next((s['bbox'][1] for s in p1 if re.match(r'^\W*(a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|summary)\b', strip(s['text']), re.I)), None)
    in_ref = False
    ref_style = None
    # 占满整页的图形区：可能是底纹，也可能真是整页大图；标签远多于正文时才当作图
    labels, proses = collections.Counter(), collections.Counter()
    for s in segs:
        w = len(strip(s['text']).split())
        labels[s['page']] += w < 6
        proses[s['page']] += s['nlines'] >= 3 and w > 25
    for p, rs in regions.items():
        if not (labels[p] > 40 and labels[p] > 12 * proses[p]):
            regions[p] = [r for r in rs if abs(r) < .95 * areas[p]]
    for s in segs:
        t = strip(s['text']).strip()
        letters = len(re.findall(r'[^\W\d_]', t))
        words = len(t.split())
        r = fitz.Rect(s['bbox'])
        prose = words >= 15 and words / s['nlines'] >= 5 or words >= 12 and r.width > 180
        near = regions.get(s['page'], [])
        small = s['size'] < .82 * body and words / s['nlines'] < 4 and near
        kind, tr = 'text', True
        if s is title:
            kind = 'title'
        elif s['nlines'] <= 3 and (s['bold'] or s['size'] > body * 1.12 or s['obscure'] and s['font'] != body_font and s['size'] > .95 * body) and len(t) < 220 and not t.endswith('.'):
            kind = 'heading'
        if CAPTION.match(t):
            kind = 'caption'
        if s['tab']:
            kind = 'table'
        if REFHEAD.match(t):
            in_ref, ref_style, kind = True, (s['size'], s['bold'], s['color']), 'heading'
        elif in_ref and (AFTER_REF.match(t) and len(t) < 80 or
                         kind == 'heading' and (s['size'], s['bold'], s['color']) == ref_style or kind == 'caption'):
            in_ref = False
        elif in_ref:
            kind, tr = 'reference', refs_on
        if letters < 2 or s['tab'] and letters < 3 or re.fullmatch(r'[\W\d_]*[A-Za-z]?[\W\d_]*', t):
            kind, tr = 'symbol', False
        elif re.fullmatch(r'(doi:?\s*)?(https?://|www\.|10\.\d{4})\S+|\S+@\S+', t, re.I):
            kind, tr = 'url', False
        elif kind != 'reference' and s['page'] == first and REPO.match(t):
            kind, tr = 'header', False
        elif s['page'] == first and s is not title and s['nlines'] <= 3 and (CITELINE.match(t) or s['nlines'] == 1 and MASTHEAD.match(t) and (not title or r.y1 < title['bbox'][1])):
            kind, tr = 'header', False
        elif words >= 3 and s['size'] < .85 * body and all(re.fullmatch(r'[A-Z][A-Z0-9\-]+[a-z]?\d*', w) for w in t.split()) and sum(bool(re.search(r'\d', w)) for w in t.split()) >= .5 * words:
            kind, tr = 'symbol', False                             # 图里成串的基因名
        elif '\ufffd' in t and words <= 5:
            kind, tr = 'symbol', False                             # 读不出字符的公式碎片，照抄只会写坏
        elif kind == 'table' and (re.match(r'(cat(alog(ue)?)?\b\.?\s*(#|no\b|num)|RRID\b|AB_\d|GSE\d|N/?A$)', t, re.I) or
                                  re.search(r'\d', t) and all(re.search(r'\d', w) or re.fullmatch(r'[\W\d]*[A-Z]{1,5}[\W\d]*', w) for w in t.split())):
            kind, tr = 'symbol', False                             # 货号、编号、纯型号的单元格没有可译内容
        elif s['math'] > .3 or (re.search(r'\(\d+\)\s*$', t) and '=' in t and words < 25):
            kind, tr = 'formula', False
        elif s['_edge'] and (rep[s['_k']] > 1 or s['_far'] and (npages > 1 and r.y1 < 45 or re.search(r'\b(19|20)\d\d\b.*\d', t) and words < 25)):
            kind, tr = 'header', False
        elif not prose and kind not in ('caption', 'title') and any(
                abs(r & (g + ((-40, -40, 40, 40) if small else (-6, -6, 6, 6)))) > .5 * abs(r) for g in near):
            kind, tr = 'figure', False
        elif title and s['page'] == title['page'] and s['bbox'][1] > title['bbox'][3] - 2 and kind != 'heading' or \
                title and s['page'] == title['page'] and s['bbox'][1] > title['bbox'][3] - 2 and '<sup>' in s['text']:
            toks = [w for w in re.split(r'[,;&]|\band\b', re.sub(r'<sup>.*?</sup>', ',', s['text'])) if re.search('[A-Za-z]', w)]
            toks = [strip(w).strip(' *†‡§.') for w in toks]
            names = sum(bool(re.fullmatch(r"([A-Z][\w.'’\-]*|de|van|von|der|la|del|di|da)(\s+([A-Z][\w.'’\-]*|de|van|von|der|la|del|di|da)){1,4}", w)) for w in toks)
            aff = re.search(r'Universit|Department|Institut|Hospital|School|Laborator|Cent(er|re)|College', t)
            if toks and names >= .6 * len(toks) and not aff and (absY is None or s['bbox'][1] < absY) and '<sup>' in s['text']:
                kind, tr = 'authors', False
        if '\ufffd' in t:
            s['warn'] = '含无法识别的字符，请对照预览图'
        s['kind'], s['translate'] = kind, tr
    # 没有“References”标题的文献列表（如 Nature 正刊）：同页有多条“编号 + 作者缩写 + 年份”
    ref = [s for s in segs if s['kind'] in ('text', 'heading', 'table', 'caption') and REFITEM.match(strip(s['text']))]
    cnt = collections.Counter(s['page'] for s in ref)
    for i, s in enumerate(segs):
        if s in ref and cnt[s['page']] >= 5:
            s['kind'], s['translate'] = 'reference', refs_on
            for n in segs[i + 1:i + 3]:                            # 条目折行的剩余部分
                if n['page'] == s['page'] and n['kind'] in ('text', 'heading') and abs(n['size'] - s['size']) < .1 and n['font'] == s['font'] and \
                        n['nlines'] <= 3 and 0 < n['bbox'][1] - s['bbox'][1] < 5 * s['size'] and not n['bold']:
                    n['kind'], n['translate'] = 'reference', refs_on
    # ORCID 图标等会把作者行切碎：紧挨作者行、内容只有人名的片段也算作者
    au = [s for s in segs if s['kind'] == 'authors']
    for s in segs:
        if s['kind'] in ('text', 'heading', 'table') and any(a['page'] == s['page'] for a in au):
            t = re.sub(r'[\d*†‡§#&,;\s]+', ' ', strip(re.sub(r'<sup>.*?</sup>', ' ', s['text']))).strip()
            close = any(a['page'] == s['page'] and abs(a['size'] - s['size']) < .5 and -a['size'] < s['bbox'][1] - a['bbox'][3] < a['size'] and
                        s['bbox'][0] > a['bbox'][0] - 200 for a in au)
            if close and len(t) < 160 and re.fullmatch(r"([A-Z][\w.'’\-]*\s*|and\s+|de\s+|van\s+|von\s+){1,20}", t):
                s['kind'], s['translate'] = 'authors', False
    # 相邻正文跨栏/跨页续接
    flow = [s for s in segs if s['translate'] and s['kind'] == 'text' and s['nlines'] >= 2 and s['font'] == body_font and abs(s['size'] - body) < .3]
    for a, b in zip(flow, flow[1:]):
        ta, tb = strip(a['text']), strip(b['text'])
        if not re.search(r'[.?!:;。？！：；]["”’)\]]*[\d,–\-\s]*$', ta) and b['page'] - a['page'] <= 3 and b['indent'] < .6 * body and (
                a['bbox'][2] - a['erase'][-1][2] < .25 * (a['bbox'][2] - a['bbox'][0]) or tb[:1].islower() or
                re.search(r'(,|\b(the|a|an|of|to|for|and|or|in|on|with|by|from|that|as|at|is|are|was|were))$', ta)):   # 末行没排满又没有续接迹象，说明段落已结束，只是没写句号
            a['joins_next'] = b['id']
    for s in segs:
        s.pop('_k'), s.pop('_edge'), s.pop('_far')
    return body


COL = dict(title=(.8, 0, 0), heading=(.85, .3, 0), text=(0, .45, .85), caption=(0, .55, .3), table=(.5, .2, .7))


def preview_page(pdf, segs, out, p):
    # 先把原页转成底图，再在空白页上叠框：直接在图形极多的页面上画框会慢到不可用
    pix = fitz.open(pdf)[p].get_pixmap(dpi=110)
    k = 72 / 110
    tmp = fitz.open()
    pg = tmp.new_page(width=pix.width * k, height=pix.height * k)
    pg.insert_image(pg.rect, pixmap=pix)
    for tr, col in [(True, c) for c in sorted(set(COL.values()))] + [(False, (.6, .6, .6))]:
        sh = pg.new_shape()                                        # 一次性提交，避免逐个画框的平方级耗时
        hit = 0
        for s in segs:
            if s['translate'] != tr or tr and COL.get(s['kind'], (0, .45, .85)) != col:
                continue
            r = fitz.Rect(s['bbox']) + (-1, -1, 1, 1)
            if not tr and (s['kind'] == 'symbol' or s['kind'] == 'figure' and r.width < 60):
                continue                                           # 图内符号和小标签不画框，免得遮住图
            sh.draw_rect(r)
            hit += 1
        if hit:
            sh.finish(color=col, width=.7, dashes=None if tr else '[2 2] 0')
        for s in segs:
            if s['translate'] == tr and (not tr or COL.get(s['kind'], (0, .45, .85)) == col) and (tr or s['kind'] not in ('symbol', 'figure')):
                sh.insert_text((max(s['bbox'][0], 2), s['bbox'][1] - 1.5), s['id'][1:] + ('' if tr else ' x'), fontsize=6, color=(1, 0, 0) if tr else (.5, .5, .5))
                hit += 1
        if hit:
            sh.commit()
    pg.get_pixmap(dpi=110).save(f'{out}/p{p + 1:03d}.png')


def preview(pdf, segs, out, pages):
    os.makedirs(out, exist_ok=True)
    with pool(len(pages)) as ex:
        list(ex.map(preview_page, [pdf] * len(pages), [[s for s in segs if s['page'] == p] for p in pages], [out] * len(pages), pages))


def write_batches(work, data, limit):
    d = f'{work}/batches'
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):
        os.remove(f'{d}/{f}')
    todo = [s for s in data['segments'] if s['translate']]
    batches, cur, n, seen = [], [], 0, {}
    for s in data['segments']:
        s.pop('same_as', None)
    for s in todo:
        k = (s['kind'], s['text'])
        if s['nlines'] <= 2 and k in seen:                         # 完全相同的单元格、小标题只译一次，回填时自动套用
            s['same_as'] = seen[k]
            continue
        seen[k] = s['id']
        if cur and n + len(s['text']) > limit and (not cur[-1].get('joins_next') or n > 1.3 * limit):
            batches.append(cur)
            cur, n = [], 0
        e = dict(id=s['id'], page=s['page'] + 1, kind=s['kind'], text=s['text'])
        for k in ('joins_next', 'warn'):
            if s.get(k):
                e[k] = s[k]
        cur.append(e)
        n += len(s['text'])
    if cur:
        batches.append(cur)
    g = f'{work}/glossary.json'
    g = json.load(open(g, encoding='utf-8-sig')) if os.path.exists(g) else {}
    for i, b in enumerate(batches, 1):
        txt = ' '.join(strip(e['text']) for e in b)
        t = {k: v for k, v in g.items() if re.search(rf'\b{re.escape(k)}', txt, re.I)}      # 本批用到的术语直接写在批次开头
        with open(f'{d}/b{i:02d}.json', 'w', encoding='utf-8') as f:
            f.write('[\n' + (json.dumps({'terms': t}, ensure_ascii=False) + ',\n' if t else '') + ',\n'.join(json.dumps(e, ensure_ascii=False) for e in b) + '\n]\n')
    todo = [s for s in todo if not s.get('same_as')]
    return len(batches), len(todo), sum(len(s['text']) for s in todo)


def seed_glossary(work, data, lang):
    """把通用术语表里本文出现过的词写进 glossary.json，供翻译和校验共用；已有文件不覆盖。"""
    out = f'{work}/glossary.json'
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'references', f'terms-{lang}.json')
    if os.path.exists(out):
        return 0
    g = {}
    if os.path.exists(base):
        txt = ' '.join(strip(s['text']) for s in data['segments'] if s['translate'])
        g = {k: v for k, v in json.load(open(base, encoding='utf-8')).items() if re.search(rf'\b{re.escape(k)}', txt, re.I)}
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(g, f, ensure_ascii=False, indent=1)
    return len(g)


def pool(n):
    return ProcessPoolExecutor(max(1, min(4, n, (os.cpu_count() or 2) // 2)))


def scan_page(pdf, p):
    doc = fitz.open(pdf)
    pg = doc[p]
    lines, _ = page_lines(pg)
    gaps = collections.Counter()
    for x, y in zip(lines, lines[1:]):
        if x['size'] == y['size'] and 0 < y['base'] - x['base'] < 3 * x['size']:
            gaps[round((y['base'] - x['base']) / x['size'], 1)] += 1
    lead = gaps.most_common(1)[0][0] if gaps else 1.2
    rules = [tuple(d['rect']) for d in pg.get_cdrawings()
             if (d['rect'][3] - d['rect'][1] < 2) != (d['rect'][2] - d['rect'][0] < 2) and
             max(d['rect'][2] - d['rect'][0], d['rect'][3] - d['rect'][1]) > 60][:400]
    groups, segs = [], []
    for ln in lines:
        if groups and continues(groups[-1], ln, lead, rules):
            groups[-1].append(ln)
        else:
            groups.append([ln])
    H = pg.rect.height
    for g in groups:
        s = build_segment(g, p)
        s['_edge'] = s['nlines'] <= 2 and (s['bbox'][3] < .1 * H or s['bbox'][1] > .885 * H)
        s['_far'] = s['bbox'][3] < .075 * H or s['bbox'][1] > .92 * H
        segs.append(s)
    return p, segs, [tuple(r) for r in figure_regions(pg)], rules, sum(len(l['text']) for l in lines), pg.rotation, abs(pg.rect)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pdf')
    ap.add_argument('work')
    ap.add_argument('--pages')
    ap.add_argument('--translate-refs', action='store_true')
    ap.add_argument('--lang', default='zh', help='目标语言，用来预填术语表')
    ap.add_argument('--batch-chars', type=int, default=9000)
    a = ap.parse_args()
    doc = fitz.open(a.pdf)
    if doc.needs_pass:
        sys.exit('PDF 有打开密码，请用户先提供已解锁的文件。')
    os.makedirs(a.work, exist_ok=True)
    pages = parse_pages(a.pages, len(doc))
    if not pages:
        sys.exit(f'--pages 没有选中任何页，本文件共 {len(doc)} 页。')
    segs, regions, rules, areas, empty = [], {}, {}, {}, []
    with pool(len(pages)) as ex:
        for p, ps, rg, ru, n, rot, area in ex.map(scan_page, [a.pdf] * len(pages), pages):
            if rot:
                print(f'警告: 第 {p + 1} 页带旋转属性，回填后要重点检查')
            if n < 40:
                empty.append(p + 1)
            regions[p] = [fitz.Rect(r) for r in rg]
            rules[p], areas[p] = ru, area
            segs += ps
    for i, s in enumerate(segs, 1):
        s['id'] = f's{i:04d}'
    body = classify(segs, regions, areas, len(pages), a.translate_refs)
    data = dict(source=os.path.abspath(a.pdf), pages=pages, body_size=body, batch_chars=a.batch_chars,
                regions={p: [tuple(r) for r in v] for p, v in regions.items()}, rules=rules, segments=segs)
    ng = seed_glossary(a.work, data, a.lang)
    nb, nt, nc = write_batches(a.work, data, a.batch_chars)
    json.dump(data, open(f'{a.work}/segments.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    preview(a.pdf, segs, f'{a.work}/preview', pages)
    print(f'{len(pages)} 页，{len(segs)} 段；待译 {nt} 段、{nc} 字符，分 {nb} 批')
    if ng:
        print(f'glossary.json 已预填 {ng} 个本文出现的常用术语，请补上本文的核心术语')
    print('分类:', dict(collections.Counter(s['kind'] for s in segs)))
    if empty:
        print(f'警告: 第 {empty} 页几乎没有可提取文字，可能是扫描件或整页图，本流程不会翻译这些页')
    bad = [s['id'] for s in segs if s.get('warn')]
    if bad:
        print('含乱码字符的段:', bad[:20])


if __name__ == '__main__':
    main()
