# -*- coding: utf-8 -*-
"""统一台账构建器（替代旧 build_ledger.py / build_ledger2.py / finish.py / finish2.py 双批分叉）。

输出 SSOT（仅一份）：
- `<root>/05-知识卡片/work/ledger/candidates.jsonl`
- `<root>/05-知识卡片/work/ledger/candidates-report.md`（初版统计，最终 PASS/FAIL 由 ledger_check.py 写定）

核心真实性约束：
- 只解析当前非 `.v1` 主题 `.md`，source_note 永远指向当前文件；source_key 为内容哈希（不用行号 n）。
- evidence 来自对本地快照的真实字面片段检索，绝不写无依据的“已回读核对”。
- fact_level 先查 U 再查 T；decision=deferred 时保留其真实 T 或 U 等级，不再一律硬改 T。
- reason 对所有去向（含 created/merged/reference/excluded）都必须非空且说明具体原因。
- 项目特定的人工核对映射来自外部 JSON（默认 `<root>/05-知识卡片/work/ledger_rules.json`），不写死在通用脚本里。
"""
import argparse
import collections
import hashlib
import json
import os
import re

CAND_SECS = [('## 结论与知识', '结论'), ('## 决策与踩坑', '决策')]

# 泛词（如“用户/我的/我在/章鱼Pi”）已剔除，避免把一般经验误判为项目内部事务
PROJECT_KW = ['本会话', '本批', '这批', '待拍板', '拍板结果', '工作区文件', '派单', '上一条回复',
              '我们的对话', '刚才那个', 'AGENTS.md 第', 'l3_out', 'l3_digest', 'build_ledger', 'batch-0', 'mkjson']
T_KW = ['最新', '目前', '现价', '价格', '报价', '多少钱', '额度', '免费', '限时', '2024', '2025', '2026',
        '版本号', '会员价', '额度限制', '已下线', '刚发布', '昨日', '今天', '本周', '本月', '报销比例', '医保政策', '新政策']
U_KW = ['我觉得', '个人认为', '听说', '网传', '爆料', '疑似', '据说', '体感', '偏方', '未证实', '未经证实', '有人说', '传闻', '主观感受']
C_KW = ['条件', '仅限', '需要安装', '开启', '关闭', '勾选', '参数', '路径', '配置项', '快捷键', 'Windows',
        'PowerShell', 'Chrome', 'Edge', 'Obsidian', 'Python', 'Node', 'Junction']
ASSET_KW = ['直接复制', '模板：', '完整提示词', '脚本路径', '书单：', '可复制']
FORBIDDEN_EVIDENCE = '已回读来源会话核对'


def norm_text(s):
    return re.sub(r'[\s，。！？、：；（）「」【】“”"\'`·—…\-*_]+', '', s)


def fact_level(text):
    """先 U 后 T 再 C 最后 S；deferred 也走本函数，不强制改 T。"""
    if any(k in text for k in U_KW):
        return 'U'
    if any(k in text for k in T_KW):
        return 'T'
    if any(k in text for k in C_KW):
        return 'C'
    return 'S'


def load_cards_js(data_js):
    txt = open(data_js, encoding='utf-8').read()
    arr = json.loads(txt[txt.index('['):txt.rindex(']') + 1])
    return arr


def rel_ess_prefix(ess_dir, root):
    ess_abs, root_abs = os.path.abspath(ess_dir), os.path.abspath(root)
    try:
        return os.path.relpath(ess_abs, root_abs).replace(os.sep, '/')
    except ValueError:
        return ess_abs.replace(os.sep, '/')


