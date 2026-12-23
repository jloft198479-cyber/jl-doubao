# -*- coding: utf-8 -*-
"""统一 L3 摘要生成器（全文本精读 / balanced 兼顾，支持通用 Agent 安全分批）。

用法：
  python l3_digest.py --root <项目根> [--tiers A,B,C] [--mode full|balanced] [--out-dir <目录>]
                      [--only-missing | --only-not-full] [--ids-file <cid清单.txt>]
                      [--batch-chars 65000] [--seg-chars 45000] [--msg-cap 4000]

通用 Agent 防呆设计：
1. 所有消息统一软折行（每行 <=800 字），首行 `U#i:`/`A#i:`，续行 `↳续:`，原文换行也不产生无归属裸行；
   任何 Agent 用 Read 按 offset/limit 分页读取都不会因单行超长被截断。
2. 每个任务包末尾写 `<<<END_TASK ...>>>` 结束标记并在 manifest 记录 `lines`，防“只读半截就交卷”。
3. 单会话超过 `--seg-chars` 自动按完整消息边界切为多个分段 part，manifest 记录每个 part 的输入/输出路径；
   配合 l3_apply.py 收齐所有 part 后合并去重一次性入库，绝不出现分段半成品覆盖正式卡片。
4. `--only-not-full` 依据 cards_provenance.json 跳过已 full 会话，支持跨天/跨会话断点续跑。
5. 重切批次时自动把旧批次草稿移入 `_archive_<时间戳>/`（只移不删），防止 Agent 拿旧批次输出冒充新批次。
"""
import argparse
import json
import os
import re
import shutil
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapshot_io import load_msgs, load_index_rows, clip_head_tail, blocks

CLUSTER_ORDER = ['提示词工程', '项目开发·章鱼Pi/代码', 'AI模型与产品选型', '技术排障与工具',
                 '知识解释与学习', '内容创作·增长盒子/头条', '图像视频生成', '生活与消费',
                 '其他·未归类', '索引外']

WRAP_WIDTH = 800


def soft_wrap_line(tag, i, txt, width=WRAP_WIDTH):
    """把一条消息的所有换行与超宽部分折成带归属前缀的多行，返回行列表。"""
    tag_str = f'{tag}#{i}:'
    cont_str = f'  ↳续: '
    natural = re.split(r'\r\n|\r|\n|\u2028|\u2029|\x0b|\x0c|\x1c|\x1d|\x1e|\x85', str(txt))
    lines = []
    first_done = False
    for seg in natural:
        if seg == '':
            # 保留段落空行信息，但不产生裸行
            lines.append(tag_str if not first_done else cont_str + '（空行）')
            first_done = True
            continue
        pos = 0
        n = len(seg)
        while pos < n:
            chunk = seg[pos:pos + width]
            if not first_done:
                lines.append(tag_str + chunk)
                first_done = True
            else:
                lines.append(cont_str + chunk)
            pos += width
    if not first_done:
        lines.append(tag_str + '（本条为空文本）')
    return lines


def format_msg_block(m, i, msg_cap):
    """生成单条消息的折行文本块及省略字数。"""
    tag = 'U' if m['role'] == 'user' else 'A'
    if msg_cap and msg_cap > 0:
        txt, omitted = clip_head_tail(m['text'], msg_cap)
    else:
        txt, omitted = m['text'], 0
    suffix = '  [注: 服务端标记 truncated=true，原消息在接口层已被截断]' if m['trunc'] else ''
    lines = soft_wrap_line(tag, i, txt + suffix)
    for lang, size, fl in blocks(m['text']):
        if size >= 200:
            safe_fl = re.sub(r'\s+', ' ', str(fl))[:120]
            lines.append(f'  ↳块提示: 含代码/文本块 [{lang}] {size}字 首行: {safe_fl}')
    return '\n'.join(lines), omitted


