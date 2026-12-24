#!/usr/bin/env python3
"""用新论文更新本技能：试排版、补术语、改程序前后对比、清理和打包。

learn.py scan 输出文件夹 论文1.pdf 论文2.pdf …     试排版，列出问题和术语库里没有的词
learn.py add  新增.json --scan 输出文件夹 [--gold 已审校的工作目录] [--source 说明]   校验后并入术语库和黑名单
learn.py backup 备份目录                            改程序前先备份整个技能
learn.py verify 备份目录 输出文件夹 论文1.pdf …     改程序后与备份逐篇对比；变差就自动恢复程序
learn.py clean 翻译文件夹                           技能更新完后，删掉已用完的译文和旧备份
learn.py pack 输出.zip                              重新打包并核对
"""
import argparse, collections, datetime, json, os, random, re, shutil, subprocess, sys, tempfile, zipfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REF = os.path.join(ROOT, 'references')
MAXTERMS, MAXTRAPS = 30, 10                                         # 单次上限：术语会写进每批译文开头，太多反而浪费 token
STOP = set('''the of and in to a with for by from were was is are that as on we at this these which or be an our not using used than between both their
it its have has been also each all into after can may but more other such only no who when per had here where then there they through during while
fig figs figure figures table tables supplementary extended data et al see shown show shows showing based including among within across via under
one two three four five six seven eight nine ten first second new different same respectively however thus further well additional multiple several
https www doi org com github high low higher lower most least many some any related associated compared observed identified performed described following previous previously'''.split())
SAMPLE = '我们发现该细胞群在组织损伤后显著增加并参与纤维化进程同时调控炎症反应与基质重塑，提示其可能成为潜在的治疗靶点。'


def load(f):
    return json.load(open(f, encoding='utf-8'))


def strip(t):
    return re.sub(r'<[^>]+>', '', t).replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')


def run(*a, limit=300):
    try:
        p = subprocess.run([sys.executable, *a], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=limit)
        return p.returncode, p.stdout.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired:
        return 124, f'超过 {limit} 秒'


def dummy(t):
    """占位译文：长度接近真实中文，保留标记、数字和大写词，只用来试排版。同一段文字每次得到同样的结果，便于新旧版本对比。"""
    out, rnd = [], random.Random(t)
    for k in re.split(r'(<[^>]+>|\s+)', t):
        if re.fullmatch('[a-z,.;]{2,}', k or ''):
            i, n = rnd.randrange(len(SAMPLE) - 4), max(1, round(len(k.strip(',.;')) * .31))
            out.append(SAMPLE[i:i + n].strip('，。') + {',': '，', '.': '。'}.get(k[-1], ''))
        else:
            out.append(' ' if k and k.isspace() else k or '')
    return re.sub(r'(?<=[\u4e00-\u9fff，。]) (?=[\u4e00-\u9fff])', '', ''.join(out)) or '甲'


def try_one(pdf, out, here=HERE):
    name = os.path.splitext(os.path.basename(pdf))[0]
    w = os.path.join(out, name)
    r = dict(name=name, pdf=os.path.abspath(pdf), work=w, problems=[])
    code, log = run(os.path.join(here, 'extract.py'), pdf, w)
    if code:
        r['problems'].append('拆段失败：' + log.strip()[-300:])
        return r
    segs = load(f'{w}/segments.json')['segments']
    r['bad_chars'] = re.findall(r"含乱码字符的段: (.*)", log)
    os.makedirs(f'{w}/translations', exist_ok=True)
    with open(f'{w}/translations/dummy.json', 'w', encoding='utf-8') as f:
        json.dump({s['id']: dummy(s['text']) for s in segs if s['translate']}, f, ensure_ascii=False)
    pdfout = f'{w}/试排.pdf'
    code, log = run(os.path.join(here, 'render.py'), w, pdfout, '--lang', 'zh')
    if code:
        r['problems'].append('回填失败：' + log.strip()[-300:])
        return r
    for l in log.splitlines():
        for k in ('放不下的段', '明显缩小的段', '缺字', '译文区以外有改动的页'):
            m = re.search(rf'{k}: ([^|]*)', l)
            if m and m.group(1).strip() != '无':
                r['problems'].append(f'{k}：{m.group(1).strip()}')
    if r['bad_chars']:
        r['problems'].append('含乱码字符的段：' + r['bad_chars'][0])
    return r


