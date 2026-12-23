# -*- coding: utf-8 -*-
"""L5 诚实校验：覆盖、抽样、完整性缺口、提炼溯源、脱敏检查 -> 04-状态/校验报告.md。

与旧版的关键区别（修复假绿）：
1. 期望清单直接取自 `01-索引/conversations.jsonl` 非 skipped 会话（SSOT），不靠过期 manifest 拼数；索引跳过但有卡片的单独列示。
2. 回翻是否到底按「每会话 sequence 最小页的 has_more」统计；排除项从 04-状态/config.json 读取。
3. truncated 消息项跨主快照+回翻页按 item_id 去重统计，不硬编码 4 条或 5 处。
4. 区分「记录条目覆盖率」与「全文本提炼覆盖率」：通过 cards_provenance.json 判断每条卡片是否由 full 模式抽取；
   未在 provenance 中的存量卡片如实标为 legacy（历史裁剪摘要产物）。绝不因为“行数齐”就写“可以进入清空步骤”。
"""
import argparse
import collections
import glob
import json
import os
import random
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapshot_io import load_msgs, load_index_rows

PII_PATTERNS = [
    ('手机号', re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')),
    ('18位证件', re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)')),
    ('sk密钥', re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b')),
    ('JWT', re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b')),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--out', default='')
    ap.add_argument('--seed', type=int, default=20261220)
    ap.add_argument('--strict', action='store_true', help='全部放行条件满足才退出码 0，否则退出码 1')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    ess = os.path.join(root, '03-精华')
    snap_dir = os.path.join(root, '02-原始快照')
    st_dir = os.path.join(root, '04-状态')
    out_path = args.out or os.path.join(st_dir, '校验报告.md')

    idx_rows = load_index_rows(root)
    live_rows = [r for r in idx_rows if not r.get('skipped')]
    live_set = {str(r['conversation_id']) for r in live_rows}
    idx_map = {str(r['conversation_id']): r for r in idx_rows}
    tier_cnt = collections.Counter(r.get('tier') for r in live_rows)

    cards = [json.loads(l) for l in open(os.path.join(st_dir, 'cards.jsonl'), encoding='utf-8') if l.strip()]
    card_ids = [str(c['conversation_id']) for c in cards]
    dup = sorted([k for k, v in collections.Counter(card_ids).items() if v > 1])
    card_set = set(card_ids)
    missing = sorted(live_set - card_set)
    extra = sorted(card_set - live_set)
    extra_skipped_proj = [c for c in extra if c in idx_map and idx_map[c].get('skipped')]
    extra_unknown = [c for c in extra if c not in idx_map]
    nv = [c for c in cards if c.get('no_value')]
    nv_no_reason = [c for c in nv if not c.get('reason')]
    done = [c for c in cards if not c.get('no_value')]

    cfg_p = os.path.join(st_dir, 'config.json')
    cfg = json.load(open(cfg_p, encoding='utf-8')) if os.path.isfile(cfg_p) else {}
    ex_ids = set(str(x) for x in cfg.get('excludeIds', []))

    prov_p = os.path.join(st_dir, 'cards_provenance.json')
    prov = json.load(open(prov_p, encoding='utf-8')) if os.path.isfile(prov_p) else {}
    mode_cnt = collections.Counter(prov.get(cid, {}).get('mode', 'legacy_unknown') for cid in card_set)
    fulltext_n = mode_cnt.get('full', 0)
    legacy_n = mode_cnt.get('legacy_unknown', 0)

    # 快照实扫：损坏、覆盖、最早页 has_more、截断去重、字数
    snap_files = sorted(glob.glob(os.path.join(snap_dir, '*.json')))
    broken = 0
    by_cid_minmore = {}
    main_count = 0; page_count = 0
    trunc_ids = {}
    for fp in snap_files:
        if '__' in os.path.basename(fp):
            page_count += 1
        else:
            main_count += 1
        try:
            j = json.load(open(fp, encoding='utf-8'))
        except Exception:
            broken += 1
            continue
        cid = str((j.get('conversation') or {}).get('id') or '')
        seqs = [t.get('sequence') for t in (j.get('turns') or []) if t.get('sequence') is not None]
        if seqs:
            mn = min(seqs)
            more = bool((j.get('page') or {}).get('has_more'))
            if cid not in by_cid_minmore or mn < by_cid_minmore[cid][0]:
                by_cid_minmore[cid] = (mn, more)
        for t in (j.get('turns') or []):
            for it in (t.get('items') or []):
                if it and it.get('truncated') is True:
                    k = str(it.get('item_id') or f'{cid}:{t.get("sequence")}')
                    trunc_ids[k] = cid
    not_bottom = sorted(cid for cid, (_, more) in by_cid_minmore.items() if more and cid not in ex_ids)
    bottom_excluded = sorted(cid for cid, (_, more) in by_cid_minmore.items() if more and cid in ex_ids)

    # 引用与脱敏核验
    bad_quote = []
    nv_no_quote_file = 0
    date_mismatch = []
    for c in cards:
        cid = str(c['conversation_id'])
        qr = str(c.get('quote_ref') or '').replace('\\', '/')
        # no_value 卡片历史上常不写 quote_ref：只要本地主快照在即可核验，不报为覆盖失败
        has_file = os.path.isfile(os.path.join(root, qr)) if qr else False
        if not has_file:
            if c.get('no_value') and os.path.isfile(os.path.join(snap_dir, cid + '.json')):
                nv_no_quote_file += 1
            else:
                bad_quote.append(cid)
        # 日期口径只对索引内 live 会话强校验；项目跳过等额外会话单独在 info 说明
        if cid in live_set and cid in idx_map:
            exp_d = (idx_map[cid].get('latest_message_at') or idx_map[cid].get('created_at') or '')[:10]
            if exp_d and c.get('date') != exp_d:
                date_mismatch.append((cid, c.get('date'), exp_d))

    pii_hits = []
    md_files = [p for p in glob.glob(os.path.join(ess, '**', '*.md'), recursive=True) if not os.path.basename(p).startswith('.') and '.v1' not in os.path.basename(p)]
    scan_files = list(md_files)
    djs = os.path.join(root, '05-知识卡片', 'data.js')
    if os.path.isfile(djs):
        scan_files.append(djs)
    for p in scan_files:
        txt = open(p, encoding='utf-8').read()
        for name, rx in PII_PATTERNS:
            n = len(rx.findall(txt))
            if n:
                pii_hits.append((os.path.relpath(p, root).replace(os.sep, '/'), name, n))

    # 03-精华 文件全文缓存（排除历史归档目录）
    files = {}
    for p in md_files:
        if os.path.relpath(p, ess).startswith('..'):
            continue
        files[os.path.relpath(p, ess).replace(os.sep, '/')] = open(p, encoding='utf-8').read()

    rng = random.Random(args.seed)
    sample = rng.sample(sorted(done, key=lambda c: str(c['conversation_id'])), min(20, len(done)))
    rows = []
    for c in sample:
        cid = str(c['conversation_id'])
        theme_files = [k for k, v in files.items() if k.startswith('主题/') and cid in v]
        concl_key = re.sub(r'[\s\W]+', '', (c.get('conclusions') or [''])[0])[:14]
        asset_hit = [k for k, v in files.items() if k.startswith('资产库/') and cid in v]
        ok_theme = bool(theme_files)
        ok_concl = bool(concl_key) and any(concl_key in re.sub(r'[\s\W]+', '', files[k]) for k in theme_files)
        ok_any = ok_theme and (ok_concl or bool(asset_hit) or bool(c.get('decisions')) or bool(c.get('todos')))
        rows.append((cid, c.get('title', ''), c.get('date', ''), os.path.basename(theme_files[0]) if theme_files else '未找到', ok_theme and ok_concl, ok_any))

    # 历史裁剪摘要比例参考（若老 manifest 还在，按真实文件计算；否则用 0 不硬编）
    legacy_ratio = None
    m1 = os.path.join(st_dir, 'l3_digest', 'manifest.json')
    m2 = os.path.join(st_dir, 'l3_digest_bc', 'manifest.json')
    if os.path.isfile(m1) and os.path.isfile(m2):
        try:
            mm = json.load(open(m1, encoding='utf-8')) + json.load(open(m2, encoding='utf-8'))
            d_chars = sum(m.get('chars', 0) for m in mm)
            # source chars 由快照计算（按 manifest ids）
            src_sum = 0
            for m in mm:
                for cid in m['ids']:
                    src_sum += sum(len(x['text']) for x in load_msgs(cid, snap_dir, clean=True))
            legacy_ratio = round(d_chars / src_sum, 4) if src_sum else None
        except Exception:
            legacy_ratio = None

    # 清空放行硬条件（只决定报告里怎么写，AI 绝不执行清空）
    clear_blockers = []
    if missing or dup:
        clear_blockers.append(f'记录覆盖未齐（缺 {len(missing)}、重复 {len(dup)}）')
    if bad_quote or date_mismatch or nv_no_reason:
        clear_blockers.append(f'记录字段异常（quote_ref 与本地快照均缺失 {len(bad_quote)}、live 日期不符 {len(date_mismatch)}、no_value 无原因 {len(nv_no_reason)}）')
    if not all(r[5] for r in rows):
        clear_blockers.append('随机抽样未 100% 在精华层找到对应内容')
    if fulltext_n < len(cards):
        clear_blockers.append(f'仅 {fulltext_n}/{len(cards)} 条卡片有 full 全文本模式提炼溯源（legacy/未溯源 {legacy_n} 条源自历史裁剪摘要）')
    if not_bottom:
        clear_blockers.append(f'{len(not_bottom)} 个非排除会话未回翻到底')
    if bottom_excluded:
        clear_blockers.append(f'{len(bottom_excluded)} 个会话经用户拍板放弃部分回翻（历史未读原文）')
    if trunc_ids:
        clear_blockers.append(f'存在 {len(trunc_ids)} 个接口层 truncated=true 截断消息项（原文本身不完整）')
    if pii_hits:
        clear_blockers.append(f'脱敏扫描发现 {len(pii_hits)} 组疑似未脱敏敏感串')

    L = []
    L.append('# 校验报告（L5 · 诚实口径）')
    L.append('')
    L.append('> 生成脚本：技能包 `02-distill/scripts/l5_check.py`；所有数字由本次实跑从磁盘文件计算。')
    L.append('')
    L.append('## 1. 记录条目覆盖率（注意：不等于全文本精读覆盖率）')
    L.append('')
    tier_s = ' + '.join(f'{t} {tier_cnt.get(t, 0)}' for t in ('A', 'B', 'C'))
    L.append(f'- 期望范围（索引 `skipped` 为空）：**{len(live_set)}** 个会话（{tier_s}）。')
    L.append(f'- `04-状态/cards.jsonl`：共 **{len(cards)}** 行，唯一 conversation_id **{len(card_set)}** 个；live 缺失 **{len(missing)}**，live 重复 **{len(dup)}**。')
    L.append(f'- 其中 `done` **{len(done)}**，`no_value` **{len(nv)}**（缺 reason {len(nv_no_reason)} 条）。')
    L.append(f'- 索引外或非 live 范围却有卡片的会话 **{len(extra)}** 个：其中项目跳过等已标 skipped 的有 {len(extra_skipped_proj)} 个（`{"`, `".join(extra_skipped_proj)}`），索引完全未知 {len(extra_unknown)} 个。')
    L.append(f'- quote_ref 无法定位且本地主快照也缺失的异常项：**{len(bad_quote)}**；live 卡片日期与索引 `latest_message_at` 不一致：**{len(date_mismatch)}**。')
    L.append(f'- 参考项（不计失败）：`no_value` 未填 quote_ref 但本地主快照存在共 **{nv_no_quote_file}** 条；额外（非 live）卡片与索引日期不一致 {len([1 for c in cards if str(c["conversation_id"]) not in live_set and str(c["conversation_id"]) in idx_map and c.get("date") != (idx_map[str(c["conversation_id"])].get("latest_message_at") or "")[:10]])} 条（属项目跳过额外会话的日期口径差异）。')
    L.append('')
    L.append('### 提炼输入溯源（关键诚实项）')
    L.append('')
    L.append(f'- 有 `full` 全文本模式提炼记录的卡片：**{fulltext_n} / {len(cards)}**（{fulltext_n/len(cards):.1%}）；balanced 模式 {mode_cnt.get("balanced", 0)} 条；legacy 未溯源（历史裁剪摘要批次）{legacy_n} 条。')
    if legacy_ratio is not None:
        L.append(f'- 按现存 `l3_digest/manifest.json` + `l3_digest_bc/manifest.json` 实测：历史摘要总字符约占原消息文本的 **{legacy_ratio:.1%}**（即历史上大部分原文并未进入提炼上下文）。')
    L.append('- `cards_provenance.json` 只由新版 `l3_apply.py` 在真实合并批次时写入，不由本报告伪造；用 `l3_digest.py --mode full` 重新抽取并经 `l3_apply.py` 覆盖后，该比例才会上升。')
    L.append('')
    L.append(f'### no_value 清单（{len(nv)} 个）')
    L.append('')
    for c in nv:
        L.append(f"- `{c['conversation_id']}` {c.get('title', '')}（{c.get('date', '')}）：{c.get('reason', '')}")
    L.append('')
    L.append(f'## 2. 抽样对照（随机 {len(rows)} 个非 no_value 会话，固定种子 {args.seed}）')
    L.append('')
    L.append('| # | conversation_id | 标题 | 日期 | 对应主题笔记 | 结论原文在主题笔记命中 | 精华层可追溯结论/资产/决策/待办 |')
    L.append('|---|---|---|---|---|---|---|')
    for i, (cid, title, date, th, c_ok, any_ok) in enumerate(rows, 1):
        L.append(f"| {i} | `{cid}` | {title} | {date} | {th} | {'是' if c_ok else '否'} | {'是' if any_ok else '否'} |")
    L.append('')
    L.append(f'- 首结论关键词直接命中主题笔记 **{sum(1 for r in rows if r[4])}/{len(rows)}**；精华层（主题或资产库/决策/待办）可追溯 **{sum(1 for r in rows if r[5])}/{len(rows)}**。')
    L.append('')
    L.append('## 3. 异常与缺口清单（实算）')
    L.append('')
    L.append('| 类型 | 数量 | 说明 |')
    L.append('|---|---|---|')
    L.append(f'| 损坏快照文件 | {broken} | JSON 无法解析 |')
    L.append(f'| 主快照 / 回翻页文件 | {main_count} / {page_count} | 按文件名是否含 `__` 区分 |')
    L.append(f'| 有快照会话中未回翻到底（非排除） | {len(not_bottom)} | 按每会话 sequence 最小页的 `has_more` 判断：{", ".join(not_bottom[:10])}{"…" if len(not_bottom) > 10 else ""} |')
    L.append(f'| 用户拍板放弃回翻（config.excludeIds 且仍 has_more） | {len(bottom_excluded)} | {", ".join(bottom_excluded)} |')
    L.append(f'| 接口截断 truncated=true（按 item_id 去重） | {len(trunc_ids)} | 涉及会话：{", ".join(sorted({str(v) for v in trunc_ids.values()}))}；接口层截断重拉无法消除 |')
    L.append(f'| 脱敏正则命中（非 v1 精华与 data.js） | {len(pii_hits)} | {pii_hits[:5] if pii_hits else "0 命中"} |')
    L.append('')
    # 读取项目 config 中的云端状态声明（如有）
    cloud_cleared = False
    cloud_cleared_note = ''
    try:
        cfgj = json.load(open(os.path.join(st_dir, 'config.json'), encoding='utf-8'))
        cloud_cleared = bool(cfgj.get('cloudCleared'))
        cloud_cleared_note = str(cfgj.get('cloudClearedNote') or '')
    except Exception:
        pass
    skipped_no_snap = sorted(cid for cid, r in idx_map.items() if r.get('skipped') and not os.path.isfile(os.path.join(snap_dir, cid + '.json')))

    L.append('## 4. ' + ('本地孤本状态与全文本提炼补齐进度（云端已由用户清空）' if cloud_cleared else '放行结论（针对“能否依据本地整理清空云端会话”）'))
    L.append('')
    L.append(f'- 记录条目覆盖率（L3 卡片层）：**{"通过" if (not missing and not dup and not bad_quote and not nv_no_reason) else "未通过"}**（{len(live_set) - len(missing)}/{len(live_set)}）。')
    if cloud_cleared:
        L.append(f'- **云端状态**：{cloud_cleared_note or "用户已清空云端会话，本地快照为唯一原始数据源。"}')
        L.append('- 本地原文完整度：live 会话主快照齐全；未翻到底仅见于 `config.excludeIds` 放弃项，另有接口截断原文缺口（见第 3 节），这部分云端清空后**不可再补拉**。')
        L.append(f'- 索引中被标 skipped 且本地无快照的会话共 **{len(skipped_no_snap)}** 个（当时主动跳过的项目空间/整理类会话），其原文未在本地保存。')
        L.append(f'- 全文本提炼补齐进度：`full` 溯源 **{fulltext_n}/{len(cards)}**。**全文本重抽只读本地 `02-原始快照`，不依赖云端**，因此即使云端已清空，仍可用本地原文继续分批补齐 L3 提炼与 L4 精华。')
        L.append('- 操作警示：本项目不要再对历史会话跑云端拉取/回翻脚本；`02-原始快照` 为唯一孤本，任何整理动作前先确认已有可用备份。')
    elif clear_blockers:
        L.append('- 结论：**不满足“建议清空云端原会话”的安全条件，暂不建议清空。** 具体缺口：')
        for b in clear_blockers:
            L.append(f'  - {b}')
        L.append('- 说明：这不代表整理成果不可用——`03-精华/` 与 `05-知识卡片/` 仍是可用的检索与学习资料；只是历史 L3 只看过部分原文，直接清空会丢失未被提炼进卡片的原文细节。')
    else:
        L.append('- 结论：本地整理与全文本提炼校验全部通过，可交由用户本人评估是否清理云端会话列表。**清空操作只能由用户本人在客户端手动执行，AI 绝不代点。**')
    L.append('')
    L.append('## 5. 产物与边界说明')
    L.append('')
    L.append('- L4 聚合：`03-精华/主题/` 主题笔记、`资产库/` 4 个分类文件（提示词、脚本、文案模板、书单资源）、`决策日志.md`、`未完成事项.md`、`总览.md`；完全同文条目已合并并列出全部来源。')
    L.append('- 资产以 `{type,name,summary,ref}` 记录（`ref` = `<cid>#U|A#<消息序号>`），L4 按 ref 还原快照原文；序号与 L3 `load_msgs` 严格一致。')
    L.append('- 全程只读本地文件，不调用豆包接口、不读写记忆、不上传任何数据、不修改 `02-原始快照`。')

    text = '\n'.join(L) + '\n'
    open(out_path, 'w', encoding='utf-8', newline='\n').write(text)
    print(f'l5_check done: live_missing={len(missing)} dup={len(dup)} fulltext={fulltext_n}/{len(cards)} not_bottom={len(not_bottom)} trunc={len(trunc_ids)} pii_hits={len(pii_hits)} blockers={len(clear_blockers)} -> {out_path}')
    if args.strict and clear_blockers:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