def digest_full(rec, msg_cap, wrap=True):
    cid, msgs = rec['cid'], rec['msgs']
    src_chars = sum(len(m['text']) for m in msgs)
    if wrap:
        block_strs, omitted_total = [], 0
        for i, m in enumerate(msgs):
            s, om = format_msg_block(m, i, msg_cap)
            block_strs.append(s)
            omitted_total += om
        body_inner = '\n'.join(block_strs)
    else:
        L = []
        omitted_total = 0
        for i, m in enumerate(msgs):
            tag = 'U' if m['role'] == 'user' else 'A'
            txt, omitted = clip_head_tail(m['text'], msg_cap)
            omitted_total += omitted
            L.append(f"{tag}#{i}:" + txt + ('  [truncated]' if m['trunc'] else ''))
        body_inner = '\n'.join(L)
    L_head = f"### [{cid}] {rec['title']} | {rec['date']} | {rec['cluster']} | {len(msgs)}条消息 | 原文{src_chars}字"
    lines = [L_head]
    if omitted_total > 0:
        lines.append(f'注: 本会话有超长单条消息触发 msg_cap 截断，共省略中段 {omitted_total} 字；其余内容完整，未看到部分请勿脑补。')
    lines.append(body_inner)
    body = '\n'.join(lines)
    src_cov = (1.0 - omitted_total / src_chars) if src_chars else 1.0
    return body, {'source_chars': src_chars, 'omitted_chars': omitted_total, 'omitted_msgs': 0, 'approx_coverage': round(max(0.0, src_cov), 4)}


