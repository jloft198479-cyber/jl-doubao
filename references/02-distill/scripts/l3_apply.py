# -*- coding: utf-8 -*-
"""统一 L3 批次校验与原子合并进 cards.jsonl（替代旧分叉脚本）。

用法：
  python l3_apply.py --root <项目根> --batch 1 [--digest-dir <摘要目录>] [--out-dir <抽取结果目录>]
                     [--state-dir <状态目录，测试可指向临时目录>] [--cards <临时cards路径>]

防呆能力：
1. 普通批读 <out-dir>/<out_file>（默认相对 --out-dir，兼容回退 --digest-dir）；分段批（manifest 项带 segments）
   先检查**全部** part 输出文件已存在，缺任何一个直接退出且不写 cards.jsonl，杜绝长会话只抽一段就覆盖正式卡片。
2. 同一会话的多条局部记录先按 cid 合并去重（结论/决策/待办/标签/资产），再做硬校验后一次性 upsert；
   重跑同一批幂等不重复。
3. 硬校验：asset.type 仅限 提示词/脚本/文案模板/书单资源（非法 type 在旧版会被 L4 静默塞进脚本桶）；
   conclusions/decisions/todos/tags 必须为字符串数组；ref 格式、消息序号边界与 U/A 角色一致；
   列表外 id、缺清单 id、非 no_value 却四类全空一律拒绝；
   所有字符串字段禁止出现控制字符或换行（拦截 Windows 路径反斜杠被误写成 \b/\n 等 JSON 转义导致的脏数据）。
4. 原子写整文件 + 追加式写 cards_provenance.json（记录每个 cid 的 mode 与覆盖率），支持断点续跑。
"""
import argparse
import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapshot_io import load_msgs, load_index_rows

VALID_ASSET_TYPES = ('提示词', '脚本', '文案模板', '书单资源')
LIST_FIELDS = ('conclusions', 'decisions', 'todos')


def load_jsonl(path):
    out = []
    with open(path, encoding='utf-8-sig') as f:
        for k, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception as e:
                raise ValueError(f'{path} 第{k}行 JSON 解析失败: {e}')
    return out


def atomic_write_jsonl(path, rows):
    tmp = path + f'.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, path)


def _dedup_strs(seq):
    seen, out = set(), []
    for x in seq:
        if not isinstance(x, str):
            out.append(x)
            continue
        s = x.strip()
        k = re.sub(r'\s+', '', s)
        if s and k not in seen:
            seen.add(k)
            out.append(s)
    return out


def _coerce_str_item(x):
    """温和归一化：把子 Agent 偶发写成的单文本 dict（如 {"point":"..."}）提取为字符串；无法识别则原样返回交由校验拒绝。"""
    if isinstance(x, str):
        return x.strip()
    if isinstance(x, dict):
        for k in ('point', 'text', 'content', 'conclusion', 'item', 'title'):
            v = x.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        vals = [v.strip() for v in x.values() if isinstance(v, str) and v.strip()]
        if len(vals) == 1:
            return vals[0]
    return x


ASSET_TYPE_ALIASES = {
    '代码': '脚本', '代码脚本': '脚本', '命令脚本': '脚本', '工具脚本': '脚本', '脚本代码': '脚本',
    'prompt': '提示词', 'Prompt': '提示词', 'PROMPT': '提示词', '指令': '提示词',
    '文案': '文案模板', '模板': '文案模板', '话术模板': '文案模板', '话术': '文案模板',
    '书单': '书单资源', '资源': '书单资源', '书籍': '书单资源',
}

CTRL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')


