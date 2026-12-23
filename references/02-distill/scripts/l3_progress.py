# -*- coding: utf-8 -*-
"""L3 批次确定性进度与单步调度器（供任何主控 Agent 无记忆循环执行）。

用法（主控每轮只跑一条命令）：
  python -B -X utf8 l3_progress.py --root <项目根> --digest-dir <work_dir> --out-dir <work_dir> [--state-dir <目录>] [--limit 3] [--next]
  若某批反复失败需要临时跳过：加 --skip-batch 12（写入 <digest-dir>/progress_skip.json 并继续返回下一步）
  若后续要恢复已跳过批次：加 --unskip-batch 12

核心设计（不依赖任何手工进度文件或 Agent 记忆）：
- 批次是否已完成：唯一看 `<state-dir>/cards_provenance.json` 中该批所有会话 cid 是否已标记 `mode='full'`。
- 每一步只返回一个 JSON 到 stdout，主控按 `action` 执行即可：
  1) `action="merge"`：该批所有草稿文件已写好且行数正确 → 主控直接运行返回的 `merge_command`（严格一次跑一条合并命令，防并发写冲突）。
  2) `action="dispatch"`：还有草稿未写好（或已写文件行数不对需重写）→ 主控按 `tasks`（最多 --limit 个）并行/逐个派子 Agent 写指定 `output_file`。
     子 Agent 可能超时或静默失败：只要文件没写出来，下一轮 --next 会自动再次派发它，天然防丢。
  3) `action="done"`：除跳过批次外全部目标已完成 → 主控执行返回的 `finalize_commands` 重建精华和校验报告。
"""
import argparse
import json
import os
import sys


def _inspect_jsonl(path):
    """返回 (有效JSON行数, 每行的conversation_id列表)。任一解析失败返回 (-1, [])，调用方判为未就绪需重写。"""
    try:
        cids = []
        with open(path, encoding='utf-8-sig') as f:
            for l in f:
                if l.strip():
                    obj = json.loads(l)  # 确认每行合法 JSON，截断/损坏的文件判为未就绪以便重写
                    cids.append(str(obj.get('conversation_id', '')) if isinstance(obj, dict) else '')
        return len(cids), cids
    except Exception:
        return -1, []


