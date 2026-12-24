#!/usr/bin/env python3
"""检查译文：漏译、段号错误、标记不配对、图表编号错位、数字丢失、术语不一致、疑似未翻译。有错误时退出码为 1。

check.py 工作目录 --lang zh [--ok s0012,s0034] [--pairs]
"""
import argparse, collections, glob, json, os, re, sys

TAG = re.compile(r'</?(b|i|a|sup|sub)>')
CJK = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]')

REF = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'references')
RULES = json.load(open(f'{REF}/rules.json', encoding='utf-8'))
OKMAX = RULES['max_lost_numbers']                                  # 一段里缺的数字超过这个数，多半是漏句，不接受登记

WORDNUM = {w: str(i) for i, w in enumerate('one two three four five six seven eight nine ten eleven twelve'.split(), 1)}
WORDNUM.update({w: str(i) for i, w in enumerate('january february march april may june july august september october november december'.split(), 1)})


LABEL = re.compile(r'^\W*(?:Supplementary |Extended Data |Suppl\. )?(?:Fig(?:ure)?s?|Tables?|Schemes?|Box|Movie|Video)\b\.?\s*(S?\d+)', re.I)


def plain(t):
    return TAG.sub('', t).replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')


def terms(work, todo, tr):
    """按 glossary.json 核对术语。值里用 | 分隔几种都可接受的译法；长词优先，避免 sclerosis 抢了 systemic sclerosis。"""
    f = f'{work}/glossary.json'
    if not os.path.exists(f):
        return [], []
    try:
        g = json.load(open(f, encoding='utf-8-sig'))
        g = {k.strip(): [x.strip() for x in str(v).split('|') if x.strip()] for k, v in g.items()}
    except (ValueError, AttributeError) as e:
        return [f'glossary.json 格式不对，应为 {{"英文": "译法"}}：{e}'], []
    miss = collections.defaultdict(list)
    keys = sorted((k for k in g if k and g[k]), key=len, reverse=True)
    pats = {k: re.compile(rf'(?<![A-Za-z]){re.escape(k)}(?:s|es)?(?![A-Za-z])', 0 if k.isupper() else re.I) for k in keys}
    for s in todo:
        src, t = plain(s['text']), re.sub(r'\s', '', plain(tr.get(s['id']) or '')).lower()
        if not t:
            continue
        for k in keys:
            src, n = pats[k].subn(' ¤ ', src)
            if n and not any(re.sub(r'\s', '', v).lower() in t for v in g[k]):
                miss[k].append(s['id'])
    return [], [f'术语 {k} 应译“{" / ".join(g[k])}”，这些段没用：{" ".join(v[:12])}{" …" if len(v) > 12 else ""}' for k, v in miss.items()]


KEY = re.compile(r'(?:^|[\n{｛,，\[])\s*["“\'「]?([sS]\d{1,6})["”\'」]?\s*[:：]\s*(?=["“\'「])')
ALIAS = {'em': 'i', 'italic': 'i', 'strong': 'b', 'bold': 'b', 'link': 'a', 'superscript': 'sup', 'subscript': 'sub'}
TAGLIKE = re.compile(r'(?:<|&lt;|＜)\s*(/?)\s*(b|i|a|sup|sub|em|italic|strong|bold|link|superscript|subscript)(?:\s+[^<>]*=[^<>]*?)?\s*(?:>|&gt;|＞)', re.I)
NOTES = []                                                         # 自动修好的格式问题，只提示，不算错误


def salvage(raw):
    """文件不是合法 JSON 时逐条取回译文：引号或反斜杠没转义、漏逗号、多逗号、中文标点、前后夹带说明都能读。
    返回 (译文, 不完整的段号)。没有收尾引号的段多半是输出被截断，不采用。"""
    ks, out, cut = list(KEY.finditer(raw)), {}, []
    for n, m in enumerate(ks):
        v = raw[m.end():ks[n + 1].start() if n + 1 < len(ks) else len(raw)]
        e = re.search(r'["”\'」]\s*[,，;]?\s*[}｝\]]*\s*[,，]?\s*$', v)
        if n + 1 == len(ks):                                       # 最后一段后面可能还有 } ``` 和说明文字
            e = (list(re.finditer(r'["”\'」]\s*[,，]?\s*[}｝\]]', v)) or [e])[-1]
        if not e or e.start() == 0:
            cut.append(m.group(1))
            continue
        v = re.sub(r'\\(u[0-9a-fA-F]{4}|["\\/bfnrt])|\\|"', lambda x: x.group(0) if x.group(1) else '\\' + x.group(0), v[1:e.start()])
        out[m.group(1)] = json.loads(f'"{v}"', strict=False)
    return out, cut