def _iter_strings(obj, path=''):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_strings(v, f'{path}.{k}' if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_strings(v, f'{path}[{i}]')
    elif isinstance(obj, str):
        yield path, obj


def find_control_char_errors(card, cid):
    """拒绝卡片任意字符串字段里的控制字符/换行，防止 Windows 路径被 JSON 转义悄悄吞字。"""
    errs = []
    for path, val in _iter_strings(card):
        m = CTRL_CHAR_RE.search(val)
        if not m:
            continue
        ch = m.group(0)
        code = ord(ch)
        kind = '换行符' if ch in '\r\n' else '控制字符'
        errs.append(
            f'{cid} 字段 {path} 含非法{kind} U+{code:04X}（L3 卡片字段必须是单行文本；'
            f'Windows 路径反斜杠请在 JSON 中写成双反斜杠或改用正斜杠，避免 \\b/\\n 等被转义成控制字符）'
        )
        if len(errs) >= 5:
            break
    return errs


def merge_card_group(group):
    """把同一 conversation_id 的多条局部卡片记录合并成一条（用于分段汇总）。"""
    if len(group) == 1:
        return dict(group[0])
    base = group[0]
    out = {
        'conversation_id': base.get('conversation_id'),
        'title': next((g.get('title') for g in group if g.get('title')), ''),
        'date': next((g.get('date') for g in group if g.get('date')), ''),
        'cluster': next((g.get('cluster') for g in group if g.get('cluster')), ''),
        'tags': [x for x in _dedup_strs([t for g in group for t in (g.get('tags') or []) if isinstance(t, str)])][:4],
        'quote_ref': next((g.get('quote_ref') for g in group if g.get('quote_ref')), ''),
    }
    for k in LIST_FIELDS:
        # 若原始里混入了非字符串（如 dict），保留下来让后续类型校验报错，不静默吞掉
        raw_items = [x for g in group for x in (g.get(k) or [])]
        non_str = [x for x in raw_items if not isinstance(x, str)]
        strs = _dedup_strs([x for x in raw_items if isinstance(x, str)])
        out[k] = strs + non_str
    assets, seen_refs = [], set()
    for g in group:
        raw_assets = g.get('assets') or []
        if not isinstance(raw_assets, list):
            assets.append(raw_assets)
            continue
        for a in raw_assets:
            if not isinstance(a, dict):
                assets.append(a)
                continue
            ref = a.get('ref')
            if ref not in seen_refs:
                seen_refs.add(ref)
                assets.append(a)
    out['assets'] = assets
    all_nv = all(bool(g.get('no_value')) for g in group)
    out['no_value'] = all_nv
    if all_nv:
        out['reason'] = '；'.join(_dedup_strs([g.get('reason', '') for g in group if isinstance(g.get('reason'), str)])) or '各分段均无长期复用价值'
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--batch', type=int, required=True)
    ap.add_argument('--digest-dir', default='', help='含 manifest.json 的摘要目录，默认 <root>/04-状态/l3_digest')
    ap.add_argument('--out-dir', default='', help='模型输出所在目录，默认 <state-dir>/l3_out；分段批 part 也支持放在 digest-dir 下对应相对路径')
    ap.add_argument('--cards', default='', help='cards.jsonl 路径（默认 <state-dir>/cards.jsonl，测试可指定临时路径）')
    ap.add_argument('--state-dir', default='', help='状态目录（cards.jsonl 与 cards_provenance.json 所在处），默认 <root>/04-状态')
    ap.add_argument('--strict-new', action='store_true', help='已存在于 cards.jsonl 的 id 报错而非幂等覆盖')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    state_dir = os.path.abspath(args.state_dir) if args.state_dir else os.path.join(root, '04-状态')
    os.makedirs(state_dir, exist_ok=True)
    ddir = os.path.abspath(args.digest_dir) if args.digest_dir else os.path.join(state_dir, 'l3_digest')
    odir = os.path.abspath(args.out_dir) if args.out_dir else os.path.join(state_dir, 'l3_out')
    cards_path = os.path.abspath(args.cards) if args.cards else os.path.join(state_dir, 'cards.jsonl')

    man_raw = json.load(open(os.path.join(ddir, 'manifest.json'), encoding='utf-8'))
    man = man_raw if isinstance(man_raw, list) else [man_raw]
    m = next((x for x in man if x['batch'] == args.batch), None)
    if not m:
        print(f'!! manifest 中不存在批次 {args.batch}')
        sys.exit(1)

    def resolve_in(rel):
        for base in (odir, ddir):
            p = os.path.join(base, rel)
            if os.path.isfile(p):
                return p
        return os.path.join(odir, rel)

    want = [str(x) for x in m['ids']]
    want_set = set(want)
    input_paths, missing_files = [], []

    if m.get('segments'):
        expected_parts = [s['out_file'] for s in m['segments']]
        for rel in expected_parts:
            p = resolve_in(rel)
            if not os.path.isfile(p):
                missing_files.append(rel)
            else:
                input_paths.append(p)
        if missing_files:
            print(f'!! 分段批 batch={args.batch} 分段输出尚未收齐（{len(expected_parts) - len(missing_files)}/{len(expected_parts)}），本次未写入任何内容。缺失：')
            for x in missing_files:
                print('   -', x)
            sys.exit(2)
    else:
        rel = m.get('out_file') or f"batch_{args.batch:02d}.jsonl"
        p = resolve_in(rel)
        if not os.path.isfile(p):
            alt = os.path.join(odir, f"batch_{args.batch:02d}.jsonl")
            if os.path.isfile(alt):
                p = alt
            else:
                print(f'!! 批次结果文件不存在: {p}')
                sys.exit(1)
        input_paths.append(p)

    try:
        raw_rows = []
        for p in input_paths:
            raw_rows.extend(load_jsonl(p))
    except ValueError as e:
        print(f'!! {e}')
        sys.exit(1)

    groups, errs = {}, []
    for c in raw_rows:
        if not isinstance(c, dict):
            errs.append('存在非 JSON 对象行')
            continue
        cid = str(c.get('conversation_id') or '')
        if cid not in want_set:
            errs.append(f'不在本批清单: {cid}（本批应处理 {sorted(want_set)[:10]}...，请确认没拿错别的批次的输出文件）')
            continue
        groups.setdefault(cid, []).append(c)

    missing = [cid for cid in want if cid not in groups]
    if errs:
        print('校验未通过:')
        print('\n'.join(' - ' + e for e in errs[:50]))
        sys.exit(1)
    if missing:
        print('本批未覆盖全部清单(未写入): 缺', len(missing), '个 ->', ', '.join(missing[:30]))
        sys.exit(2)

    new = [merge_card_group(groups[cid]) for cid in want]

    idx_rows = load_index_rows(root)
    idx_map = {str(r['conversation_id']): r for r in idx_rows}
    msg_cache, norm_fixed, warns = {}, 0, []
    auto_fixed = {'list_obj_to_str': 0, 'ref_role': 0, 'asset_type_alias': 0}

    existing = load_jsonl(cards_path) if os.path.isfile(cards_path) else []

    for c in new:
        cid = c['conversation_id']
        errs.extend(find_control_char_errors(c, cid))
        if args.strict_new and any(str(x.get('conversation_id')) == cid for x in existing):
            errs.append(f'已在 cards.jsonl(--strict-new): {cid}')
        if cid in idx_map:
            exp_date = (idx_map[cid].get('latest_message_at') or idx_map[cid].get('created_at') or '')[:10]
            if exp_date and c.get('date') != exp_date:
                c['date'] = exp_date
                norm_fixed += 1
        if not isinstance(c.get('title'), str) or not c.get('title'):
            errs.append(f'缺有效 title: {cid}')
        c.setdefault('tags', [])
        if not isinstance(c['tags'], list) or any(not isinstance(t, str) for t in c['tags']):
            errs.append(f'tags 必须为字符串数组: {cid}')
        else:
            c['tags'] = c['tags'][:4]
        for k in LIST_FIELDS:
            if c.get(k) is None:
                c[k] = []
            if isinstance(c[k], list):
                before_list = c[k]
                c[k] = [_coerce_str_item(x) for x in before_list]
                auto_fixed['list_obj_to_str'] += sum(1 for a, b in zip(before_list, c[k]) if a != b)
            if not isinstance(c[k], list) or any(not isinstance(x, str) or not x.strip() for x in c[k]):
                errs.append(f'{k} 必须为非空字符串组成的数组（不能传无法识别的对象/数字/空串）: {cid}')

        if c.get('no_value'):
            if not c.get('reason') or not isinstance(c.get('reason'), str):
                errs.append(f'no_value 缺非空 reason: {cid}')
        else:
            if not any(c.get(k) for k in ('conclusions', 'decisions', 'assets', 'todos')):
                errs.append(f'非 no_value 但四类全空: {cid}')

        qr = str(c.get('quote_ref') or f'02-原始快照/{cid}.json').replace('\\', '/')
        c['quote_ref'] = qr
        if not os.path.isfile(os.path.join(root, qr)):
            errs.append(f'quote_ref 不存在: {qr}')

        assets = c.get('assets') or []
        if not isinstance(assets, list):
            errs.append(f'assets 必须为数组: {cid}')
            continue
        if cid not in msg_cache:
            msg_cache[cid] = load_msgs(cid, os.path.join(root, '02-原始快照'), clean=False)
        msgs = msg_cache[cid]
        for a in assets:
            if not isinstance(a, dict) or not (a.get('type') and a.get('name') and a.get('ref')):
                errs.append(f'asset 缺字段或非对象(type/name/ref): {cid}')
                continue
            if a['type'] in ASSET_TYPE_ALIASES:
                a['type'] = ASSET_TYPE_ALIASES[a['type']]
                auto_fixed['asset_type_alias'] += 1
            if a['type'] not in VALID_ASSET_TYPES:
                errs.append(f'asset.type 非法 "{a["type"]}"（只能为 {" / ".join(VALID_ASSET_TYPES)}）: {cid} {a.get("name")}')
            mm = re.fullmatch(rf'{re.escape(cid)}#(U|A)#(\d+)', str(a['ref']))
            if not mm:
                errs.append(f'asset ref 格式错误(应为 <cid>#U|A#序号): {a["ref"]}')
                continue
            tag, idx = mm.group(1), int(mm.group(2))
            if idx < 0 or idx >= len(msgs):
                errs.append(f'asset ref 消息序号越界(共{len(msgs)}条): {a["ref"]}')
            else:
                actual_role = msgs[idx]['role']
                correct_tag = 'U' if actual_role == 'user' else 'A'
                if tag != correct_tag:
                    # 序号 i 指向哪条消息是确定的，U/A 只是角色冗余标记，自动对齐到真实角色，避免无谓返工
                    a['ref'] = f'{cid}#{correct_tag}#{idx}'
                    auto_fixed['ref_role'] += 1
                if len(msgs[idx]['text']) < 100 and a['type'] in ('脚本', '提示词'):
                    warns.append(f'提示(不阻断): {a["ref"]} 消息文本仅 {len(msgs[idx]["text"])} 字，请确认它确实包含「{a["name"]}」原文而非仅一句说明')

    if errs:
        print('校验未通过:')
        print('\n'.join(' - ' + e for e in errs[:80]))
        sys.exit(1)
    for w in warns:
        print('WARN ' + w)

    new_map = {str(c['conversation_id']): c for c in new}
    merged_rows, written = [], set()
    for c in existing:
        cid = str(c['conversation_id'])
        if cid not in written:
            merged_rows.append(new_map.get(cid, c))
            written.add(cid)
    for c in new:
        cid = str(c['conversation_id'])
        if cid not in written:
            merged_rows.append(c)
            written.add(cid)
    atomic_write_jsonl(cards_path, merged_rows)

    run_meta_p = os.path.join(ddir, 'run_meta.json')
    rmeta = json.load(open(run_meta_p, encoding='utf-8')) if os.path.isfile(run_meta_p) else {}
    prov_path = os.path.join(state_dir, 'cards_provenance.json')
    prov = json.load(open(prov_path, encoding='utf-8')) if os.path.isfile(prov_path) else {}
    for c in new:
        prov[str(c['conversation_id'])] = {
            'mode': rmeta.get('mode', 'unknown'), 'batch': args.batch,
            'digest_ratio': rmeta.get('digest_to_source_ratio'),
            'coverage': m.get('approx_coverage'),
            'applied_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        }
    tmp_p = prov_path + '.tmp'
    with open(tmp_p, 'w', encoding='utf-8') as f:
        json.dump(prov, f, ensure_ascii=False, indent=1)
    os.replace(tmp_p, prov_path)

    live_target = len([r for r in idx_rows if not r.get('skipped')])
    print(f'OK batch={args.batch} applied={len(new)} cards_total={len(merged_rows)} live_target={live_target} date_normalized={norm_fixed} warn_count={len(warns)} auto_fixed={json.dumps(auto_fixed, ensure_ascii=False)}')


if __name__ == '__main__':
    main()
