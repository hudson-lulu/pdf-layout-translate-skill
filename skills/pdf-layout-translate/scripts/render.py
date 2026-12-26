#!/usr/bin/env python3
"""把译文按原坐标填回 PDF：只删除被翻译的文字，图片、线条、底色、公式、页眉等保持原样。

render.py 工作目录 输出.pdf --lang zh [--no-dual] [--font 字体文件] [--font-bold 字体文件] [--allow-missing]
产物: 输出.pdf  输出_对照.pdf（左原文右译文）  工作目录/result/pNNN.png  工作目录/render_report.json
"""
import argparse, collections, html, io, json, logging, os, re, statistics, sys
import fitz
from fontTools import subset
from fontTools.ttLib import TTFont, TTCollection
from check import check, TAG

logging.getLogger('fontTools').setLevel(logging.ERROR)

M, MS, W = '/System/Library/Fonts/', '/System/Library/Fonts/Supplemental/', 'C:/Windows/Fonts/'
L = ['/usr/share/fonts/opentype/noto/', '/usr/share/fonts/noto-cjk/', '/usr/share/fonts/google-noto-cjk/', '/usr/share/fonts/truetype/noto/']
LB = ['/usr/share/fonts/truetype/liberation/', '/usr/share/fonts/liberation/', '/usr/share/fonts/liberation-serif/', '/usr/share/fonts/liberation-sans/']


def noto(kind, w, face):
    return [(d + f'Noto{kind}CJK-{w}.ttc', face) for d in L]


# 每种语言三种字形：serif 正文、sans 无衬线、bold 粗体/标题。按顺序取第一个存在的。
CJK_FONTS = {
    'zh': dict(serif=[(MS + 'Songti.ttc', 'Songti SC Regular'), (W + 'simsun.ttc', 'SimSun')] + noto('Serif', 'Regular', 'SC'),
               sans=[(M + 'STHeiti Light.ttc', 'Heiti SC Light'), (W + 'msyh.ttc', 'Microsoft YaHei')] + noto('Sans', 'Regular', 'SC'),
               bold=[(M + 'STHeiti Medium.ttc', 'Heiti SC Medium'), (W + 'msyhbd.ttc', 'Microsoft YaHei Bold'), (W + 'simhei.ttf', '')] + noto('Sans', 'Bold', 'SC')),
    'tw': dict(serif=[(MS + 'Songti.ttc', 'Songti TC Regular'), (W + 'mingliu.ttc', 'PMingLiU')] + noto('Serif', 'Regular', 'TC'),
               sans=[(M + 'STHeiti Light.ttc', 'Heiti TC Light'), (W + 'msjh.ttc', 'Microsoft JhengHei')] + noto('Sans', 'Regular', 'TC'),
               bold=[(M + 'STHeiti Medium.ttc', 'Heiti TC Medium'), (W + 'msjhbd.ttc', 'Microsoft JhengHei Bold')] + noto('Sans', 'Bold', 'TC')),
    'ja': dict(serif=[(M + 'ヒラギノ明朝 ProN.ttc', 'W3'), (W + 'msmincho.ttc', 'MS Mincho'), (W + 'yumin.ttf', '')] + noto('Serif', 'Regular', 'JP'),
               sans=[(M + 'ヒラギノ角ゴシック W3.ttc', 'W3'), (W + 'YuGothM.ttc', ''), (W + 'msgothic.ttc', '')] + noto('Sans', 'Regular', 'JP'),
               bold=[(M + 'ヒラギノ角ゴシック W6.ttc', 'W6'), (W + 'YuGothB.ttc', '')] + noto('Sans', 'Bold', 'JP')),
    'ko': dict(serif=[(MS + 'AppleMyungjo.ttf', ''), (W + 'batang.ttc', 'Batang')] + noto('Serif', 'Regular', 'KR'),
               sans=[(M + 'AppleSDGothicNeo.ttc', 'Regular'), (W + 'malgun.ttf', '')] + noto('Sans', 'Regular', 'KR'),
               bold=[(M + 'AppleSDGothicNeo.ttc', 'Bold'), (W + 'malgunbd.ttf', '')] + noto('Sans', 'Bold', 'KR')),
}


