# -*- coding: utf-8 -*-
"""快照读取公共模块：保证 load_msgs 的消息数量、顺序与索引位置不变（资产 ref 的 i 依赖它）。

索引不变性说明：
- 文件顺序固定为 `<cid>.json` 在前，随后 `<cid>__*.json` 按文件名字典序。
- 同一 turn_id 后读的文件覆盖先读的；再按 turns[].sequence 升序排列。
- 只遍历 `item.type == 'message'` 且原始 text strip 后非空的条目。
- clean_text 只做 JSON entities 包装替换，从不删条目，因此 clean=True/False 的列表长度与顺序完全一致。
"""
import glob
import json
import os
import re


def list_snap_files(snap_dir, cid):
    main = os.path.join(snap_dir, cid + '.json')
    files = ([main] if os.path.isfile(main) else []) + sorted(glob.glob(os.path.join(snap_dir, cid + '__*.json')))
    return files


def clean_text(t):
    """客户端上传图片/文件时用户消息是 {"entities":[...],"text":"..."}，抽掉 URL 噪声只留正文。"""
    if t and '"entities"' in t[:300]:
        try:
            j = json.loads(t)
            if isinstance(j, dict) and 'entities' in j:
                n = len(j.get('entities') or [])
                return f'[附{n}个图片/文件] ' + (j.get('text') or '')
        except Exception:
            m = re.search(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"', t)
            if m:
                return '[附图] ' + m.group(1)
    return t


def load_turns(cid, snap_dir):
    turns = {}
    meta = None
    for f in list_snap_files(snap_dir, cid):
        try:
            s = json.load(open(f, encoding='utf-8'))
        except Exception:
            continue
        if meta is None:
            meta = s.get('conversation', {}) or {}
        for t in s.get('turns') or []:
            if t.get('turn_id') is not None:
                turns[t['turn_id']] = t
    ordered = sorted(turns.values(), key=lambda x: x.get('sequence', 0))
    return meta or {}, ordered


def load_msgs(cid, snap_dir, clean=True):
    """返回 [{'role','text','trunc','seq','created_at','item_id'}]，索引位置跨清洗稳定。"""
    _, turns = load_turns(cid, snap_dir)
    msgs = []
    for t in turns:
        for it in t.get('items') or []:
            if it.get('type') != 'message':
                continue
            txt = ''.join(c.get('text', '') for c in (it.get('content') or []) if c.get('type') == 'text').strip()
            if txt:
                msgs.append({
                    'role': it.get('role'),
                    'text': clean_text(txt) if clean else txt,
                    'trunc': bool(it.get('truncated')),
                    'seq': t.get('sequence'),
                    'created_at': it.get('created_at') or t.get('started_at') or '',
                    'item_id': it.get('item_id') or '',
                })
    return msgs


def load_index_rows(root):
    p = os.path.join(root, '01-索引', 'conversations.jsonl')
    if not os.path.isfile(p):
        return []
    return [json.loads(l) for l in open(p, encoding='utf-8') if l.strip()]


def clip_head_tail(s, cap):
    s = s.replace('\r', '')
    if len(s) <= cap:
        return s, 0
    a = int(cap * 0.72)
    b = max(0, cap - a)
    omitted = len(s) - a - b
    return s[:a] + f'…[中段省略{omitted}字]…' + s[-b:], omitted


def blocks(txt):
    out = []
    for m in re.finditer(r'```([^\n`]*)\n(.*?)```', txt, re.S):
        body = m.group(2).strip()
        if len(body) < 120:
            continue
        lang = m.group(1).strip() or '-'
        fl = next((l.strip() for l in body.splitlines() if l.strip()), '')[:46]
        out.append((lang, len(body), fl))
    return out