def _load_skip_file(p):
    if os.path.isfile(p):
        try:
            data = json.load(open(p, encoding='utf-8'))
            return sorted({int(x) for x in data})
        except Exception:
            return []
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--digest-dir', default='', help='含 manifest.json 的切批目录，默认 <root>/04-状态/l3_digest')
    ap.add_argument('--out-dir', default='', help='草稿 .jsonl 所在目录（通常与 digest-dir 相同）')
    ap.add_argument('--state-dir', default='', help='cards_provenance.json 所在目录（与 l3_digest/l3_apply 保持一致）')
    ap.add_argument('--cards', default='', help='cards.jsonl 路径（透传给 l3_apply 合并命令，测试隔离时必带）')
    ap.add_argument('--limit', type=int, default=3, help='--next 模式下每次最多返回多少个待派发子任务（默认 3，控制并行度）')
    ap.add_argument('--next', action='store_true', help='只输出下一步动作（merge/dispatch/done）；不加则只输出总体进度摘要')
    ap.add_argument('--skip-batch', type=int, default=0, help='把指定批次号加入跳过清单（用于死结批次防死循环），跳过所有该批任务')
    ap.add_argument('--unskip-batch', type=int, default=0, help='从跳过清单移除指定批次号')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    state_dir = os.path.abspath(args.state_dir) if args.state_dir else os.path.join(root, '04-状态')
    ddir = os.path.abspath(args.digest_dir) if args.digest_dir else os.path.join(state_dir, 'l3_digest')
    odir = os.path.abspath(args.out_dir) if args.out_dir else ddir
    cards_path = os.path.abspath(args.cards) if args.cards else ''

    skip_p = os.path.join(ddir, 'progress_skip.json')
    skipped = _load_skip_file(skip_p)
    if args.skip_batch and args.skip_batch not in skipped:
        skipped.append(args.skip_batch)
        skipped.sort()
        json.dump(skipped, open(skip_p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    if args.unskip_batch and args.unskip_batch in skipped:
        skipped.remove(args.unskip_batch)
        json.dump(skipped, open(skip_p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    man_p = os.path.join(ddir, 'manifest.json')
    if not os.path.isfile(man_p):
        print(json.dumps({'action': 'error', 'error': f'找不到 manifest.json: {man_p}，请先运行 l3_digest.py 切批'}, ensure_ascii=False))
        sys.exit(1)
    man_raw = json.load(open(man_p, encoding='utf-8'))
    man = man_raw if isinstance(man_raw, list) else [man_raw]
    man.sort(key=lambda m: m['batch'])

    prov_p = os.path.join(state_dir, 'cards_provenance.json')
    prov = json.load(open(prov_p, encoding='utf-8')) if os.path.isfile(prov_p) else {}
    full_cids = {str(k) for k, v in prov.items() if isinstance(v, dict) and v.get('mode') == 'full'}

    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    apply_py = os.path.join(scripts_dir, 'l3_apply.py')

    def merge_cmd(b):
        c = [sys.executable, '-B', '-X', 'utf8', apply_py, '--root', root, '--batch', str(b),
             '--digest-dir', ddir, '--out-dir', odir]
        if args.state_dir:
            c += ['--state-dir', state_dir]
        if cards_path:
            c += ['--cards', cards_path]
        return '& ' + ' '.join(f'"{x}"' for x in c)

    def task_item(m, rel_in, rel_out, lines, cnt, ids, is_seg):
        in_p = os.path.join(ddir, rel_in)
        out_p = os.path.join(odir, rel_out)
        if os.path.isfile(out_p):
            n_ok, got_cids = _inspect_jsonl(out_p)
        else:
            n_ok, got_cids = -2, []
        need = 1 if is_seg else cnt
        # 不仅看行数，还核对草稿里的 conversation_id 集合是否与清单完全一致（防漏写/重复/写错会话导致 l3_apply exit 2 死循环）
        cid_ok = (n_ok == need and len(got_cids) == need and set(got_cids) == set(ids))
        ready = cid_ok
        reason = ''
        if not ready:
            if n_ok == -2:
                reason = '文件不存在（可能子Agent静默未落盘，直接重派）'
            elif n_ok != need:
                reason = '文件行数不符/JSON损坏，需重写覆盖'
            else:
                reason = '会话ID清单与预期不符（漏写/重复/写错会话），需重写覆盖'
        return {
            'batch': m['batch'],
            'kind': m['kind'],
            'is_segment': bool(is_seg),
            'cid': ids[0] if is_seg else '',
            'input_file': in_p,
            'output_file': out_p,
            'lines': lines,
            'expected_rows': need,
            'current_rows': n_ok if n_ok >= 0 else 0,
            'ready': ready,
            'reason': reason,
            'ids': ids,
            'count': cnt,
        }

    pending_batches = []
    done_count = 0
    for m in man:
        b = m['batch']
        ids = [str(x) for x in m['ids']]
        is_full = bool(ids) and all(cid in full_cids for cid in ids)
        if is_full and b not in skipped:
            done_count += 1
            continue
        # 收集该批的子任务并判断文件就绪情况
        if m.get('segments'):
            tasks = [task_item(m, s['file'], s['out_file'], s['lines'], 1, ids, True) for s in m['segments']]
        else:
            tasks = [task_item(m, m['file'], m['out_file'], m['lines'], m['count'], ids, False)]
        all_ready = all(t['ready'] for t in tasks)
        pending_batches.append({
            'batch': b, 'kind': m['kind'], 'skipped': b in skipped,
            'all_ready': all_ready, 'ids': ids, 'tasks': tasks,
        })

    active_pending = [p for p in pending_batches if not p['skipped']]
    summary = {
        'total_batches': len(man),
        'completed_batches': done_count,
        'pending_batches': len(active_pending),
        'skipped_batches': [p['batch'] for p in pending_batches if p['skipped']],
        'ready_to_merge_now': [p['batch'] for p in active_pending if p['all_ready']],
        'total_full_cids_in_provenance': len(full_cids),
    }

    if not args.next:
        print(json.dumps({'status': 'ok', 'summary': summary}, ensure_ascii=False))
        return

    # --next 决策：优先合并已就绪批次（合并必须串行） -> 否则派发未就绪草稿任务（最多 limit 个，可跨批并行） -> 否则 done
    for p in active_pending:
        if p['all_ready']:
            print(json.dumps({
                'action': 'merge',
                'batch': p['batch'],
                'merge_command': merge_cmd(p['batch']),
                'note': '本批草稿已全部就绪，请直接执行 merge_command（合并命令之间必须串行执行）',
                'summary': summary,
            }, ensure_ascii=False))
            return

    dispatch_tasks = []
    for p in active_pending:
        for t in p['tasks']:
            if not t['ready']:
                clean = {k: v for k, v in t.items() if k != 'ready'}
                dispatch_tasks.append(clean)
                if len(dispatch_tasks) >= max(1, args.limit):
                    break
        if len(dispatch_tasks) >= max(1, args.limit):
            break

    if dispatch_tasks:
        for t in dispatch_tasks:
            os.makedirs(os.path.dirname(t['output_file']), exist_ok=True)
        print(json.dumps({
            'action': 'dispatch',
            'tasks': dispatch_tasks,
            'prompt_file': os.path.join(ddir, '抽取指令.md'),
            'note': '请派独立子 Agent 按抽取指令.md 精读 input_file 并写到 output_file（读完 END_TASK 标记为止）。子Agent若失败未写文件，下一轮会自动重派，不要人工手工改 jsonl 凑数。',
            'summary': summary,
        }, ensure_ascii=False))
        return

    # 所有非跳过批次均已完成
    l4_py = os.path.join(scripts_dir, 'l4_build.py')
    l5_py = os.path.join(scripts_dir, 'l5_check.py')
    fin = [
        f'& "{sys.executable}" -B -X utf8 "{l4_py}" --root "{root}"' + (f' --cards "{cards_path}" --out-ess "{os.path.join(state_dir, "test_l4_out")}"' if cards_path else ''),
        f'& "{sys.executable}" -B -X utf8 "{l5_py}" --root "{root}"' + (f' --out "{os.path.join(state_dir, "校验报告_test.md")}"' if args.state_dir else ''),
    ]
    print(json.dumps({
        'action': 'done',
        'skipped_batches': summary['skipped_batches'],
        'finalize_commands': fin,
        'note': '所有非跳过批次已合并完成。请依次执行 finalize_commands 收尾；若有 skipped_batches 请在汇报中如实告知用户。',
        'summary': summary,
    }, ensure_ascii=False))


if __name__ == '__main__':
    main()