def latin(fam, mac, win, lib):
    r = {}
    for k, m, w, l in (('', '', '', 'Regular'), ('b', ' Bold', 'bd', 'Bold'), ('i', ' Italic', 'i', 'Italic'), ('bi', ' Bold Italic', 'bi', 'BoldItalic')):
        r[k] = [(MS + mac + m + '.ttf', ''), (W + win + w + '.ttf', '')] + [(d + f'{lib}-{l}.ttf', '') for d in LB]
    return r


LATIN = dict(serif=latin('serif', 'Times New Roman', 'times', 'LiberationSerif'), sans=latin('sans', 'Arial', 'arial', 'LiberationSans'))
FALLBACK = [(MS + 'Arial Unicode.ttf', ''), (MS + 'STIXGeneral.otf', ''), (W + 'seguisym.ttf', ''), (W + 'arial.ttf', ''),
            ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', ''), ('/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf', '')]
BASE14 = {('serif', ''): 'tiro', ('serif', 'b'): 'tibo', ('serif', 'i'): 'tiit', ('serif', 'bi'): 'tibi',
          ('sans', ''): 'helv', ('sans', 'b'): 'hebo', ('sans', 'i'): 'heit', ('sans', 'bi'): 'hebi'}

NO_START = set('，。、；：？！）》」』】〕〉％%…”’)]},.;:?!·ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ')
NO_END = set('（《「『【〔〈“‘([{')
AMBIG = set('“”‘’…—·')


def is_cjk(c):
    o = ord(c)
    return 0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or 0x20000 <= o <= 0x3FFFF


class Fonts:
    """只嵌入译文用到的字形，输出文件小，也不依赖读者电脑上的字体。"""

    def __init__(self, lang, chars, user=None, user_bold=None):
        self.chars, self.cache, self.missing, self.used = chars, {}, collections.Counter(), {}
        key = 'tw' if lang.lower() in ('zh-tw', 'zh-hk', 'zh-hant') else lang[:2].lower()
        self.cjk_lang = key in CJK_FONTS
        table = {k: list(v) for k, v in CJK_FONTS.get(key, CJK_FONTS['zh']).items()}
        if user:
            for k in ('serif', 'sans', 'bold'):
                table[k].insert(0, (user, ''))
        if user_bold:
            table['bold'].insert(0, (user_bold, ''))
        self.table = table
        self.user_latin = None if self.cjk_lang else (user, user_bold)

    def visible(self, f):
        """真正写进 PDF 再渲染一次，确认字形画得出来。"""
        cs = [c for c in sorted(self.chars, key=lambda c: -ord(c)) if c.isalnum() and f.has_glyph(ord(c))][:3]
        for c in cs:
            d = fitz.open()
            p = d.new_page(width=40, height=40)
            tw = fitz.TextWriter(p.rect)
            tw.append((5, 30), c, font=f, fontsize=24)
            tw.write_text(p)
            d = fitz.open('pdf', d.tobytes())
            if min(d[0].get_pixmap(colorspace=fitz.csGRAY).samples) > 128:
                return False
        return True

    def load(self, cands, name):
        if name in self.cache:
            return self.cache[name]
        f = None
        for path, face in cands:
            if not os.path.exists(path):
                continue
            try:
                num = -1
                if path.lower().endswith(('.ttc', '.otc')):
                    names = [x['name'].getDebugName(4) or '' for x in TTCollection(path, lazy=True).fonts]
                    num = next((i for i, n in enumerate(names) if n == face), None)
                    if num is None:
                        num = next((i for i, n in enumerate(names) if face and face in n.split() + n.split('-')), 0)
                tt = TTFont(path, fontNumber=num, lazy=True)
                o = subset.Options()
                o.layout_features, o.notdef_outline, o.name_IDs, o.hinting = [], True, [1, 2, 4, 6], False
                o.drop_tables += ['morx', 'mort', 'feat', 'kerx', 'BASE', 'vhea', 'vmtx', 'VORG', 'GSUB', 'GPOS', 'GDEF', 'DSIG', 'trak', 'prop', 'lcar', 'opbd', 'bsln', 'just', 'Zapf', 'ltag', 'meta', 'EBDT', 'EBLC', 'EBSC']
                o.retain_gids = 'CFF ' in tt or 'CFF2' in tt      # CID 字体裁剪后若重排编号，PDF 里会显示空白
                sb = subset.Subsetter(o)
                sb.populate(unicodes=[ord(c) for c in self.chars | set(' .-?')])
                sb.subset(tt)
                buf = io.BytesIO()
                tt.save(buf)
                f = fitz.Font(fontbuffer=buf.getvalue())
                if not self.visible(f):
                    f = None
                    raise ValueError('裁剪后字形显示为空白')
                self.used[name] = f'{os.path.basename(path)} {face}'.strip()
                break
            except Exception as e:                                  # 个别系统字体损坏或格式特殊时换下一个
                print(f'提示: 字体 {path} 不可用（{e}），改用下一候选')
        self.cache[name] = f
        return f

    def pick(self, c, sans, bold, ital, cjk):
        """返回能显示字符 c 的字体。"""
        order = []
        ck = 'bold' if bold else 'sans' if sans else 'serif'
        lk = ('b' if bold else '') + ('i' if ital else '')
        fam = 'sans' if sans else 'serif'
        lat = LATIN[fam][lk]
        if self.user_latin and any(self.user_latin):
            lat = [((self.user_latin[1] if bold else None) or self.user_latin[0] or '', '')] + lat
        C = lambda: self.load(self.table[ck], 'cjk-' + ck)
        A = lambda: self.load(lat, f'latin-{fam}{lk}')
        F = lambda: self.load(FALLBACK, 'fallback')
        D = lambda: self.cache.setdefault('droid', fitz.Font('cjk'))
        T = lambda: self.cache.setdefault('b14' + fam + lk, fitz.Font(BASE14[fam, lk]))
        for get in ((C, D, A, F) if cjk else (A, T, F, C, D)):
            f = get()
            if f and f.has_glyph(ord(c)):
                return f
        self.missing[c] += 1
        return None


def parse(text):
    """带标记文本 → [(字符, 标记集合)]"""
    out, st, pos = [], [], 0
    for m in list(TAG.finditer(text)) + [None]:
        chunk = html.unescape(text[pos:m.start()] if m else text[pos:])
        out += [(c, frozenset(st)) for c in chunk.replace('\n', ' ')]
        if m:
            if m.group(0)[1] != '/':
                st.append(m.group(1))
            elif st:
                st.pop()
            pos = m.end()
    return out


class Atom:
    __slots__ = ('chars', 'w', 'space', 'gap', 'trim')
    # chars: [(字符, 字体, 相对字号, 升降, 是否链接色)]；w 为字号=1 时的宽度；gap 为其后的空隙


def atoms(text, seg, F):
    chars = parse(text)
    n = len(chars)
    res = []
    prev_break = True
    for i, (c, tg) in enumerate(chars):
        pc = next((x for x, _ in reversed(chars[max(0, i - 3):i]) if x != ' '), '')
        nc = next((x for x, _ in chars[i + 1:i + 4] if x != ' '), '')
        cj = is_cjk(c) or F.cjk_lang and c in AMBIG and (pc and is_cjk(pc) or nc and is_cjk(nc))
        if c == ' ':
            if res:
                res[-1].space = True
            prev_break = True
            continue
        f = F.pick(c, seg['sans'], seg['bold'] or 'b' in tg or cj and seg.get('cjk_bold'), 'i' in tg and not cj, cj)
        if f is None:
            c, f = '?', F.pick('?', False, False, False, False)
        k, rise = (.66, .36) if 'sup' in tg else (.66, -.14) if 'sub' in tg else (1, 0)
        w = f.glyph_advance(ord(c)) * k
        item = (c, f, k, rise, 'a' in tg)
        last = res[-1].chars[-1][0] if res else ''
        glue = res and not prev_break and (
            (not cj and not is_cjk(last) and not (F.cjk_lang and last in AMBIG and cj)) or c in NO_START or last in NO_END or rise)
        if glue and not rise and res[-1].chars[-1][3] and c.isalnum():
            glue = False                                           # 上标之后（如 GATA3+IL13+）允许换行
        if glue and not cj and last in '-–/' and rise == 0 and c.isalpha() and len(res[-1].chars) > 3:
            glue = False
        if res and prev_break and res[-1].space and (c in NO_START and is_cjk(last)):
            glue, res[-1].space = True, False
        if glue:
            res[-1].chars.append(item)
            res[-1].w += w
        else:
            a = Atom()
            a.chars, a.w, a.space, a.gap, a.trim = [item], w, False, 0, 0
            res.append(a)
        prev_break = False
    for a, b in zip(res, res[1:]):
        x, y = a.chars[-1], b.chars[0]
        xc, yc = is_cjk(x[0]), is_cjk(y[0])
        if xc != yc and (x[0] if not xc else y[0]).isalnum() and (x[0] if xc else y[0]) not in NO_START | NO_END and not y[3]:
            a.gap = .2                                             # 中西文之间的窄空隙
        elif a.space:
            a.gap = 0 if xc and yc and not ('\uac00' <= x[0] <= '\ud7af' or '\uac00' <= y[0] <= '\ud7af') else .25   # 韩语保留词间空格
    for a in res:
        if a.chars[-1][0] in '，。、；：？！）》」』】〕':
            a.trim = .45                                           # 行末标点只占半个字宽
    return res


def split_long(ats, width):
    out = []
    for a in ats:
        if a.w <= width:
            out.append(a)
            continue
        cur, w = [], 0
        for it in a.chars:
            cw = it[1].glyph_advance(ord(it[0])) * it[2]
            if cur and w + cw > width:
                b = Atom()
                b.chars, b.w, b.space, b.gap, b.trim = cur, w, False, 0, 0
                out.append(b)
                cur, w = [], 0
            cur.append(it)
            w += cw
        b = Atom()
        b.chars, b.w, b.space, b.gap, b.trim = cur, w, a.space, a.gap, a.trim
        out.append(b)
    return out


def breaks(ats, width, indent):
    """贪心断行，宽度以“字号”为单位。indent 为首行相对其余行的偏移。"""
    lines, cur, w = [], [], 0
    first, rest = width - max(indent, 0), width + min(indent, 0)
    lim = first
    for a in split_long(ats, max(1, min(first, rest))):
        if cur and w + a.w - a.trim > lim + 1e-6:
            lines.append(cur)
            cur, w, lim = [], 0, rest
        cur.append(a)
        w += a.w + a.gap
    if cur:
        lines.append(cur)
    return lines


def plan(doc, segs, tr, F, data):
    """确定每段可用宽度、字号、行距。同类段落共用字号，避免版面忽大忽小。"""
    cj = F.cjk_lang
    MINL, WANT, MAXL = (1.2, 1.42, 1.85) if cj else (1.06, 1.16, 1.5)
    allp = collections.defaultdict(list)
    for s in data['segments']:
        allp[s['page']].append(s)
    items = []
    for s in segs:
        pg = doc[s['page']]
        x0, y0, x1, y1 = s['bbox']
        others = [o['bbox'] for o in allp[s['page']] if o is not s]
        others += [r for r in data['regions'].get(str(s['page']), []) if not fitz.Rect(r).intersects(fitz.Rect(s['bbox']))]
        others += [r for r in data['rules'].get(str(s['page']), [])]
        cols = [o for o in allp[s['page']] if o['nlines'] >= 3 and not o['tab']]
        right = max([o['bbox'][2] for o in allp[s['page']]] + [x1])
        align = s['align']
        host = next((o['bbox'] for o in cols if o is not s and s['nlines'] == 1 and not s['tab'] and
                     abs((o['bbox'][0] + o['bbox'][2] - x0 - x1) / 2) < 3 and x0 > o['bbox'][0] + 2 * s['size']), None)
        # 左边对齐同一条线的邻段（目录、小标题清单、同样缩进的段首）说明它本来就靠左，只是长度碰巧居中；人工指定过对齐的也不改。
        # 没有完整单词的是公式碎片，仍按居中处理
        flush = re.search(r'[^\W\d_]{4,}', TAG.sub('', s['text'])) and any(o is not s and abs(o['bbox'][0] + max(o['indent'], 0) - x0) < 1.5 and abs(o['bbox'][1] - y0) < 15 * s['size']
                    and abs((o['bbox'][0] + o['bbox'][2] - x0 - x1) / 2) > 3 for o in allp[s['page']])
        if host and not flush and not s.get('align_set'):
            align = 'center'
        band = [o for o in others if o[1] < y1 - 1 and o[3] > y0 + 1]
        if align == 'center':
            c = (x0 + x1) / 2
            half = min([right - c, c - 20] + [abs(o[0] - c) - 4 for o in band if o[0] > c] + [abs(c - o[2]) - 4 for o in band if o[2] < c])
            if half > (x1 - x0) / 2:
                x0, x1 = c - half, c + half
        elif s['nlines'] <= 2 or align == 'left':
            same = [o['bbox'][2] for o in cols if abs(o['bbox'][0] - x0) < 24]
            lim = max(same) if same and max(same) > x1 - 2 else right if s['nlines'] <= 2 else x1
            lim = min([lim] + [o[0] - 4 for o in band if o[0] >= x1 - 1])
            x1 = max(x1, lim)
        below = [o[1] for o in others if o[0] < x1 - 2 and o[2] > x0 + 2 and o[1] > y1 - 2]
        slack = max(0, min([min(below) - y1 - 1.5] if below else [pg.rect.height * .95 - y1]))
        H = max(0, y1 - .22 * s['size'] - s['first_base'])
        # 有别的段（如行末的邮箱）嵌在本段最后几行里：优先排在它上方
        inner = [o['bbox'][1] for o in allp[s['page']] if o is not s and s['nlines'] > 2 and s['bbox'][1] + 1.5 * s['size'] < o['bbox'][1] < y1 - 2
                 and o['bbox'][0] < x1 - 2 and o['bbox'][2] > x0 + 2]
        if inner:
            cut = max(0, min(inner) - .1 * s['size'] - s['first_base'])
            slack, H = slack + max(0, H - cut), min(H, cut)
        items.append(dict(s=s, x0=x0, width=x1 - x0, H=H, slack=min(slack, 3 * s['size']), align=align, atoms=atoms(tr[s['id']], s, F)))

    def nl(it, z):
        return len(breaks(it['atoms'], it['width'] / z, it['s']['indent'] / z))
    groups = collections.defaultdict(list)
    for it in items:
        s = it['s']
        groups[round(s['size'] * 2) / 2, s['bold'], s['sans'], s['nlines'] > 2, s['kind'] in ('caption', 'reference', 'table')].append(it)
    for key, g in groups.items():
        src = statistics.median(i['s']['size'] for i in g)
        top = 1.1 if key[3] and cj else 1.0
        scale = top
        while scale > .8:
            z = src * scale
            ok = sum((nl(i, z) - 1) * WANT * z <= i['H'] + .3 * z or nl(i, z) == 1 for i in g)
            if ok >= .85 * len(g):
                break
            scale -= .02
        z = src * scale
        # 末行到下一段首行也要留出一个行距，所以按 (高度+原行距)/行数 估算
        leads = [(i['H'] + min(i['slack'], z) + (i['s']['leading'] or z)) / nl(i, z) / z for i in g if nl(i, z) > 2]
        L0 = min(MAXL if key[3] and g[0]['s']['kind'] != 'title' else min(MAXL, 1.45), max(MINL, statistics.median(leads))) if leads else WANT
        for i in g:
            # 先按正常行距略缩字号，再收紧行距，最后才继续缩；不低于原字号的 72%，免得和原文差别太大
            orig, room = i['s']['size'], None
            for minl, low in ((MINL, .85), (1.0 if i['s']['nlines'] <= 3 else min(MINL, 1.1), .72)):
                size = z
                while room is None:
                    n = nl(i, size)
                    need = 0 if n == 1 else (n - 1) * minl * size
                    if need <= i['H'] + .15 * size:
                        room = i['H']
                    elif need <= i['H'] + i['slack']:
                        room = i['H'] + i['slack']
                    elif size - .1 < low * orig:
                        break
                    else:
                        size -= .1
                if room is not None:
                    break
            else:
                room, i['overflow'] = i['H'] + i['slack'], True
            i['n'], i['size'] = n, size
            i['lead'] = 0 if n == 1 else max(minl * size, min(room / (n - 1), max((room + (i['s']['leading'] or size)) / n, minl * size), L0 * 1.06 * size))
            i['shrunk'] = size < .85 * i['s']['size']
    return items


def rgb(c):
    return ((c >> 16 & 255) / 255, (c >> 8 & 255) / 255, (c & 255) / 255)


def draw(it, writers, rect):
    """排版一段，返回逐字位置，供重建链接使用。"""
    s, z = it['s'], it['size']
    width, ind = it['width'] / z, s['indent'] / z
    lines = breaks(it['atoms'], width, ind)
    base = s['first_base'] + max(0, z - s['size']) * .8
    placed = []
    for li, ln in enumerate(lines):
        off = (max(ind, 0) if li == 0 else max(-ind, 0))
        avail = width - off
        w = sum(a.w + a.gap for a in ln) - ln[-1].gap
        x, extra = off, 0
        free = avail - w + ln[-1].trim
        if it['align'] == 'center':
            x = off + (avail - w) / 2
        elif it['align'] == 'justify' and li < len(lines) - 1 and len(ln) > 1:
            if any(is_cjk(c[0]) for a in ln for c in a.chars):
                spots = [1] * (len(ln) - 1)
            else:
                spots = [1 if a.gap else 0 for a in ln[:-1]]
            if sum(spots) and free / sum(spots) < (.22 if len(spots) > 8 else .5):
                extra = free / sum(spots)
                it_sp = spots
        y = base + li * it['lead']
        for ai, a in enumerate(ln):
            for c, f, k, rise, link in a.chars:
                col = s['link_color'] if link and s['link_color'] is not None else s['color']
                tw = writers.setdefault(col, fitz.TextWriter(rect))
                px, py = it['x0'] + x * z, y - rise * z
                tw.append((px, py), c, font=f, fontsize=z * k)
                adv = f.glyph_advance(ord(c)) * k
                placed.append((c, px, y - .8 * z, px + adv * z, y + .22 * z, li))
                x += adv
            x += a.gap + (extra * it_sp[ai] if extra and ai < len(ln) - 1 else 0)
    return placed


def relink(page, links, placed, lost):
    """按出现顺序把原链接（引文、图号、网址）对应到译文里的同一串字符上。"""
    txt = ''.join(p[0] for p in placed)
    cur = 0
    for l, t in links:
        t = re.sub(r'\s+', '', t).strip('.,;()[]，。')
        m = re.search(r'\d+[a-z]?(?:[–\-,.]\d+)*', t)
        i = -1
        for cand in filter(None, (t, m and m.group(0))):
            i = txt.find(cand, cur)
            i = i if i >= 0 else txt.find(cand)
            if i >= 0:
                t = cand
                break
        if i < 0:
            lost.append(t)
            continue
        cur = i + len(t)
        by = collections.defaultdict(list)
        for p in placed[i:i + len(t)]:
            by[p[5]].append(p)
        for ps in by.values():
            new = {k: v for k, v in l.items() if k in ('kind', 'uri', 'page', 'to', 'zoom', 'file')}
            if new['kind'] == fitz.LINK_NAMED:
                if l.get('page', -1) is None or int(l.get('page', -1)) < 0:
                    continue
                new['kind'], new['page'] = fitz.LINK_GOTO, int(l['page'])
            new['from'] = fitz.Rect(min(p[1] for p in ps), ps[0][2], max(p[3] for p in ps), ps[0][4])
            try:
                page.insert_link(new)
            except Exception:
                lost.append(t)


def merge_rects(rs):
    """同一行相邻的擦除条合并，减少标记数量。"""
    out = []
    for r in rs:
        if out and abs(out[-1][1] - r[1]) < .5 and abs(out[-1][3] - r[3]) < .5 and -1 < r[0] - out[-1][2] < 4:
            out[-1] = [out[-1][0], r[1], r[2], r[3]]
        else:
            out.append(list(r))
    return out


def visual_diff(src, out, p, boxes):
    """译文区域以外的像素应与原文一致，返回变化像素占比。"""
    a, b = (d[p].get_pixmap(dpi=50, colorspace=fitz.csGRAY, alpha=False) for d in (src, out))
    k, w = 50 / 72, a.width
    A, B_ = bytearray(a.samples), bytearray(b.samples)
    for r in boxes:
        x0, x1 = max(0, int((r[0] - 4) * k)), min(w, int((r[2] + 4) * k) + 1)
        for y in range(max(0, int((r[1] - 4) * k)), min(a.height, int((r[3] + 4) * k) + 1)):
            A[y * w + x0:y * w + x1] = B_[y * w + x0:y * w + x1]
    return sum(abs(x - y) > 60 for x, y in zip(A, B_)) / len(A)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('work')
    ap.add_argument('out')
    ap.add_argument('--lang', default='zh')
    ap.add_argument('--no-dual', action='store_true')
    ap.add_argument('--font')
    ap.add_argument('--font-bold')
    ap.add_argument('--allow-missing', action='store_true', help='缺译文的段保留原文（试排用）')
    a = ap.parse_args()
    if a.lang[:2].lower() in ('ar', 'he', 'fa', 'ur', 'hi', 'th', 'bn', 'ta', 'my', 'km', 'lo'):
        sys.exit(f'暂不支持 {a.lang}：该文字需要从右向左或复杂字形排版，直接回填会出错。')
    data, tr, errs, _ = check(a.work, a.lang)
    if a.allow_missing:
        errs = [e for e in errs if not e.startswith('缺译文')]
    if errs:
        sys.exit('译文有错误，先修正再回填：\n' + '\n'.join(errs))
    if os.path.abspath(a.out) == data['source']:
        sys.exit('输出文件不能覆盖原文。')
    segs = [s for s in data['segments'] if s['translate'] and (tr.get(s['id']) or '').strip()]
    for s in segs:                                                 # 标题用黑体；出版社改名字体看不出粗细，按粗体处理
        if s['kind'] in ('title', 'heading') and not s['italic']:
            s['cjk_bold'] = True
            s['bold'] = s['bold'] or s['obscure']
    F = Fonts(a.lang, {c for s in segs for c in html.unescape(TAG.sub('', tr[s['id']]))}, a.font, a.font_bold)
    src, doc = fitz.open(data['source']), fitz.open(data['source'])
    if doc.needs_pass or doc.is_encrypted:
        sys.exit('PDF 已加密。')
    items = plan(doc, segs, tr, F, data)
    report = dict(pages={}, overflow=[], shrunk=[], lost_links=[], fonts={})
    bypage = collections.defaultdict(list)
    for it in items:
        bypage[it['s']['page']].append(it)
    for p in data['pages']:
        page, its = doc[p], bypage[p]
        if not its:
            continue
        owned = collections.defaultdict(list)
        opg = src[p]                                               # 保持引用，否则 textpage 会失效
        otp = opg.get_textpage(flags=fitz.TEXT_PRESERVE_WHITESPACE)
        ochars = None
        for l in page.get_links():
            c = l['from']
            mid = fitz.Point((c.x0 + c.x1) / 2, (c.y0 + c.y1) / 2)
            it = next((i for i in its if (fitz.Rect(i['s']['bbox']) + (-1, -3, 1, 3)).contains(mid)), None)
            if it:
                if ochars is None:
                    ochars = [(ch['c'], (ch['bbox'][0] + ch['bbox'][2]) / 2, (ch['bbox'][1] + ch['bbox'][3]) / 2)
                              for b in opg.get_text('rawdict', textpage=otp)['blocks'] if b['type'] == 0
                              for x in b['lines'] for sp in x['spans'] for ch in sp['chars']]
                t = ''.join(ch for ch, x, y in ochars if c.x0 - .5 <= x <= c.x1 + .5 and c.y0 - 1 <= y <= c.y1 + 1)
                owned[it['s']['id']].append((l, t))
                page.delete_link(l)
        for it in its:
            for r in merge_rects(it['s']['erase']):
                page.add_redact_annot(fitz.Rect(r), fill=False, cross_out=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE, text=fitz.PDF_REDACT_TEXT_REMOVE)
        writers = {}
        boxes = []
        for it in its:
            placed = draw(it, writers, page.rect)
            boxes += [it['s']['bbox'], (min(c[1] for c in placed), min(c[2] for c in placed), max(c[3] for c in placed), max(c[4] for c in placed))]
            links = sorted(owned[it['s']['id']], key=lambda x: (round(x[0]['from'].y0 / it['s']['size']), x[0]['from'].x0))
            relink(page, links, placed, report['lost_links'])
            for k in ('overflow', 'shrunk'):
                if it.get(k):
                    report[k].append(it['s']['id'])
        for col, tw in writers.items():
            tw.write_text(page, color=rgb(col))
        mine = {id(i['s']) for i in its}
        diff = visual_diff(src, doc, p, boxes)
        # 未翻译的文字应原样保留
        gone = []
        ntp = page.get_textpage(flags=fitz.TEXT_PRESERVE_WHITESPACE)
        for s in data['segments']:
            if s['page'] == p and id(s) not in mine and s['kind'] != 'symbol' and s['kind'] != 'figure':
                r = fitz.Rect(s['bbox'][0], s['bbox'][1] + .3 * s['size'], s['bbox'][2], s['bbox'][3] - .3 * s['size'])   # 不蹭到相邻行
                if len(page.get_textbox(r, textpage=ntp).split()) < .8 * len(opg.get_textbox(r, textpage=otp).split()):
                    gone.append(s['id'])
        report['pages'][p + 1] = dict(segments=len(its), outside_change=round(diff, 5), damaged_original=gone)
    report['fonts'], report['missing_glyphs'] = F.used, dict(F.missing)
    if len(data['pages']) < len(doc):
        doc.select(data['pages'])
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    doc.save(a.out, garbage=1, deflate=True)
    res = fitz.open(a.out)
    d = f'{a.work}/result'
    os.makedirs(d, exist_ok=True)
    for i, p in enumerate(data['pages']):
        A, B_ = src[p].get_pixmap(dpi=80), res[i].get_pixmap(dpi=80)
        t = fitz.open()
        k = 72 / 80
        pg = t.new_page(width=(A.width + B_.width) * k, height=A.height * k)
        pg.insert_image((0, 0, A.width * k, A.height * k), pixmap=A)
        pg.insert_image((A.width * k, 0, (A.width + B_.width) * k, B_.height * k), pixmap=B_)
        pg.get_pixmap(dpi=80).save(f'{d}/p{p + 1:03d}.png')
    if not a.no_dual:
        dual = fitz.open()
        for i, p in enumerate(data['pages']):
            r = src[p].rect
            pg = dual.new_page(width=2 * r.width, height=r.height)
            pg.show_pdf_page(fitz.Rect(0, 0, r.width, r.height), src, p)
            pg.show_pdf_page(fitz.Rect(r.width, 0, 2 * r.width, r.height), res, i)
        dual.save(os.path.splitext(a.out)[0] + '_对照.pdf', garbage=1, deflate=True)
    json.dump(report, open(f'{a.work}/render_report.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    bad = {k: v for k, v in report['pages'].items() if v['outside_change'] > .003 or v['damaged_original']}
    print(f'完成：{a.out}（{len(res)} 页，回填 {len(items)} 段）')
    print('字体:', report['fonts'])
    print('放不下的段:', report['overflow'] or '无', '| 明显缩小的段:', report['shrunk'] or '无')
    print('缺字:', report['missing_glyphs'] or '无')
    print('译文区以外有改动的页:', bad or '无')


if __name__ == '__main__':
    main()