def collect_note_items(ess_dir, rel_prefix='03-精华'):
    """解析当前非 v1 主题笔记，产出确定性候选列表（供 build 与 check 共用，保证 SSOT 一致）。"""
    items = []
    theme_dir = os.path.join(ess_dir, '主题')
    rel_prefix = rel_prefix.rstrip('/')
    for fn in sorted(os.listdir(theme_dir)):
        if not fn.endswith('.md') or '.v1' in fn:
            continue
        theme = fn[:-3]
        rel = f'{rel_prefix}/主题/{fn}'
        lines = open(os.path.join(theme_dir, fn), encoding='utf-8').read().splitlines()
        sec = None
        for ln in lines:
            if ln.startswith('## '):
                sec = None
                for head, sname in CAND_SECS:
                    if ln.strip().startswith(head):
                        sec = sname
            if sec is None or not ln.startswith('- '):
                continue
            body = ln[2:].strip()
            if body.startswith('（') or body.startswith('('):
                continue
            cids = re.findall(r'\[(\d+)\]\([^)]*02-原始快照/[^)]*\)', body)
            dm = re.search(r'（(\d{4}-\d{2}-\d{2})，', body) or re.search(r'(\d{4}-\d{2}-\d{2})', body)
            date = dm.group(1) if dm else ''
            clean_body = re.sub(r'（\d{4}-\d{2}-\d{2}，[^）]*）\s*$', '', body).strip()
            cid = cids[0] if cids else ''
            digest = hashlib.sha1((cid + '|' + norm_text(clean_body)).encode('utf-8')).hexdigest()[:12]
            items.append({
                'source_key': f'{theme}#{sec}#{digest}',
                'theme': theme, 'sec': sec, 'source_note': rel, 'text': clean_body,
                'date': date, 'cid': cid, 'all_cids': cids or [cid],
            })
    # 同 key 若出现多次（理论上 L4 已去重），按出现次序加稳定后缀 #2/#3，check 复用本函数亦一致
    cnt = collections.Counter()
    for it in items:
        base = it['source_key']
        cnt[base] += 1
        if cnt[base] > 1:
            it['source_key'] = f"{base}#{cnt[base]}"
    return items


