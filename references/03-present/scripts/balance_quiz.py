# -*- coding: utf-8 -*-
"""确定性均衡 quiz 正确项位置（只交换选项位置并改 answer，不改写任何文字内容）。

默认 dry-run（只打印计划），加 --apply 才写回 data.js。
目标位置用固定种子打乱 [0,1,2] 序列生成，保证最终各位置数量严格均衡（差不超过 1），且不成 0-1-2 机械循环。
"""
import argparse
import collections
import copy
import json
import os
import random
import sys


def longest_unique_correct(cards):
    n = 0
    for c in cards:
        opts = c['quiz']['options']
        alen = len(opts[c['quiz']['answer']])
        ml = max(len(o) for o in opts)
        if alen == ml and sum(1 for o in opts if len(o) == ml) == 1:
            n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--site', default='')
    ap.add_argument('--root', default='')
    ap.add_argument('--data', default='', help='直接指定 data.js 路径')
    ap.add_argument('--apply', action='store_true', help='实际写回 data.js（默认只 dry-run）')
    ap.add_argument('--seed', type=int, default=20261223)
    args = ap.parse_args()

    data_js = args.data or os.path.join(args.site or (os.path.join(args.root, '05-知识卡片') if args.root else ''), 'data.js')
    if not data_js or not os.path.isfile(data_js):
        print('错误：找不到 data.js，请用 --site / --root / --data 指定'); sys.exit(2)

    raw = open(data_js, encoding='utf-8').read()
    pos_eq = raw.index('window.KNOWLEDGE_CARDS')
    head_raw = raw[:pos_eq]
    cards = json.loads(raw[raw.index('[', pos_eq):raw.rindex(']') + 1])
    orig = copy.deepcopy(cards)
    n = len(cards)
    before = collections.Counter(c['quiz']['answer'] for c in cards)

    # 生成严格均衡的目标位置池并确定性打乱
    pool = [i % 3 for i in range(n)]
    random.Random(args.seed).shuffle(pool)

    changed = 0
    for i, c in enumerate(cards):
        cur = c['quiz']['answer']
        tgt = pool[i]
        if cur != tgt:
            opts = c['quiz']['options']
            opts[cur], opts[tgt] = opts[tgt], opts[cur]
            c['quiz']['answer'] = tgt
            changed += 1

    after = collections.Counter(c['quiz']['answer'] for c in cards)
    # 安全自检：除 quiz.options 顺序与 quiz.answer 外，任何字段不得变化；每张卡选项集合不变
    for b, a in zip(orig, cards):
        if b['quiz']['options'] != a['quiz']['options'] and set(b['quiz']['options']) != set(a['quiz']['options']):
            print(f'选项集合发生变化（不允许）: {b["id"]}'); sys.exit(1)
        b2, a2 = copy.deepcopy(b), copy.deepcopy(a)
        b2['quiz'].pop('options'); b2['quiz'].pop('answer')
        a2['quiz'].pop('options'); a2['quiz'].pop('answer')
        if b2 != a2:
            print(f'非 quiz 字段被意外改动: {b["id"]}'); sys.exit(1)

    print(f'answer 分布 前: {dict(before)} -> 后: {dict(after)}；交换卡片数: {changed}')
    print(f'正确项唯一最长 前: {longest_unique_correct(orig)}/{n} -> 后: {longest_unique_correct(cards)}/{n}（位置轮换不改变哪项更长，此项需后续写作润色，如实披露）')
    if not args.apply:
        print('DRY-RUN 完成，未写文件。确认无误后加 --apply 落盘。')
        return

    # 重写为明确的 SSOT 头注释，不保留“由 build_site.py 生成”的过时描述
    head_lines = ['/* 知行卡片 · 全部卡片的单一数据源（SSOT）。',
                  ' * 修改卡片请直接编辑本文件，然后运行技能包 03-present/scripts/build_site.py 生成详情页。',
                  ' * build_site.py 只读本文件，绝不覆盖本文件。',
                  ' * 总览由本数据自动渲染；每张卡的 id 同时对应 cards/<id>.html 独立详情页。',
                  ' * note / snapshot 路径以详情页所在的 cards/ 目录为起点，可离线回查原记录。',
                  ' */', '']
    out = '\n'.join(head_lines) + 'window.KNOWLEDGE_CARDS = ' + json.dumps(cards, ensure_ascii=False, indent=2) + ';\n'
    tmp = data_js + f'.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(out)
    os.replace(tmp, data_js)
    print(f'已原子写回 {data_js}')


if __name__ == '__main__':
    main()