def digest_balanced(rec, msg_cap):
    cid, msgs = rec['cid'], rec['msgs']
    src_chars = sum(len(m['text']) for m in msgs)
    H = f"### [{cid}] {rec['title']} | {rec['date']} | {rec['cluster']} | {len(msgs)}条"
    uidx = [i for i, m in enumerate(msgs) if m['role'] == 'user']
    aidx = [i for i, m in enumerate(msgs) if m['role'] == 'assistant']
    last_a = aidx[-1] if aidx else -1
    keep = {}
    u_cap = max(400, min(1500, msg_cap // 3)) if msg_cap > 0 else 1200
    a_cap = max(500, min(2200, msg_cap // 2)) if msg_cap > 0 else 1800
    for i in uidx:
        keep[i] = u_cap
    for i in aidx:
        keep[i] = (msg_cap if msg_cap > 0 else 100000) if i == last_a else a_cap
    lines = []
    omitted_list = []
    kept_chars = 0
    for i in sorted(keep):
        m = msgs[i]
        tag = 'U' if m['role'] == 'user' else 'A'
        txt, _ = clip_head_tail(m['text'], keep[i])
        kept_chars += len(txt)
        lines.extend(soft_wrap_line(tag, i, txt + ('  [服务端截断]' if m['trunc'] else '')))
    for i, m in enumerate(msgs):
        tag = 'U' if m['role'] == 'user' else 'A'
        eff_cap = keep.get(i, 0)
        if len(m['text']) > eff_cap:
            omitted_list.append(f"{tag}#{i}(共{len(m['text'])}字)")
    ratio = min(1.0, kept_chars / src_chars) if src_chars else 1.0
    header = f"{H} | 消息全文合计{src_chars}字"
    note = f"注: 本摘要采用 balanced 模式，仅展示约 {ratio:.0%} 正文字符；下列未完整展示的消息请勿脑补细节：{('；'.join(omitted_list[:60])) if omitted_list else '无'}"
    if len(omitted_list) > 60:
        note += f" …另有 {len(omitted_list) - 60} 条略"
    body = '\n'.join([header] + lines + [note])
    return body, {'source_chars': src_chars, 'omitted_chars': max(0, src_chars - kept_chars), 'omitted_msgs': len(omitted_list), 'approx_coverage': ratio}


def archive_existing(out):
    """重切前把旧的批次草稿/清单归档到 _archive_时间戳/，避免旧输出冒充新批次。"""
    leftovers = [n for n in os.listdir(out)
                 if (n.startswith('batch_') and (n.endswith('.txt') or n.endswith('.jsonl')))
                 or n in ('manifest.json', 'run_meta.json', '抽取指令.md')
                 or (n == 'parts' and os.path.isdir(os.path.join(out, n)))]
    if not leftovers:
        return None
    ts = time.strftime('%Y%m%d-%H%M%S')
    arch = os.path.join(out, f'_archive_{ts}')
    k = 1
    while os.path.exists(arch):
        k += 1
        arch = os.path.join(out, f'_archive_{ts}_{k}')
    os.makedirs(arch)
    for n in leftovers:
        shutil.move(os.path.join(out, n), os.path.join(arch, n))
    return arch


def write_task_file(path, body, batch_no, ids_label, seg_label=''):
    """在正文末尾附加一行自包含总行数的结束标记，返回 (总行数, 结束标记)。"""
    content_lines = body.split('\n')
    n_total = len(content_lines) + 1  # +1 为结束标记行本身
    marker = f"<<<END_TASK batch={batch_no} {seg_label}file_lines={n_total}>>>"
    full_text = '\n'.join(content_lines) + '\n' + marker + '\n'
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(full_text)
    real_lines = full_text.count('\n')
    assert real_lines == n_total, (path, real_lines, n_total)
    return real_lines, marker


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--out-dir', default='', help='摘要输出目录，默认 <state-dir>/l3_digest')
    ap.add_argument('--tiers', default='A,B,C', help='逗号分隔档位，如 A 或 A,B,C')
    ap.add_argument('--extra-ids', default='', help='显式追加的非索引内 cid（逗号分隔），默认空')
    ap.add_argument('--ids-file', default='', help='只处理该文件里列出的 cid（支持换行或逗号分隔，优先级高于 tiers）')
    ap.add_argument('--only-missing', action='store_true', help='只处理 cards.jsonl 尚未覆盖的会话（按行覆盖判断）')
    ap.add_argument('--only-not-full', action='store_true', help='只处理 cards_provenance.json 中尚未标记为 mode=full 的会话（全文本重抽断点续跑首选）')
    ap.add_argument('--mode', choices=['full', 'balanced'], default='full')
    ap.add_argument('--msg-cap', type=int, default=4000, help='单条消息最大字数（超出掐头去尾并显式标注），0 表示完全不截断单条')
    ap.add_argument('--batch-chars', type=int, default=65000, help='普通多会话任务包的目标最大字符数，默认 65000')
    ap.add_argument('--seg-chars', type=int, default=45000, help='单会话格式化后超过该字数则自动分段（每段独占任务 part），默认 45000')
    ap.add_argument('--state-dir', default='', help='状态目录（读取 cards.jsonl / cards_provenance.json 判断进度），默认 <root>/04-状态；测试演练时传入临时目录')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    state_dir = os.path.abspath(args.state_dir) if args.state_dir else os.path.join(root, '04-状态')
    snap = os.path.join(root, '02-原始快照')
    out = os.path.abspath(args.out_dir) if args.out_dir else os.path.join(state_dir, 'l3_digest')
    os.makedirs(out, exist_ok=True)
    tiers = {t.strip().upper() for t in args.tiers.split(',') if t.strip()}
    have_cards = set()
    if args.only_missing and os.path.isfile(os.path.join(state_dir, 'cards.jsonl')):
        have_cards = {json.loads(l)['conversation_id'] for l in open(os.path.join(state_dir, 'cards.jsonl'), encoding='utf-8') if l.strip()}

    full_done = set()
    if args.only_not_full:
        prov_p = os.path.join(state_dir, 'cards_provenance.json')
        prov = json.load(open(prov_p, encoding='utf-8')) if os.path.isfile(prov_p) else {}
        full_done = {str(cid) for cid, info in prov.items() if isinstance(info, dict) and info.get('mode') == 'full'}

    ids_filter = None
    if args.ids_file:
        raw_ids = open(args.ids_file, encoding='utf-8-sig').read()
        ids_filter = {x.strip() for x in raw_ids.replace(',', '\n').splitlines() if x.strip()}

    idx_rows = load_index_rows(root)
    idx_map = {str(r['conversation_id']): r for r in idx_rows}

    def skip_by_done(cid):
        return (cid in have_cards) or (cid in full_done)

    if ids_filter is not None:
        selected = []
        for cid in sorted(ids_filter):
            if skip_by_done(cid):
                continue
            if cid in idx_map:
                selected.append(idx_map[cid])
            else:
                selected.append({'conversation_id': cid, 'title': '', 'tier': 'EXTRA', 'cluster': '索引外', 'latest_message_at': ''})
    else:
        selected = [r for r in idx_rows if not r.get('skipped') and r.get('tier') in tiers and not skip_by_done(str(r['conversation_id']))]
        extra_list = [x.strip() for x in args.extra_ids.split(',') if x.strip()]
        sel_cids = {str(r['conversation_id']) for r in selected}
        for cid in extra_list:
            if cid not in sel_cids and not skip_by_done(cid):
                selected.append(idx_map.get(cid) or {'conversation_id': cid, 'title': '', 'tier': 'EXTRA', 'cluster': '索引外', 'latest_message_at': ''})

    recs = []
    for r in selected:
        cid = str(r['conversation_id'])
        msgs = load_msgs(cid, snap, clean=True)
        date = (r.get('latest_message_at') or r.get('created_at') or '')[:10]
        if not date:
            date = (msgs[-1]['created_at'][:10] if msgs and msgs[-1]['created_at'] else '?')
        recs.append({'cid': cid, 'title': r.get('title') or '未命名', 'date': date,
                     'cluster': r.get('cluster', ''), 'tier': r.get('tier', 'EXTRA'), 'msgs': msgs})

    def order_key(rec):
        c = CLUSTER_ORDER.index(rec['cluster']) if rec['cluster'] in CLUSTER_ORDER else 99
        return (rec['tier'] != 'A', rec['tier'] != 'B', c, rec['date'])

    recs.sort(key=order_key)

    # 归档旧草稿，防止重切后新 manifest 配到旧 out jsonl
    archive_existing(out)
    os.makedirs(os.path.join(out, 'parts'), exist_ok=True)

    # 构建任务包：普通包 items 为 [(rec, body)]；分段包为单会话 segments 列表
    task_specs = []
    cur, cur_chars = [], 0
    for rec in recs:
        if args.mode == 'full':
            # 用未分段的完整长度判断是否需分段（加 500 字会话头余量）
            full_d, st = digest_full(rec, args.msg_cap)
            rec['stat'] = st
            rec['approx_coverage'] = st['approx_coverage']
            if len(full_d) > args.seg_chars:
                if cur:
                    task_specs.append(('group', cur)); cur, cur_chars = [], 0
                # 按消息块边界切分
                msg_blocks = []
                omitted_list = []
                for i, m in enumerate(rec['msgs']):
                    s, om = format_msg_block(m, i, args.msg_cap)
                    msg_blocks.append((i, s))
                    if om > 0:
                        omitted_list.append(f'{"U" if m["role"]=="user" else "A"}#{i}(省略{om}字)')
                segs_blocks = []
                seg_cur, seg_len = [], 0
                for i, b in msg_blocks:
                    if seg_cur and seg_len + len(b) > args.seg_chars:
                        segs_blocks.append(seg_cur); seg_cur, seg_len = [], 0
                    seg_cur.append((i, b)); seg_len += len(b) + 1
                if seg_cur:
                    segs_blocks.append(seg_cur)
                segs = []
                K = len(segs_blocks)
                for k, sb in enumerate(segs_blocks, 1):
                    i_from, i_to = sb[0][0], sb[-1][0]
                    head = (f"### [{rec['cid']}] {rec['title']} | {rec['date']} | {rec['cluster']} | "
                            f"【单会话分段 {k}/{K}】本段消息序号 {i_from}..{i_to}（全会话共 {len(rec['msgs'])} 条消息，其余段由别的任务处理）")
                    note = f"注: 本段内以下超长消息触发了单条截断，未看到部分勿脑补：{'、'.join(omitted_list)}" if omitted_list else ''
                    body = head + ('\n' + note if note else '') + '\n' + '\n'.join(b for _, b in sb)
                    segs.append({'seg': k, 'seg_total': K, 'body': body, 'msg_from': i_from, 'msg_to': i_to,
                                 'source_chars': sum(len(rec['msgs'][j]['text']) for j in range(i_from, i_to + 1))})
                task_specs.append(('seg', {'rec': rec, 'segs': segs}))
            else:
                d = full_d
                if cur and cur_chars + len(d) > args.batch_chars:
                    task_specs.append(('group', cur)); cur, cur_chars = [], 0
                cur.append((rec, d)); cur_chars += len(d) + 2
        else:
            d, st = digest_balanced(rec, args.msg_cap)
            rec['stat'] = st
            rec['approx_coverage'] = st['approx_coverage']
            if cur and cur_chars + len(d) > args.batch_chars:
                task_specs.append(('group', cur)); cur, cur_chars = [], 0
            cur.append((rec, d)); cur_chars += len(d) + 2
    if cur:
        task_specs.append(('group', cur))

    manifest = []
    for n, (kind, payload) in enumerate(task_specs, 1):
        if kind == 'group':
            b = payload
            name = f'batch_{n:03d}.txt'
            out_name = f'batch_{n:03d}.jsonl'
            body = '\n'.join(d for _, d in b)
            lines, _ = write_task_file(os.path.join(out, name), body, n, len(b))
            src_c = sum(r['stat']['source_chars'] for r, _ in b)
            min_cov = min(r['approx_coverage'] for r, _ in b)
            manifest.append({
                'batch': n, 'kind': 'group', 'file': name, 'out_file': out_name, 'lines': lines,
                'count': len(b), 'chars': len(body), 'source_chars': src_c,
                'approx_coverage': round(min_cov, 4),
                'tiers': sorted({r['tier'] for r, _ in b}),
                'clusters': sorted({r['cluster'] for r, _ in b}),
                'ids': [r['cid'] for r, _ in b],
            })
        else:
            rec = payload['rec']
            segs_meta = []
            tot_chars = 0
            for s in payload['segs']:
                fn = f"batch_{n:03d}_part{s['seg']}.txt"
                on = f"parts/batch_{n:03d}_part{s['seg']}.jsonl"
                os.makedirs(os.path.join(out, 'parts'), exist_ok=True)
                lines, _ = write_task_file(os.path.join(out, fn), s['body'], n, rec['cid'], seg_label=f"seg={s['seg']}/{s['seg_total']} ")
                tot_chars += len(s['body'])
                segs_meta.append({
                    'seg': s['seg'], 'seg_total': s['seg_total'],
                    'file': fn, 'out_file': on, 'lines': lines,
                    'msg_from': s['msg_from'], 'msg_to': s['msg_to'],
                    'chars': len(s['body']), 'source_chars': s['source_chars'],
                })
            manifest.append({
                'batch': n, 'kind': 'segmented', 'file': segs_meta[0]['file'], 'out_file': segs_meta[0]['out_file'],
                'count': 1, 'chars': tot_chars,
                'source_chars': rec['stat']['source_chars'],
                'approx_coverage': round(rec['approx_coverage'], 4),
                'tiers': [rec['tier']], 'clusters': [rec['cluster']],
                'ids': [rec['cid']], 'segments': segs_meta,
            })

    # 清理空 parts 目录（part 输出草稿由 l3_progress.py 返回 dispatch 时自动建父目录）
    parts_dir = os.path.join(out, 'parts')
    if os.path.isdir(parts_dir) and not os.listdir(parts_dir):
        os.rmdir(parts_dir)

    with open(os.path.join(out, 'manifest.json'), 'w', encoding='utf-8', newline='\n') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    total_src = sum(m['source_chars'] for m in manifest)
    total_dig = sum(m['chars'] for m in manifest)
    meta = {
        'generated_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'mode': args.mode, 'msg_cap': args.msg_cap, 'tiers': sorted(tiers),
        'batch_chars': args.batch_chars, 'seg_chars': args.seg_chars,
        'convs': len(recs), 'batches': len(manifest),
        'segmented_convs': sum(1 for m in manifest if m.get('kind') == 'segmented'),
        'source_chars': total_src, 'digest_chars': total_dig,
        'digest_to_source_ratio': round(total_dig / total_src, 4) if total_src else 1.0,
        'note': 'ratio 为输入文本字符数 / 快照消息文本字符数；full 模式仅对超 msg_cap 的单条消息截头尾并显式标注，软折行不改变正文内容。',
    }
    with open(os.path.join(out, 'run_meta.json'), 'w', encoding='utf-8', newline='\n') as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out, '抽取指令.md'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(EXTRACT_PROMPT)
    print(f"mode={args.mode} convs={len(recs)} batches={len(manifest)} segmented_convs={meta['segmented_convs']} source_chars={total_src} ratio={meta['digest_to_source_ratio']:.3f} out={out}")


EXTRACT_PROMPT = """# L3 会话全文本精读抽取指令（所有执行 Agent 通用，照此执行即可）

你是一名知识提炼员。你会被分配一个输入文件（或分段 part 文件）和一个指定的输出 `.jsonl` 路径。

## 一、先确认你把输入读完了（最重要，没读完严禁写结果）
1. **软折行规则**：输入里每条消息的第一行以 `U#数字:`（用户消息）或 `A#数字:`（助手消息）开头，例如 `A#17:...`；紧接着以 `↳续:` 开头的缩进行，都是**上一条消息的后续内容**（因为原始换行或单段超过 800 字被折行）。阅读时把 `U#i:` 行和它后面所有 `↳续:` 行拼起来理解，才是完整的一条消息。`i` 是该会话从 0 开始的全局消息序号（资产 ref 只取这个数字 i，与 `U`/`A` 对应角色一致）。
2. **必须读到文件最后一行**：文件最后一行固定为 `<<<END_TASK ...>>>`（里面带 `file_lines=总行数`）。用 Read 工具读取时，若单次读不完（例如默认最多 2000 行），**必须用 `offset` 参数继续读下一页，直到亲眼看到 `<<<END_TASK` 行**。没看到结束标记就交卷 = 只读了半截，一律判失败。
3. **核对会话覆盖**：
   - 普通批：任务文件含多个会话（每个会话以 `### [会话ID] 标题 | 日期 | 分类 | ...` 开头），你必须为清单里的**每一个会话**各输出且只输出一行 JSON，不多也不少。
   - 分段批（文件头带 `【单会话分段 k/K】`）：你只读了这个长会话的第 k 段（消息序号 a..b）。**照常为这个会话 ID 输出一行 JSON**，内容只提炼本段里确实读到的信息即可（`ref` 照常写全局序号 `i`）。后续会有合并脚本把 k/K 各段自动拼接去重，你**不需要**去读别的段文件，也不要在结论里写“本段属于第几部分”之类的废话。**分段任务只抓本段最有长期价值的核心结论与决策（建议结论 3–10 条、决策 1–5 条，其余非核心细节不硬凑），避免几十段合并后卡片臃肿。**

## 二、输出 JSONL 格式（写到指定的 `.jsonl` 文件）
UTF-8 编码、无 BOM、一行一个完整 JSON 对象（字符串内禁止出现真实换行），不要 Markdown 代码围栏，不要解释性前言后语。
每行字段：
- `conversation_id`：标题行 `[ ]` 内的会话 ID（字符串，原样照抄）。
- `title`：标题行标题（字符串）。
- `date`：标题行中的日期 `YYYY-MM-DD`（管线会按索引最新日期自动归一）。
- `cluster`：主题分类名（若标题行的旧分类与正文主要内容明显不符——例如标题叫“修正agents文件”但正文 90% 是微头条选题——按正文实际主题填写，如 `内容创作·增长盒子/头条`；否则沿用标题行分类）。
- `tags`：1–4 个检索标签（字符串数组）。
- `conclusions`：有长期复用价值的结论、方法、概念辨析、关键事实（非空字符串数组；没有写 `[]`）。
  - ❌ 错误写法：`"conclusions": [{"point": "要做什么", "why": "原因"}]`（不允许包成对象！）
  - ✅ 正确写法：`"conclusions": ["要做什么：……（原因/依据一句话写进同一句字符串里）"]`（`decisions`、`todos` 同理，全部只能是字符串数组！）
- `decisions`：用户拍板的决策、长期偏好、明确边界、方案被否原因、踩坑教训（非空字符串数组；没有写 `[]`）。
- `assets`：可直接复用的成品资产数组，每项 `{"type":"提示词","name":"简短名称","summary":"一句话说明","ref":"<会话ID>#A#<消息序号>"}`。
  - **`type` 只能是这四个字符串之一：`提示词`、`脚本`、`文案模板`、`书单资源`**（写“代码”“工具”“文章”等其他值会被校验脚本直接拒绝）。
  - `ref` 格式固定为 `<conversation_id>#U#<i>` 或 `<conversation_id>#A#<i>`，`U`/`A` 直接看你读到那条消息行首写的是 `U#i:` 还是 `A#i:`（照抄行首字母就不会错）。
  - `ref` 必须指向**真的包含该成品原文的那一条消息**（不能指向只说“已经写好了”但正文里没有成品的短回复）；找不到原文级成品就不收资产，**宁缺毋滥，绝不硬凑**。
- `todos`：会话结束时仍未完成/待拍板的事项（字符串数组，注明历史时点，没有写 `[]`）。
- `no_value`：若四类全空且纯属无价值闲聊，写 `true` 并填非空 `reason` 说明为什么没价值；否则写 `false`（非 `no_value` 时四类至少一项非空）。
- `quote_ref`：固定写 `02-原始快照/<conversation_id>.json`。

## 三、内容质量硬规矩（换 Agent 也必须保持的水准）
1. **不被标题绑架、不被末尾一两条带偏**：按整篇正文实际讨论的内容提炼。严禁用户问了 10 个技术问题、最后 1 句聊起起名，你只写起名；也严禁只读前半段就概括全篇。
2. **关键信息写具体**：保留核心数字、参数、操作路径、命令与因果链，不要写成空泛正确的废话。但**一切数字、政策、价格、软件版本/包名、平台规则、财经数据都要带会话时点意识**——对时效性强的内容在句末注明“（会话当时口径，引用前核最新）”。
3. **区分“已验证事实”与“AI 未验证说法/危险建议”**：
   - 会话中 AI 推荐但没实测验证的软件、npm 包名、端口、接口命令，写进结论或决策时须注明“会话推荐口径、未经实测”；
   - 会话中 AI 给过的**高危/破坏性操作**（如整删注册表键、批量删用户目录、`bypass permissions` 裸奔等），不得当成正确教程写进 `conclusions` 让人照做，必须放进 `decisions` 作为风险警示并写明正确替代做法；
   - 若问题最后**并未确认解决**（用户没反馈修好或还在报错），必须如实标注“排障未闭环/未确认生效”，不能把中间试过的方案写成已验证结论。
4. **用户偏好与边界优先级最高**：用户明确说的“以后都按…”“不要给我一堆清单只推一个”“这个不发微头条只自己看”“嫌太繁琐”等长期约束和选题红线，务必写进 `decisions`，防止以后别的 AI 从知识库翻出旧建议又犯一遍。
5. **用户后来的纠正 > 早期错误答案**；区分用户自己的观点、外部检索结论与纯推测。若标注了「中段省略」「balanced」或「truncated=true」，未读到的部分绝不脑补编造。
6. 写完后自检：输出文件的行数是否等于应覆盖的会话数（普通批为会话数，分段 part 固定为 1 行）？每行是不是合法 JSON（可用 Python `json.loads` 验证）？资产 `type` 是否全在四个合法值内？
"""


if __name__ == '__main__':
    main()