def flatten(d):
    """统一成 {段号: 译文}：接受列表、外面多包一层、值写成对象等写法。"""
    if isinstance(d, list):
        out = {}
        for e in d:
            if isinstance(e, dict):
                out.update({e['id']: next((e[k] for k in ('translation', 'translated', 'target', 'zh', '译文', 'text') if e.get(k)), '')} if 'id' in e else flatten({k: v for k, v in e.items() if k != 'terms'}))
        return out
    out = {}
    for k, v in d.items() if isinstance(d, dict) else ():
        if isinstance(v, (dict, list)) and not re.fullmatch(r'[sS]\d+', k):
            out.update(flatten(v))
        elif isinstance(v, dict):
            out[k] = next((v[x] for x in ('translation', 'translated', 'target', 'zh', '译文', 'text') if v.get(x)), '')
        elif k != 'terms':
            out[k] = v
    return out


def tidy(t):
    """统一标记写法：<em> <strong> 大写、带属性、全角尖括号、被转义的标记都还原；译文内的换行改成空格。"""
    t = TAGLIKE.sub(lambda m: f'<{m.group(1)}{ALIAS.get(m.group(2).lower(), m.group(2).lower())}>', t)
    t = re.sub(r'<br\s*/?>', ' ', t, flags=re.I)
    return re.sub(r'\s*[\r\n]+\s*', ' ', t).strip()


def decode(b):
    for e in ('utf-8-sig', 'utf-16') if b[:2] in (b'\xff\xfe', b'\xfe\xff') else ('utf-8-sig', 'gb18030'):
        try:
            return b.decode(e)
        except UnicodeDecodeError:
            pass
    return b.decode('utf-8', 'replace')


def load_translations(work):
    """读入 translations 里的全部译文，能自动修的格式问题就地修好（不改动文件）。"""
    tr, errs, src = {}, [], {}
    NOTES.clear()
    for f in sorted(x for e in ('json', 'jsonl', 'txt', 'md') for x in glob.glob(f'{work}/translations/*.{e}')):
        name = os.path.basename(f)
        raw = decode(open(f, 'rb').read()).strip()
        raw = re.sub(r'^```\w*\s*|\s*```$', '', raw)
        try:
            d = json.loads(raw, strict=False, object_pairs_hook=lambda p: _pairs(p, name, errs))
        except ValueError as e:
            d, cut = salvage(raw)
            if cut:
                errs.append(f'{name} 里这些段不完整，多半是输出被截断：{" ".join(cut)}。只补这几段，不要整批重写')
            if not d:
                errs.append(f'{name} 读不出译文：{e}。按 {{"s0001": "译文"}} 的格式改正')
                continue
            NOTES.append(f'{name} 格式有误，已自动读出 {len(d)} 段，不必重写')
        for k, v in flatten(d).items():
            m = re.fullmatch(r'[sS](\d+)', str(k).strip())
            k = f's{int(m.group(1)):04d}' if m else k
            v = tidy(v) if isinstance(v, str) else ''
            if k in tr and tr[k] != v:
                errs.append(f'{k} 在 {src[k]} 和 {name} 里译文不同，删掉多余的一条')
            tr[k], src[k] = v, name
    return tr, errs


def _pairs(p, name, errs):
    d = {}
    for k, v in p:
        if k in d and d[k] != v and re.fullmatch(r'[sS]\d+', k):
            errs.append(f'{name} 里 {k} 写了两次且不同，删掉多余的一条')
        d[k] = v
    return d


def nums(t):
    t = TAG.sub(' ', t)
    t = t.replace('二维', '2D').replace('三维', '3D')
    t = re.sub(r'(\d\d)\s*世纪\s*(\d0)\s*年代', lambda m: f'{int(m.group(1)) - 1}{m.group(2)}', t)
    t = re.sub(r'(?<=\d)[,\u2009](?=\d{3}(?!\d))', '', t)
    return collections.Counter(re.findall(r'\d+(?:\.\d+)?', t))


