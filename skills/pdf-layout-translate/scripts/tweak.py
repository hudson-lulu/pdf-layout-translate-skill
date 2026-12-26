#!/usr/bin/env python3
"""修正自动分段。看过 preview 后使用，改完会重写 batches 和对应页的预览图。

tweak.py 工作目录 --skip s0003,s0010 --translate s0020 --merge s0031,s0032 --align s0004=center
"""
import argparse, json, re
from extract import write_batches, preview, union


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('work')
    ap.add_argument('--skip', default='', help='保留原文不翻译')
    ap.add_argument('--translate', default='', help='改为翻译')
    ap.add_argument('--merge', action='append', default=[], help='把同页相邻段合并成第一段，可重复')
    ap.add_argument('--align', action='append', default=[], help='id=left|center|justify，可用逗号写多个')
    a = ap.parse_args()
    f = f'{a.work}/segments.json'
    data = json.load(open(f, encoding='utf-8'))
    by = {s['id']: s for s in data['segments']}
    touched = set()

    def get(i):
        if i not in by:
            raise SystemExit(f'没有这个段号: {i}')
        touched.add(by[i]['page'])
        return by[i]
    for i in filter(None, a.skip.split(',')):
        get(i)['translate'] = False
    for i in filter(None, a.translate.split(',')):
        get(i)['translate'] = True
    for m in a.merge:
        first, *rest = [get(i) for i in m.split(',')]
        for s in rest:
            if s['page'] != first['page']:
                raise SystemExit('只能合并同一页的段')
            first['text'] = re.sub(r'(?<=[A-Za-z])-$', '', first['text'])+ ('' if first['text'].endswith('-') else ' ') + s['text']
            first['bbox'] = union(first['bbox'], s['bbox'])
            first['erase'] += s['erase']
            first['nlines'] += s['nlines']
            first['tab'] = False
            first['joins_next'] = s.get('joins_next')
            data['segments'].remove(s)
            del by[s['id']]
        first['translate'] = True
    for m in a.align:
        for one in filter(None, m.split(',')):
            i, v = one.split('=')
            if v not in ('left', 'center', 'justify'):
                raise SystemExit(f'对齐方式只能是 left、center、justify: {one}')
            get(i).update(align=v, align_set=True)
    for s in data['segments']:
        if s.get('joins_next') and (s['joins_next'] not in by or not by[s['joins_next']]['translate']):
            s['joins_next'] = None
    res = write_batches(a.work, data, data['batch_chars'])
    json.dump(data, open(f, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('批次/待译段/字符:', res)
    preview(data['source'], data['segments'], f'{a.work}/preview', sorted(touched))


if __name__ == '__main__':
    main()
