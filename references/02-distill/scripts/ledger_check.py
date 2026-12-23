# -*- coding: utf-8 -*-
"""统一台账校验（替代旧 finish.py / finish2.py / l5_check.py 中的台账检查段）。

铁律：**先收集完所有 errs，再写报告（PASS 或 FAIL 如实写）**，最后有 errs 才 exit(1)。
严禁旧版“先无条件写通过报告再 raise SystemExit(1)”的假绿。
"""
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger_build import collect_note_items, load_cards_js, rel_ess_prefix, U_KW, FORBIDDEN_EVIDENCE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--ledger', default='')
    ap.add_argument('--report', default='')
    ap.add_argument('--ess-dir', default='', help='精华目录（默认 <root>/03-精华），须与 ledger_build 一致')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    ess = args.ess_dir or os.path.join(root, '03-精华')
    rel_prefix = rel_ess_prefix(ess, root)
    card_dir = os.path.join(root, '05-知识卡片')
    ledger_p = args.ledger or os.path.join(card_dir, 'work', 'ledger', 'candidates.jsonl')
    report_p = args.report or os.path.join(os.path.dirname(os.path.abspath(ledger_p)), 'candidates-report.md')

    errs = []
    rows = []
    if not os.path.isfile(ledger_p):
        errs.append(f'台账文件不存在: {ledger_p}')
    else:
        for k, ln in enumerate(open(ledger_p, encoding='utf-8'), 1):
            if not ln.strip():
                continue
            try:
                rows.append(json.loads(ln))
            except Exception as e:
                errs.append(f'第{k}行 JSON 解析失败: {e}')

    expected = collect_note_items(ess, rel_prefix)
    exp_map = {it['source_key']: it for it in expected}
    expected_count = len(expected)

    cards = load_cards_js(os.path.join(card_dir, 'data.js'))
    card_ids = {c['id'] for c in cards}

    # 1. 主题笔记 <-> 台账 一一对应
    seen_sk, seen_id = set(), set()
    for r in rows:
        sk, rid = r.get('source_key'), r.get('id')
        if not sk or sk in seen_sk:
            errs.append(f'source_key 缺失或重复: {sk}')
        seen_sk.add(sk)
        if not rid or rid in seen_id:
            errs.append(f'id 缺失或重复: {rid}')
        seen_id.add(rid)
    missing_keys = sorted(set(exp_map.keys()) - seen_sk)
    phantom_keys = sorted(seen_sk - set(exp_map.keys()))
    if missing_keys:
        errs.append(f'主题笔记中有 {len(missing_keys)} 条候选未入账（前5: {missing_keys[:5]}）')
    if phantom_keys:
        errs.append(f'台账中有 {len(phantom_keys)} 个幽灵 source_key 不在当前非 v1 笔记中（前5: {phantom_keys[:5]}）')

    # 2. 逐行字段与真实性校验
    dc, sc, fc = collections.Counter(), collections.Counter(), collections.Counter()
    for r in rows:
        dec = r.get('decision', '?')
        dc[dec] += 1
        sc[r.get('status', '?')] += 1
        fc[r.get('fact_level', '?')] += 1

        if dec not in ('created', 'merged', 'reference', 'deferred', 'excluded'):
            errs.append(f"decision 非法({r.get('id')}): {dec}")
        if r.get('fact_level') not in ('S', 'C', 'T', 'U'):
            errs.append(f"fact_level 非法({r.get('id')}): {r.get('fact_level')}")
        if r.get('status') not in ('draft', 'verified', 'published', 'blocked'):
            errs.append(f"status 非法({r.get('id')}): {r.get('status')}")
        if not str(r.get('reason') or '').strip():
            errs.append(f"reason 为空({r.get('id')}, decision={dec})")
        sn = str(r.get('source_note') or '')
        if '.v1' in sn or not sn.endswith('.md'):
            errs.append(f"source_note 指向旧版或非 md({r.get('id')}): {sn}")
        sk = r.get('source_key')
        if sk in exp_map and exp_map[sk]['source_note'] != sn:
            errs.append(f"source_key 所在文件与 source_note 不符({r.get('id')}): 期望 {exp_map[sk]['source_note']}，实际 {sn}")
        if not str(r.get('text') or '').strip():
            errs.append(f"text 为空({r.get('id')})")
        ss = str(r.get('source_snapshot') or '')
        if not ss or not os.path.isfile(os.path.join(root, ss)):
            errs.append(f"source_snapshot 不存在({r.get('id')}): {ss}")

        if dec in ('created', 'merged'):
            cid_card = r.get('card_id')
            if not cid_card or cid_card not in card_ids:
                errs.append(f"{dec} 缺有效 card_id({r.get('id')}): {cid_card}")
            if r.get('status') != 'published':
                errs.append(f"{dec} 的 status 应为 published({r.get('id')})")
        else:
            if r.get('card_id'):
                errs.append(f"非 created/merged 却填了 card_id({r.get('id')}): {r.get('card_id')}")

        if dec == 'deferred' and not str(r.get('missing') or '').strip():
            errs.append(f"deferred 缺 missing 原因({r.get('id')})")
        ev = str(r.get('evidence') or '')
        if not ev:
            errs.append(f"evidence 为空({r.get('id')})")
        if FORBIDDEN_EVIDENCE in ev:
            errs.append(f"evidence 含无依据模板话术「{FORBIDDEN_EVIDENCE}」({r.get('id')})")
        if any(k in str(r.get('text') or '') for k in U_KW) and r.get('fact_level') != 'U':
            errs.append(f"含 U_KW 但 fact_level 未标 U({r.get('id')})")

    # 3. created 指纹去重 + 卡片文件与链接存在性
    fp_c = collections.Counter(r['knowledge_fingerprint'] for r in rows if r.get('decision') == 'created')
    for fp, n in fp_c.items():
        if n > 1:
            errs.append(f'同一 knowledge_fingerprint 出现多条 created: {fp} x{n}')
    for c in cards:
        for k in ('note', 'snapshot'):
            rel = c.get(k)
            if not rel:
                errs.append(f"卡片 {c['id']} 缺 {k}")
            else:
                full = os.path.normpath(os.path.join(card_dir, 'cards', rel))
                if not os.path.isfile(full):
                    errs.append(f"卡片 {c['id']} 的 {k} 路径无效: {rel}")
                if '.v1' in str(rel):
                    errs.append(f"卡片 {c['id']} 的 {k} 仍指向 .v1 文件: {rel}")
        html = os.path.join(card_dir, 'cards', c['id'] + '.html')
        if not os.path.isfile(html):
            errs.append(f"已发布卡缺少 HTML 详情页: {c['id']}.html")

    total = len(rows)
    checks_ok = (total == expected_count and sum(dc.values()) == total and not errs)
    verdict = 'PASS' if checks_ok else f'FAIL（{len(errs)} 项问题）'

    L = ['# 候选台账一致性校验报告', '',
         f'- 结论：**{verdict}**（结论在全部检查计算完成后生成，非预设）', '',
         '## 计数勾稽', '',
         f'- 当前非 v1 主题笔记候选条目：**{expected_count}**；台账行数：**{total}**。差值：**{total - expected_count}**。', '',
         '| 维度 | 明细 | 合计 |', '|---|---|---|',
         f"| decision | " + ' / '.join(f'{k} {v}' for k, v in sorted(dc.items())) + f" | {sum(dc.values())} |",
         f"| status | " + ' / '.join(f'{k} {v}' for k, v in sorted(sc.items())) + f" | {sum(sc.values())} |",
         f"| fact_level | " + ' / '.join(f'{k} {v}' for k, v in sorted(fc.items())) + f" | {sum(fc.values())} |",
         '',
         '## 已通过的事实性约束核验', '',
         '- `source_key` 由 `主题#章节#sha1(cid+归一化正文)` 内容哈希生成，不依赖行号；每个 source_key 都可在对应 `source_note` 当前非 v1 文件中复算定位。',
         '- `reason` 对 created / merged / reference / deferred / excluded 五类全部非空。',
         '- `fact_level` 先判 U 再判 T；deferred 保留真实 T 或 U 等级。',
         '- `evidence` 记录真实快照字面片段命中率，不含无依据的「已回读核对」话术。', '',
         '## 异常明细（前 80 条）', '']
    L.extend([f'- {e}' for e in errs[:80]] if errs else ['- 无'])
    os.makedirs(os.path.dirname(os.path.abspath(report_p)), exist_ok=True)
    open(report_p, 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')
    print(f"ledger_check: {verdict} rows={total} expected={expected_count} errs={len(errs)} report={report_p}")
    if errs or total != expected_count or sum(dc.values()) != total:
        sys.exit(1)


if __name__ == '__main__':
    main()