def candidates(works):
    """术语库里没有的词：先列论文自己定义过缩写的全称，再列高频词组。"""
    known = {k.lower() for k in load(f'{REF}/terms-zh.json')}
    abbr, grams, papers, ex = {}, collections.Counter(), collections.defaultdict(set), {}
    for n, w in enumerate(works):
        for s in load(f'{w}/segments.json')['segments']:
            if not s['translate'] or s['kind'] in ('table', 'authors'):
                continue
            t = strip(s['text'])
            for m in re.finditer(r'((?:[A-Za-z][\w\-]*[ \-]){1,7})\(([A-Za-z][A-Za-z0-9\-]{1,9})\)', t):
                head, ab = m.group(1).strip(), re.sub(r's$', '', m.group(2))
                tk = list(re.finditer(r'\w+', head))
                ws = [x.group(0) for x in tk]
                k = next((i for i in range(len(ws) - 1, -1, -1) if ws[i][0].lower() == ab[0].lower()
                          and len(ws) - i >= min(2, sum(c.isupper() for c in ab))), None)
                if k is not None and sum(c.isupper() for c in ab) >= 2:
                    full = head[tk[k].start():]
                    if full.lower() not in known:
                        abbr.setdefault(full.lower(), (ab, n, t[max(0, m.start() - 40):m.end() + 40]))
            for sent in re.split(r'[.;:,()\[\]]\s|\s[(\[]', t):
                ws = re.findall(r"[A-Za-z][A-Za-z\-]+|\d+", sent.lower())
                for z in (1, 2, 3):
                    for i in range(len(ws) - z + 1):
                        g = ws[i:i + z]
                        if any(x in STOP or len(x) < 3 or x.isdigit() for x in g) or z == 1 and len(g[0]) < 9:
                            continue
                        k = ' '.join(g)
                        if k in known or k.rstrip('s') in known or any(q in k for q in known if ' ' in q or z == 1):
                            continue
                        grams[k] += 1
                        papers[k].add(n)
                        ex.setdefault(k, sent.strip()[:110])
    top = [k for k, v in grams.most_common() if v >= 3 and ' ' in k][:120] + [k for k, v in grams.most_common() if v >= 4 and ' ' not in k][:80]
    return abbr, [(k, grams[k], len(papers[k]), ex[k]) for k in top]