class SnapshotEvidence:
    def __init__(self, root):
        self.snap_dir = os.path.join(root, '02-原始快照')
        self.cache = {}
        self.norm_fn = norm_text

    def check(self, cid, text):
        """返回 (hit_ratio, matched_seqs, snapshot_exists)。检索真实快照文本，绝不编造结论。"""
        if not cid:
            return 0.0, [], False
        fp = os.path.join(self.snap_dir, cid + '.json')
        exists = os.path.isfile(fp)
        if cid not in self.cache:
            if not exists:
                self.cache[cid] = ('', [])
            else:
                import glob as _g
                import sys as _s
                _s.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from snapshot_io import load_msgs
                msgs = load_msgs(cid, self.snap_dir, clean=False)
                s_norm = self.norm_fn('\n'.join(m['text'] for m in msgs))
                self.cache[cid] = (s_norm, [(m['seq'], self.norm_fn(m['text'])) for m in msgs])
        s_norm, m_norms = self.cache[cid]
        t = self.norm_fn(text)
        if not t or not s_norm:
            return 0.0, [], exists
        w = 10
        if len(t) <= w:
            windows = [t]
        else:
            n = min(30, max(5, len(t) // max(1, w // 2)))
            windows = []
            for i in range(n):
                pos = int(i * (len(t) - w) / max(1, n - 1))
                windows.append(t[pos:pos + w])
        hits = sum(1 for x in set(windows) if x in s_norm)
        ratio = hits / max(1, len(set(windows)))
        matched = []
        for x in windows[:4]:
            for seq, mt in m_norms:
                if seq is not None and x in mt and seq not in matched:
                    matched.append(seq)
                    break
        return ratio, sorted(matched)[:3], exists


def build_evidence_string(it, snap_check, card_id, curated_origin, decision):
    ratio, seqs, exists = snap_check
    base = f"{it['source_note']}#{it['sec']}；已用脚本检索本地快照（{it['cid']}）：10字片段命中率 {ratio:.0%}"
    if seqs:
        base += f"，命中消息序号 seq={','.join(str(s) for s in seqs)}"
    else:
        base += '（属概括改写表述，未冒充逐字原文核对）'
    if not exists:
        base += '；[警告：未找到该 cid 主快照文件]'
    if curated_origin:
        base += f"；卡片关联依据：项目 curated 映射（{curated_origin}）"
    return base


def decide_item(it, matched_card, card_obj):
    txt = it['text']
    nt = norm_text(txt)
    if matched_card:
        dec = 'created'  # 外层根据卡片是否已分配 created 再改成 merged
        lvl = fact_level(txt)
        reason = f"与已有卡片《{card_obj['title']}》核心内容对应（经项目 curated 映射规则匹配），关联到 {matched_card}"
        return dec, lvl, '', reason
    if len(nt) < 16:
        return 'excluded', fact_level(txt), '', '内容过短（归一化后不足16字），只是短碎片，缺乏独立复用价值'
    if any(k in txt for k in U_KW):
        hit = next(k for k in U_KW if k in txt)
        return 'deferred', 'U', '含传闻/个人未证实表述，需独立证据或原文语境核实', f'分级为 U（未证实/主观经验，触发词“{hit}”），不能直接写成确定知识'
    if any(k in txt for k in T_KW):
        hit = next(k for k in T_KW if k in txt)
        return 'deferred', 'T', '含时效性信息（价格/政策/版本/额度/时点），复用前需按当前日期重新核验', f'分级为 T（时效性事实，触发词“{hit}”），非固定不变结论'
    if any(k in txt for k in PROJECT_KW):
        hit = next(k for k in PROJECT_KW if k in txt)
        return 'reference', fact_level(txt), '', f'特定项目/批次内部事务记录（触发词“{hit}”），不具备跨项目普适性，留作参考'
    if any(k in txt for k in ASSET_KW):
        hit = next(k for k in ASSET_KW if k in txt)
        return 'reference', fact_level(txt), '', f'可直接取用的模板/脚本/资源类参考（触发词“{hit}”），归入参考便于检索'
    lvl = fact_level(txt)
    return 'reference', lvl, '', f'通用经验或参考信息（分级 {lvl}），暂无对应的 curated 卡片映射且不必另立新卡，归入参考'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--rules', default='', help='项目 curated 映射 JSON（默认 <root>/05-知识卡片/work/ledger_rules.json）')
    ap.add_argument('--ledger-dir', default='', help='默认 <root>/05-知识卡片/work/ledger')
    ap.add_argument('--ess-dir', default='', help='精华目录（默认 <root>/03-精华），测试可指向临时目录')
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    ess = args.ess_dir or os.path.join(root, '03-精华')
    rel_prefix = rel_ess_prefix(ess, root)
    card_dir = os.path.join(root, '05-知识卡片')
    ldir = args.ledger_dir or os.path.join(card_dir, 'work', 'ledger')
    os.makedirs(ldir, exist_ok=True)
    rules_p = args.rules or os.path.join(card_dir, 'work', 'ledger_rules.json')
    rules_cfg = json.load(open(rules_p, encoding='utf-8')) if os.path.isfile(rules_p) else {'rules': []}
    rules = rules_cfg.get('rules', [])

    cards = load_cards_js(os.path.join(card_dir, 'data.js'))
    card_map = {c['id']: c for c in cards}
    rules_by_cid = collections.defaultdict(list)
    stale_rules = 0
    for r in rules:
        if r.get('card_id') not in card_map:
            stale_rules += 1
            continue
        rules_by_cid[str(r.get('cid', ''))].append(r)

    items = collect_note_items(ess, rel_prefix)
    sn = SnapshotEvidence(root)

    # 逐候选匹配 curated 规则；同一候选最多挂一张卡（按规则顺序稳定优先）
    assigned_card = {}
    for i, it in enumerate(items):
        chosen = None
        tl = it['text'].lower()
        for cid in it['all_cids']:
            for r in rules_by_cid.get(str(cid), []):
                kws = [k.lower() for k in r.get('keywords', []) if k]
                if not kws or any(k in tl for k in kws):
                    chosen = r
                    break
            if chosen:
                break
        assigned_card[i] = chosen

    # 每张卡：第一个匹配候选为 created，其余为 merged（按日期倒序优先让较新/较完整者作 created）
    grouped_idx = collections.defaultdict(list)
    for i, r in assigned_card.items():
        if r:
            grouped_idx[r['card_id']].append(i)
    decision_override = {}
    for card_id, idxs in grouped_idx.items():
        idxs_sorted = sorted(idxs, key=lambda i: (items[i].get('date') or ''), reverse=True)
        for k, i in enumerate(idxs_sorted):
            decision_override[i] = 'created' if k == 0 else 'merged'

    rows = []
    for i, it in enumerate(items):
        cr = assigned_card[i]
        card_id, origin = '', ''
        if cr:
            card_id, origin = cr['card_id'], cr.get('origin', 'curated')
            card_obj = card_map[card_id]
            dec, lvl, missing, reason = decide_item(it, card_id, card_obj)
            dec = decision_override[i]
        else:
            dec, lvl, missing, reason = decide_item(it, '', None)

        ev = build_evidence_string(it, sn.check(it['cid'], it['text']), card_id, origin, dec)
        fp_src = norm_text(it['text'])
        fp = hashlib.sha1(fp_src.encode('utf-8')).hexdigest()[:12]
        note_on_disk = os.path.join(root, it['source_note'])
        status = 'published' if dec in ('created', 'merged') else ('blocked' if not it['cid'] or not os.path.isfile(note_on_disk) else 'verified')
        rows.append({
            'id': f'cand-{i + 1:04d}',
            'source_key': it['source_key'],
            'source_note': it['source_note'],
            'source_snapshot': f"02-原始快照/{it['cid']}.json" if it['cid'] else '',
            'date': it['date'],
            'conversation_id': it['cid'],
            'text': it['text'],
            'knowledge_fingerprint': fp,
            'decision': dec,
            'card_id': card_id,
            'fact_level': lvl,
            'missing': missing,
            'evidence': ev,
            'reason': reason,
            'status': status,
            'theme': it['theme'],
            'sec': it['sec'],
        })

    out_jsonl = os.path.join(ldir, 'candidates.jsonl')
    with open(out_jsonl, 'w', encoding='utf-8', newline='\n') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')

    dc = collections.Counter(r['decision'] for r in rows)
    linked_cards = len({r['card_id'] for r in rows if r['card_id']})
    uncovered_cards = sorted(set(card_map.keys()) - {r['card_id'] for r in rows if r['card_id']})
    L = [
        '# 候选台账构建报告（初算）', '',
        f'> 由 ledger_build.py 生成；最终 PASS/FAIL 请运行 ledger_check.py（报告文件：candidates-report.md）。', '',
        f'- 当前非 v1 主题笔记候选条目：**{len(rows)}**（结论 {sum(1 for r in rows if r["sec"] == "结论")} / 决策 {sum(1 for r in rows if r["sec"] == "决策")}）。',
        f'- 五类去向：created={dc["created"]}、merged={dc["merged"]}、reference={dc["reference"]}、deferred={dc["deferred"]}、excluded={dc["excluded"]}（合计 {sum(dc.values())}）。',
        f'- 事实分级：' + '、'.join(f'{k}={v}' for k, v in sorted(collections.Counter(r['fact_level'] for r in rows).items())) + '。',
        f'- 被关联到的现有卡片：{linked_cards} / {len(card_map)} 张。curated 规则失效 card_id 数：{stale_rules}。',
        f'- 未被 curated 规则直接关联的现有卡片（{len(uncovered_cards)}）：{"、".join(uncovered_cards) if uncovered_cards else "无"}。这些卡片的原文来源仍可由 `data.js` 的 `note`/`snapshot` 字段回查，不伪造 created/merged 记录。',
        '- 所有 evidence 均由脚本检索本地快照得出；`reason` 全部非空。', '',
    ]
    open(os.path.join(ldir, 'candidates-build-summary.md'), 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')
    print(f'ledger_build: rows={len(rows)} decisions={dict(dc)} linked_cards={linked_cards}/{len(card_map)} stale_rules={stale_rules} -> {out_jsonl}')


if __name__ == '__main__':
    main()
