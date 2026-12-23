# -*- coding: utf-8 -*-
"""从豆包 Agent 轨迹中抽取 im_* 工具返回的 JSON payload（含转存文件与嵌套信封）。

为什么用 Python 做这一步：
1. PowerShell 全机扫 trajectory.jsonl（近百 MB）一遍要 6~7 秒，轮询极慢；Python 只做子串预筛，2 秒级完成全量、毫秒级完成近期文件。
2. 大响应（约 >7.7 万字符）会被框架转存到 system/tool-results/*.txt，轨迹里只剩 <persisted-output> 提示。
   本脚本自动识别 "Full output saved to: <path>" 并读取转存文件，不再漏收大批次。

设计约束：
- 不使用跨进程共享偏移（避免并发流互相吃掉偏移）。save_* 通过 --recent-minutes 限定最近修改的轨迹文件实现提速，天然幂等。
- 同时兼容 arguments 为 dict 或 JSON 字符串、直连工具名或 execute_defer_tool 包装、content 为字符串/数组/嵌套 JSON。
"""
import argparse
import json
import os
import re
import sys

SPILL_RE = re.compile(r'Full output saved to:\s*([^\r\n]+?\.txt)')


def default_traj_root():
    lad = os.environ.get('LOCALAPPDATA')
    if lad:
        return os.path.join(lad, 'Doubao', 'User Data', 'Default', '.doubao', 'agent_mode', 'workspace', '.sessions')
    return ''


def unwrap_payload(raw, depth=0, tool_key=None):
    """递归解开工具返回信封，返回含 turns 或 conversations 的 dict；找不到返回 None。"""
    if depth > 8 or raw is None:
        return None
    if isinstance(raw, list):
        for item in raw:
            r = unwrap_payload(item, depth + 1, tool_key)
            if r is not None:
                return r
        return None
    if isinstance(raw, dict):
        if isinstance(raw.get('turns'), list) or isinstance(raw.get('conversations'), list):
            return raw
        for k in ('text', 'content', 'data', 'result'):
            if k in raw:
                r = unwrap_payload(raw[k], depth + 1, tool_key)
                if r is not None:
                    return r
        return None
    if not isinstance(raw, str):
        return None
    t = raw.strip()
    if not t:
        return None
    m = SPILL_RE.search(t)
    if m:
        p = m.group(1).strip().strip('"')
        if os.path.isfile(p):
            try:
                txt = open(p, encoding='utf-8', errors='replace').read()
                r = unwrap_payload(txt, depth + 1, tool_key)
                if r is not None:
                    return r
            except OSError:
                pass
    if t[0] in '{[' and ('"turns"' in t or '"conversations"' in t or '"content"' in t or '"text"' in t):
        try:
            j = json.loads(t)
        except Exception:
            # 有时 text 被截断或多段拼接，尝试首个完整 JSON 对象
            return None
        return unwrap_payload(j, depth + 1, tool_key)
    return None


def extract_calls_from_file(path, tool_name, want_cids=None, min_line_len=60):
    """单遍扫描一个 trajectory.jsonl，返回按调用顺序排列的 payload 列表。"""
    calls = {}   # tool_call_id -> tool_name
    results = []
    tool_hint = tool_name if tool_name else 'im_'
    try:
        fh = open(path, encoding='utf-8', errors='replace')
    except OSError:
        return results
    with fh:
        for line in fh:
            if len(line) < min_line_len:
                continue
            # 快速子串预筛，避免解析无关大 JSON
            if '"role":"assistant"' in line or '"role": "assistant"' in line:
                if tool_hint not in line:
                    continue
            elif '"role":"tool"' in line or '"role": "tool"' in line:
                if not calls or ('schema_version' not in line and 'persisted-output' not in line):
                    continue
            else:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            role = o.get('role')
            if role == 'assistant':
                for tc in (o.get('tool_calls') or []):
                    fn = (tc or {}).get('function') or {}
                    args = fn.get('arguments') or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    if not isinstance(args, dict):
                        args = {}
                    nm = fn.get('name')
                    if nm == 'execute_defer_tool':
                        nm = args.get('toolName')
                    if nm and (nm == tool_name if tool_name else str(nm).startswith('im_')):
                        params = args.get('params') if isinstance(args.get('params'), dict) else args
                        calls[tc.get('id')] = (nm, params or {})
            elif role == 'tool':
                cid_key = o.get('tool_call_id')
                if cid_key not in calls:
                    continue
                nm, params = calls.pop(cid_key)
                if want_cids:
                    req_cid = str(params.get('conversation_id') or '')
                    # 先用参数里的 conversation_id 过滤，比解析整个大 JSON 快得多
                    if req_cid and req_cid not in want_cids:
                        continue
                data = unwrap_payload(o.get('content'))
                if data is None:
                    continue
                if data.get('turns') is not None and want_cids:
                    got_cid = str((data.get('conversation') or {}).get('id') or '')
                    if got_cid and got_cid not in want_cids:
                        continue
                results.append({'tool': nm, 'params': params, 'data': data, 'traj': path})
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tool', default='im_get_conversation_messages', help='工具名；传 all-im 表示全部 im_ 开头工具')
    ap.add_argument('--cids', default='', help='逗号分隔的 conversation_id 过滤（仅对含 conversation_id 参数的请求生效）')
    ap.add_argument('--traj-root', default='', help='.sessions 根目录')
    ap.add_argument('--traj-file', default='', help='指定单个 trajectory.jsonl（优先于 --traj-root）')
    ap.add_argument('--recent-minutes', type=float, default=0, help='只扫最近 N 分钟内修改过的 trajectory 文件；0 表示全部')
    args = ap.parse_args()

    want_cids = {x.strip() for x in args.cids.split(',') if x.strip()}
    tool_name = None if args.tool in ('', 'all-im', 'all') else args.tool

    files = []
    if args.traj_file:
        if os.path.isfile(args.traj_file):
            files = [args.traj_file]
    else:
        root = args.traj_root or default_traj_root()
        if not root or not os.path.isdir(root):
            print(json.dumps({'error': f'traj root not found: {root}'}))
            sys.exit(2)
        import time
        cutoff = (time.time() - args.recent_minutes * 60) if args.recent_minutes and args.recent_minutes > 0 else None
        for dirpath, _, filenames in os.walk(root):
            if 'trajectory.jsonl' not in filenames:
                continue
            fp = os.path.join(dirpath, 'trajectory.jsonl')
            try:
                if cutoff is not None and os.path.getmtime(fp) < cutoff:
                    continue
            except OSError:
                continue
            files.append(fp)
        files.sort()

    total = 0
    for fp in files:
        for item in extract_calls_from_file(fp, tool_name, want_cids or None):
            # 每行一条紧凑 JSON，方便 PowerShell 逐行 ConvertFrom-Json 不爆内存
            sys.stdout.write(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n')
            total += 1
    sys.stderr.write(f'trace_reader: files={len(files)} matched={total}\n')


if __name__ == '__main__':
    main()