def traps(todo, tr, lang, okd):
    """常见错译黑名单 references/traps-语言.json：译文出现错译、原文又确有对应英文时报错。"""
    f = f'{REF}/traps-{lang}.json'
    if not os.path.exists(f):
        return []
    hit = collections.defaultdict(list)
    for bad, src, good, *no in json.load(open(f, encoding='utf-8')):
        b, s_, n = re.compile(bad), re.compile(src, re.I), re.compile(no[0], re.I) if no else None
        for s in todo:
            t = tr.get(s['id'])
            if not t or okd.get(s['id']) == t:
                continue
            m = b.search(re.sub(r'\s', '', plain(t)))
            if m and s_.search(plain(s['text'])) and not (n and n.search(plain(s['text']))):
                hit[m.group(0), good].append(s['id'])
    return [f'错译“{a}”，应为“{b}”：{" ".join(v[:30])}' for (a, b), v in hit.items()]


def shortened(todo, tr, lang):
    """找出被缩写的段：译文与原文的长度比过低。返回 {段号: 比值}，这类段不能用 --ok 放行。"""
    r = {}
    for s in todo:
        n = len(plain(s['text']))
        if n >= RULES['short_min_chars'] and tr.get(s['id']):
            r[s['id']] = len(plain(tr[s['id']])) / n
    if not r:
        return {}
    mid = sorted(r.values())[len(r) // 2]
    # 英译中的正常段落实测不低于 0.23，被缩写的长段都在 0.19 以下；其他语言没有实测值，用全文中位数推算
    low = RULES['short_ratio'].get(lang[:2]) or max(RULES['short_ratio_other'], .6 * mid if len(r) >= 8 else 0)
    return {k: v for k, v in r.items() if v < low}


def balanced(t):
    st = []
    for m in TAG.finditer(t):
        if m.group(0)[1] != '/':
            st.append(m.group(1))
        elif not st or st.pop() != m.group(1):
            return False
    return not st


def check(work, lang):
    data = json.load(open(f'{work}/segments.json', encoding='utf-8'))
    tr, errs = load_translations(work)
    warns = []
    by = {s['id']: s for s in data['segments']}
    todo = [s for s in data['segments'] if s['translate']]
    for s in todo:                                                 # 与前文完全相同的段自动套用译文
        if s.get('same_as') and not (tr.get(s['id']) or '').strip() and tr.get(s['same_as']):
            tr[s['id']] = tr[s['same_as']]
    f = f'{work}/checked.json'
    okd = json.load(open(f, encoding='utf-8')) if os.path.exists(f) else {}
    miss = [s['id'] for s in todo if not (tr.get(s['id']) or '').strip()]
    if miss:
        errs.append(f'缺译文 {len(miss)} 段：{" ".join(miss[:40])}')
    unk = [k for k in tr if k not in by]
    if unk:
        errs.append(f'段号不存在：{" ".join(unk[:20])}')
    # 数字按“相连段落”合并比对：跨栏断开的句子译后数字可能落到另一半
    group = {}
    for s in todo:
        g = group.setdefault(s['id'], [s['id']])
        if s.get('joins_next') in by:
            group[s['joins_next']] = g
            g.append(s['joins_next'])
    short = shortened(todo, tr, lang)
    for k, v in short.items():
        errs.append(f'{k} 译文被缩写：原文 {len(plain(by[k]["text"]))} 字符，译文只有 {len(plain(tr[k]))} 字。对照原文逐句补全，不能登记放行')
    for s in todo:
        t = plain(tr.get(s['id']) or '')
        w = next((x for x in RULES['omission'] if x in t and x not in plain(s['text'])), None)
        if w and (w != '同上' or len(t) < 6):
            errs.append(f'{s["id"]} 译文里有“{w}”，要写出完整译文')
        elif len(t) > 20 and re.search(r'(…+|\.{3,})\W*$', t) and not re.search(r'(…|\.\.)\W*$', plain(s['text'])):
            errs.append(f'{s["id"]} 译文以省略号结尾而原文没有，补全后文')
    errs += traps(todo, tr, lang, okd)
    done = set()
    for s in todo:
        t = tr.get(s['id'])
        if not t:
            continue
        if not balanced(t):
            errs.append(f'{s["id"]} 标记不配对：{t[:60]}')
        m = LABEL.match(plain(s['text']))
        if m and m.group(1).upper() not in re.findall(r'S?\d+', plain(t)[:30].upper())[:1]:
            errs.append(f'{s["id"]} 图表编号不符：原文“{plain(s["text"])[:24]}”，译文“{plain(t)[:16]}”')
        a, b = len([x for x in re.findall(r'<i>(.*?)</i>', s['text']) if re.search(r'\b[A-Z][A-Za-z]*[A-Z0-9]', TAG.sub('', x))]), t.count('<i>')   # 只管基因名，in vivo 译后本就不用斜体
        if a and not b:
            warns.append(f'{s["id"]} 斜体标记全部丢失（原文 {a} 处）')
        words = re.findall(r'[A-Za-z]{4,}', TAG.sub('', s['text']))
        if lang[:2] in ('zh', 'ja', 'ko') and len(words) > 7 and not CJK.search(t):
            (errs if len(words) > 25 and okd.get(s['id']) != t else warns).append(f'{s["id"]} 疑似未翻译：{t[:50]}')
        a, b = s['text'].count('<sup>'), t.count('<sup>')
        if a != b:
            warns.append(f'{s["id"]} 上标数量 原文{a} 译文{b}')
        g = group[s['id']]
        if id(g) in done or any(not tr.get(i) for i in g):
            continue
        done.add(id(g))
        x, y = nums(' '.join(by[i]['text'] for i in g)), nums(' '.join(tr[i] for i in g))
        lost = list((x - y).elements())
        if lost and (len(lost) > OKMAX or any(okd.get(i) != tr[i] for i in g)):   # 登记只对少量数字有效，译文一改即失效
            errs.append(f'{"+".join(g)} 译文缺少数字：{" ".join(lost[:12])}' + ('，多半漏译了句子，对照原文补全' if len(lost) > OKMAX else '，对照原文改正'))
        src = ' '.join(by[i]['text'] for i in g).lower()
        extra = y - x
        for w, v in WORDNUM.items():                               # 英文写成单词的数字、月份译成阿拉伯数字属正常
            if re.search(rf'\b{w}\b', src):
                extra.pop(v, None)
        if extra:
            warns.append(f'{"+".join(g)} 译文多出数字：{" ".join(list(extra.elements())[:12])}')
    e, w = terms(work, todo, tr)
    return data, tr, errs + e, warns + w


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('work')
    ap.add_argument('--lang', default='zh')
    ap.add_argument('--ok', default='', help='逐条对照原文后确认数字无误的段号')
    ap.add_argument('--pairs', action='store_true', help='导出 WORK/pairs.md 双语对照稿，供审校')
    a = ap.parse_args()
    if a.ok:
        tr, _ = load_translations(a.work)
        if len(re.split(r'[,+\s]+', a.ok.strip(', '))) > RULES['max_ok']:
            sys.exit(f'--ok 一次最多登记 {RULES["max_ok"]} 段。它只用于原文笔误这类个别情况，请逐段对照原文，漏译的补全')
        f = f'{a.work}/checked.json'
        okd = json.load(open(f, encoding='utf-8')) if os.path.exists(f) else {}
        okd.update({i: tr[i] for i in re.split(r'[,+\s]+', a.ok) if i in tr})
        json.dump(okd, open(f, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    data, tr, errs, warns = check(a.work, a.lang)
    if a.pairs:
        with open(f'{a.work}/pairs.md', 'w', encoding='utf-8') as f:
            for s in data['segments']:
                if s['translate'] and not s.get('same_as'):
                    f.write(f'[{s["id"]}] {s["text"]}\n→ {tr.get(s["id"], "（缺）")}\n\n')
        print(f'双语对照稿：{a.work}/pairs.md')
    n = sum(s['translate'] for s in data['segments'])
    print(f'应译 {n} 段，已有译文 {len(tr)} 段；错误 {len(errs)}，待核对 {len(warns)}')
    for e in NOTES:
        print('已修复:', e)
    for e in errs:
        print('错误:', e)
    for w in warns:
        print('核对:', w)
    sys.exit(1 if errs else 0)


if __name__ == '__main__':
    main()