def scan(a):
    os.makedirs(a.out, exist_ok=True)
    with ThreadPoolExecutor(max(1, min(3, (os.cpu_count() or 2) // 2))) as ex:
        res = list(ex.map(lambda p: try_one(p, a.out), a.pdf))
    ok = [r['work'] for r in res if os.path.exists(f'{r["work"]}/segments.json')]
    abbr, top = candidates(ok)
    with open(f'{a.out}/scan.json', 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    L = ['# 试跑报告', '', '## 排版', '']
    for r in res:
        L.append(f'- {r["name"]}：{"；".join(r["problems"]) or "没有发现问题"}（对照图 {r["work"]}/result/）')
    L += ['', '## 论文自己定义的缩写（全称不在术语库）', ''] + [f'- {k}（{v[0]}）｜{v[2]}' for k, v in abbr.items()]
    L += ['', '## 高频词（次数/论文数）', ''] + [f'- {k} {n}/{p}｜{e}' for k, n, p, e in top]
    with open(f'{a.out}/报告.md', 'w', encoding='utf-8') as f:
        f.write('\n'.join(L) + '\n')
    print('\n'.join(L[:5 + len(res)]))
    print(f'候选词：缩写 {len(abbr)}，高频 {len(top)}。详见 {a.out}/报告.md')


def gold_errors(gold):
    """在已审校的译文上跑一遍检查，返回错误和术语提示。新规则让好译文报错，就说明规则有误伤。"""
    d = tempfile.mkdtemp()
    try:
        w = f'{d}/w'
        shutil.copytree(gold, w, ignore=shutil.ignore_patterns('result', 'preview', 'batches', 'glossary.json'))
        shutil.copy(f'{REF}/terms-zh.json', f'{w}/glossary.json')
        code, log = run(os.path.join(HERE, 'check.py'), w, '--lang', 'zh')
        if '应译' not in log:
            sys.exit('在已审校译文上检查失败：' + log[-300:])
        return {l for l in log.splitlines() if l.startswith('错误:') or '术语 ' in l}
    finally:
        shutil.rmtree(d)


def add(a):
    new = load(a.file)
    ft, fr = f'{REF}/terms-zh.json', f'{REF}/traps-zh.json'
    old_t, old_r = open(ft, encoding='utf-8').read(), open(fr, encoding='utf-8').read()
    T, R = json.loads(old_t), json.loads(old_r)
    low, skip, addt, addr = {k.lower() for k in T}, [], {}, []
    text = ''
    for r in load(f'{a.scan}/scan.json'):
        f = f'{r["work"]}/segments.json'
        if os.path.exists(f):
            text += ' '.join(strip(s['text']) for s in load(f)['segments'] if s['translate']).lower() + ' '
    for k, v in (new.get('terms') or {}).items():
        k, v = k.strip(), '|'.join(x.strip() for x in str(v).split('|') if x.strip())
        why = ('已收录' if k.lower() in low else '太短' if len(k) < 4 and not k.isupper() else '译法里没有中文' if not re.search(r'[\u4e00-\u9fff]', v)
               else '这批论文里没有出现' if k.lower() not in text else '超过单次上限' if len(addt) >= MAXTERMS else '')
        if why:
            skip.append(f'术语 {k}：{why}')
        else:
            addt[k] = v
            low.add(k.lower())
    goods = [x for v in list(T.values()) + list(addt.values()) for x in v.split('|')]
    for x in new.get('traps') or []:
        try:
            b = re.compile(x[0])
            re.compile(x[1], re.I)
            [re.compile(y) for y in x[3:4]]
            why = ('已收录' if any(x[0] == y[0] for y in R) else '会误伤术语库里的译法 ' + next(g for g in goods if b.search(g)) if any(b.search(g) for g in goods)
                   else '超过单次上限' if len(addr) >= MAXTRAPS else '')
        except (re.error, IndexError, TypeError) as e:
            why = f'格式不对（{e}）'
        if why:
            skip.append(f'黑名单 {x}：{why}')
        else:
            addr.append(x)
    base = gold_errors(a.gold) if a.gold else set()

    def save(t, r):
        for f, s in ((ft, json.dumps(t, ensure_ascii=False, indent=1) + '\n'), (fr, '[\n' + ',\n'.join(json.dumps(x, ensure_ascii=False) for x in r) + '\n]\n')):
            with open(f + '.tmp', 'w', encoding='utf-8') as h:
                h.write(s)
            os.replace(f + '.tmp', f)
    save({**T, **addt}, R + addr)
    if a.gold:
        worse = gold_errors(a.gold) - base
        for l in worse:                                            # 好译文因此报错的条目逐个撤回
            for k in [k for k in addt if f'术语 {k} 应译' in l]:
                skip.append(f'术语 {k}：与已审校译文冲突，已撤回（{l[:90]}）')
                addt.pop(k)
            for x in [x for x in addr if l.startswith('错误: 错译') and f'应为“{x[2]}”' in l]:
                skip.append(f'黑名单 {x[0]}：与已审校译文冲突，已撤回（{l[:90]}）')
                addr.remove(x)
        save({**T, **addt}, R + addr)
        left = {l for l in gold_errors(a.gold) - base if l.startswith('错误:')}
        if left:
            for f, s in ((ft, old_t), (fr, old_r)):
                with open(f, 'w', encoding='utf-8') as h:
                    h.write(s)
            sys.exit('更新后已审校译文仍报错，已全部恢复：\n' + '\n'.join(left))
    if True:                                                       # 没有新增也记一笔，表示这批论文已处理
        f = f'{REF}/更新记录.md'
        head = '' if os.path.exists(f) else '# 更新记录\n'
        with open(f, 'a', encoding='utf-8') as h:
            h.write(f'{head}\n## {datetime.date.today()} {a.source}\n')
            if addt:
                h.write('- 术语：' + '；'.join(f'{k}→{v}' for k, v in addt.items()) + '\n')
            if not addt and not addr:
                h.write('- 没有新增术语或错译\n')
            if addr:
                h.write('- 黑名单：' + '；'.join(f'{x[0]}→{x[2]}' for x in addr) + '\n')
    print(f'新增术语 {len(addt)}（共 {len(T) + len(addt)}），新增黑名单 {len(addr)}（共 {len(R) + len(addr)}）')
    print('\n'.join('未收 ' + s for s in skip))


def backup(a):
    if os.path.exists(a.dir):
        sys.exit('备份目录已存在，换一个名字')
    shutil.copytree(ROOT, a.dir, ignore=shutil.ignore_patterns('__pycache__', '.DS_Store'))
    print('已备份到', a.dir)


def verify(a):
    """同一批论文用新旧程序各排一遍。新程序不能多出失败、放不下、缩小、缺字、误改，也不能丢掉待译文字。"""
    old = os.path.join(a.dir, 'scripts')
    jobs = [(p, os.path.join(a.out, k), h) for p in a.pdf for k, h in (('旧', old), ('新', HERE))]
    with ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) // 2))) as ex:
        res = list(ex.map(lambda j: try_one(*j), jobs))
    worse = []
    for o, n in zip(res[::2], res[1::2]):
        def stat(r):
            f, g = f'{r["work"]}/render_report.json', f'{r["work"]}/segments.json'
            if any('失败' in x for x in r['problems']) or not os.path.exists(f):
                return None
            R, segs = load(f), [s for s in load(g)['segments'] if s['translate']]
            return dict(放不下=len(R['overflow']), 明显缩小=len(R['shrunk']), 缺字=len(R['missing_glyphs']),
                        误改页=sum(v['outside_change'] > .003 or bool(v['damaged_original']) for v in R['pages'].values()),
                        待译字符=sum(len(strip(s['text'])) for s in segs)), {(s['page'], s['text']) for s in segs}
        A, Z = stat(o), stat(n)
        if Z is None:
            print(f'{n["name"]}：新程序运行失败 {n["problems"]}')
            if A is not None:
                worse.append(n['name'])
            continue
        if A is None:
            print(f'{n["name"]}：旧程序失败，新程序可以运行')
            continue
        (a1, ta), (z1, tz) = A, Z
        bad = [k for k in ('放不下', '明显缩小', '缺字', '误改页') if z1[k] > a1[k]] + (['待译字符'] if a1['待译字符'] - z1['待译字符'] > max(500, .01 * a1['待译字符']) else [])
        print(f'{n["name"]}：' + '，'.join(f'{k} {a1[k]}→{z1[k]}' for k in a1) + f'；文字有变的段：少 {len(ta - tz)} 多 {len(tz - ta)}' + (f'  变差：{bad}' if bad else ''))
        for s, x in (('-', ta - tz), ('+', tz - ta)):
            for p, t in sorted(x)[:4]:
                print(f'   {s} 第{p + 1}页 {t[:80]}')
        if bad:
            worse.append(n['name'])
    if worse:
        for f in os.listdir(old):
            if f.endswith('.py'):
                shutil.copy(os.path.join(old, f), os.path.join(HERE, f))
        sys.exit(f'有论文变差：{worse}。程序已恢复到备份版本。')
    print('没有变差。请再核对上面“文字有变的段”是否都在预期内，并打开对照图看一眼。')


def clean(a):
    """译文只用来改进技能。某天的技能更新已记进更新记录，或者是更早日期的，就删掉那天的文件夹；技能备份只留最近一份。"""
    root = os.path.abspath(a.dir)
    if os.path.basename(root) != '翻译' or not os.path.isdir(root):
        sys.exit('只能清理名为“翻译”的文件夹')
    f, today = f'{REF}/更新记录.md', str(datetime.date.today())
    log = open(f, encoding='utf-8').read() if os.path.exists(f) else ''
    gone, bak = [], os.path.join(root, '技能备份')
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if re.fullmatch(r'\d{4}-\d\d-\d\d', d) and os.path.isdir(p) and not os.path.islink(p):
            if d < today or f'## {d}' in log:
                gone.append(p)
            else:
                print(f'{d} 的技能更新还没完成，保留')
    if os.path.isdir(bak):
        bs = sorted((os.path.join(bak, d) for d in os.listdir(bak) if re.match(r'\d{4}-\d\d-\d\d', d)), key=os.path.getmtime)
        gone += bs[:-1]
    size = 0
    for p in gone:
        size += sum(os.path.getsize(os.path.join(x, y)) for x, _, ys in os.walk(p) for y in ys)
        shutil.rmtree(p)
        print('已删', os.path.relpath(p, root))
    print(f'共删 {len(gone)} 个文件夹，腾出 {size / 1e6:.0f} MB')


def pack(a):
    tmp = a.zip + '.tmp'
    n = 0
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
        for d, ds, fs in os.walk(ROOT):
            ds[:] = sorted(x for x in ds if x != '__pycache__')
            for f in sorted(fs):
                if f != '.DS_Store' and not f.endswith('.tmp'):
                    p = os.path.join(d, f)
                    z.write(p, os.path.join(os.path.basename(ROOT), os.path.relpath(p, ROOT)))
                    n += 1
    with zipfile.ZipFile(tmp) as z:
        if z.testzip():
            sys.exit('压缩包损坏，未替换旧包')
    os.replace(tmp, a.zip)
    print(f'已打包 {n} 个文件：{a.zip}')


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('scan')
    p.add_argument('out')
    p.add_argument('pdf', nargs='+')
    p = sub.add_parser('add')
    p.add_argument('file')
    p.add_argument('--scan', required=True)
    p.add_argument('--gold')
    p.add_argument('--source', default='')
    p = sub.add_parser('backup')
    p.add_argument('dir')
    p = sub.add_parser('verify')
    p.add_argument('dir')
    p.add_argument('out')
    p.add_argument('pdf', nargs='+')
    p = sub.add_parser('clean')
    p.add_argument('dir')
    p = sub.add_parser('pack')
    p.add_argument('zip')
    a = ap.parse_args()
    dict(scan=scan, add=add, backup=backup, verify=verify, clean=clean, pack=pack)[a.cmd](a)


if __name__ == '__main__':
    main()
