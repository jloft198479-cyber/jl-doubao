# -*- coding: utf-8 -*-
"""站点卡片与页面校验公共库（供 validate_site.py 调用，也可单独 CLI 运行）。"""
import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys

REQUIRED = ['id', 'number', 'title', 'category', 'categoryShort', 'tags', 'minutes', 'difficulty', 'summary',
            'question', 'takeaway', 'explanation', 'flow', 'exampleLabel', 'exampleBefore', 'exampleAfter',
            'pitfalls', 'memory', 'quiz', 'related', 'note', 'snapshot', 'sourceDate']
REQ_IDS = ['learningStatus', 'favoriteButton', 'reviewButton', 'masterButton', 'quizFeedback',
           'retryQuiz', 'recallToggle', 'recallAnswer', 'memoryText', 'exampleText']
INDEX_IDS = ['cardGrid', 'searchInput', 'categorySelect', 'emptyState', 'clearSearch', 'totalCards',
             'totalTopics', 'resultCount', 'masteredCount', 'reviewCount']


def load_cards(data_js):
    txt = open(data_js, encoding='utf-8').read()
    return json.loads(txt[txt.index('['):txt.rindex(']') + 1])


def check_js_syntax(site_dir):
    errs = []
    for f in ('data.js', 'app.js'):
        p = os.path.join(site_dir, f)
        if not os.path.isfile(p):
            errs.append(f'缺少文件: {f}')
            continue
        r = subprocess.run(['node', '--check', p], capture_output=True, text=True)
        if r.returncode != 0:
            errs.append(f'{f} JS 语法错误: {r.stderr[:200]}')
    return errs


def validate_data(cards, site_dir, check_balance=True):
    errs = []
    ids = [c.get('id') for c in cards]
    nums = [c.get('number') for c in cards]
    if len(ids) != len(set(ids)):
        errs.append('卡片 id 重复')
    if len(nums) != len(set(nums)):
        errs.append('卡片 number 重复')
    idmap = {c['id']: c for c in cards if 'id' in c}

    for c in cards:
        cid = c.get('id', '?')
        for k in REQUIRED:
            if k == 'related':
                if not (k in c and isinstance(c[k], list)):
                    errs.append(f'{cid} 缺 related 或非数组')
            elif k not in c or c[k] in ('', None, []):
                errs.append(f'{cid} 缺必填字段 {k}')
        if not isinstance(c.get('id'), str) or not re.fullmatch(r'[a-z0-9-]+', c['id']):
            errs.append(f'{cid} id 格式不符 ^[a-z0-9-]+$')
        if len(c.get('explanation') or []) != 3:
            errs.append(f'{cid} explanation 不是 3 层')
        if len(c.get('flow') or []) not in (4, 5):
            errs.append(f'{cid} flow 不是 4 或 5 步')
        if len(c.get('pitfalls') or []) != 3:
            errs.append(f'{cid} pitfalls 不是 3 条')
        q = c.get('quiz') or {}
        opts = q.get('options') or []
        if not (len(opts) == 3 and isinstance(q.get('answer'), int) and 0 <= q['answer'] < 3):
            errs.append(f'{cid} quiz options 或 answer 非法')
        else:
            if len(set(opts)) != 3:
                errs.append(f'{cid} quiz 选项重复')
            for o in opts:
                if re.match(r'^\s*[ABC][.、]\s*', str(o)):
                    errs.append(f'{cid} 选项自带字母前缀（不利于均衡轮换）: {o[:20]}')
            if re.search(r'(答案(?:是|为)?|选|应选|选(?:择|项)?为?)\s*[ABC](?![A-Za-z0-9])', str(q.get('explanation', ''))):
                errs.append(f'{cid} 解析中含字母选项指代（A/B/C），均衡轮换后会失效')
        if c.get('difficulty') not in ('入门', '进阶'):
            errs.append(f'{cid} difficulty 非法')
        if not (1 <= len(c.get('tags') or []) <= 4):
            errs.append(f'{cid} tags 数量须 1–4')
        rel = c.get('related') or []
        if len(rel) > 3:
            errs.append(f'{cid} related 超过上限 3 个')
        for r in rel:
            if r not in idmap:
                errs.append(f'{cid} related 指向不存在卡片 {r}')
            elif c['id'] not in idmap[r].get('related', []):
                errs.append(f'{cid} 与 {r} 关联不对称')
            if r == cid:
                errs.append(f'{cid} related 自链')
        for key in ('note', 'snapshot'):
            p = str(c.get(key) or '')
            if '.v1' in p:
                errs.append(f"{cid} {key} 仍指向历史 .v1 文件: {p}")
            full = os.path.normpath(os.path.join(site_dir, 'cards', p))
            if not os.path.isfile(full):
                errs.append(f'{cid} {key} 文件不存在: {p}')
        alltxt = json.dumps(c, ensure_ascii=False)
        if re.search(r'<(em|i|script)\b', alltxt, re.I):
            errs.append(f'{cid} 含禁止标签 em/i/script')
        if 'http://' in alltxt or 'https://' in alltxt:
            errs.append(f'{cid} 含外部 http(s) 链接（要求离线可用）')

    if check_balance and len(cards) >= 9:
        cnt = collections.Counter(c['quiz']['answer'] for c in cards if 'quiz' in c and isinstance(c['quiz'].get('answer'), int))
        n = len(cards)
        for pos in (0, 1, 2):
            share = cnt.get(pos, 0) / n
            if share > 0.40:
                errs.append(f'quiz 答案位置偏好失衡：answer={pos} 占 {cnt.get(pos,0)}/{n} ({share:.0%})，超过 40% 上限；请运行 balance_quiz.py --apply')
    return errs


def validate_static_site(site_dir, check_balance=True):
    errs = []
    info = []
    site_dir = os.path.abspath(site_dir)
    for e in check_js_syntax(site_dir):
        errs.append(e)
    data_js = os.path.join(site_dir, 'data.js')
    if not os.path.isfile(data_js):
        return ['data.js 不存在'], []
    try:
        cards = load_cards(data_js)
    except Exception as e:
        return [f'data.js 解析失败: {e}'], []
    errs.extend(validate_data(cards, site_dir, check_balance=check_balance))
    info.append(f'cards={len(cards)}')
    cnt = collections.Counter(c['quiz']['answer'] for c in cards)
    longest = sum(1 for c in cards if len(c['quiz']['options'][c['quiz']['answer']]) == max(len(o) for o in c['quiz']['options']) and
                  sum(1 for o in c['quiz']['options'] if len(o) == len(c['quiz']['options'][c['quiz']['answer']])) == 1)
    info.append(f'quiz answer 分布 0/1/2 = {cnt.get(0,0)}/{cnt.get(1,0)}/{cnt.get(2,0)}；正确项唯一最长 {longest}/{len(cards)}（长度偏差需写作层面逐步优化，不由轮换解决）')

    htmls = sorted(glob.glob(os.path.join(site_dir, 'cards', '*.html')))
    ids = [c['id'] for c in cards]
    if len(htmls) != len(cards):
        errs.append(f'详情页数量 {len(htmls)} != 卡片数 {len(cards)}（可能存在孤儿页或缺页）')
    if {os.path.basename(h)[:-5] for h in htmls} != set(ids):
        errs.append('详情页文件名集合与 data.js 的 id 集合不一致')

    bad_pages = []
    for h in htmls:
        s = open(h, encoding='utf-8').read()
        cid = os.path.basename(h)[:-5]
        doom = re.findall(r'\bid="([^"]+)"', s)
        if len(doom) != len(set(doom)):
            bad_pages.append((cid, '重复 DOM id', [x for x, k in collections.Counter(doom).items() if k > 1]))
        for rid in REQ_IDS:
            if rid not in doom:
                bad_pages.append((cid, '缺少必需 DOM id ' + rid))
        if f'data-card-id="{cid}"' not in s:
            bad_pages.append((cid, 'data-card-id 与文件名不符'))
        if '<link rel="stylesheet" href="../style.css">' not in s:
            bad_pages.append((cid, '样式表引用不符'))
        if '../data.js' not in s or '../app.js' not in s:
            bad_pages.append((cid, '缺少 data.js / app.js 引用'))
        for href in re.findall(r'href="([^"]+)"', s):
            if href.startswith('#'):
                continue
            if href.startswith('http'):
                bad_pages.append((cid, '外部链接', href))
                continue
            tgt = os.path.normpath(os.path.join(os.path.dirname(h), href))
            if not os.path.exists(tgt):
                bad_pages.append((cid, 'href 链接失效', href))
        if re.search(r'font-style\s*:\s*(?:italic|oblique)', s) or re.search(r'<(?:em|i)\b', s, re.I):
            bad_pages.append((cid, '页面含斜体样式或斜体标签', ''))
    if bad_pages:
        errs.append(f'详情页问题（前6条）: {bad_pages[:6]}')

    ix_p = os.path.join(site_dir, 'index.html')
    if not os.path.isfile(ix_p):
        errs.append('index.html 不存在')
    else:
        ix = open(ix_p, encoding='utf-8').read()
        if f'<strong id="totalCards">{len(cards)}</strong>' not in ix:
            errs.append('index totalCards 未与 data.js 同步')
        if f'<span class="count">{len(cards)}</span>' not in ix:
            errs.append('index all 分类 count 未同步')
        if f'显示 {len(cards)} / {len(cards)} 张卡片' not in ix:
            errs.append('index resultCount 未同步')
        m2 = re.search(r'(<span id="masteredCount">)\d+(</span> / )(\d+)', ix)
        if not m2 or int(m2.group(3)) != len(cards):
            errs.append('index mastered 分母未与卡片数同步')
        ids_in_ix = set(re.findall(r'\bid="([^"]+)"', ix))
        for rid in INDEX_IDS:
            if rid not in ids_in_ix:
                errs.append(f'index.html 缺少 app.js 依赖的 DOM id: {rid}')
        for attr in ('data-status="all"', 'data-status="favorites"', 'data-clear-filters'):
            if attr not in ix:
                errs.append(f'index.html 缺少 {attr} 控件')
        for href in re.findall(r'href="([^"]+)"', ix):
            if href.startswith('http'):
                errs.append('index 含外部链接 ' + href)
            elif not href.startswith('#'):
                if not os.path.exists(os.path.normpath(os.path.join(site_dir, href))):
                    errs.append('index 链接无效 ' + href)
        if re.search(r'<(?:em|i)\b', ix, re.I):
            errs.append('index.html 含 em/i 斜体标签')

    css_p = os.path.join(site_dir, 'style.css')
    if not os.path.isfile(css_p):
        errs.append('style.css 不存在')
    else:
        css = open(css_p, encoding='utf-8').read()
        # CSS 斜体硬判失败（原版只放进 info 没判失败）
        if re.search(r'font-style\s*:\s*(?:italic|oblique)', css):
            errs.append('style.css 含 font-style: italic/oblique（违反无斜体规范）')
    return errs, info


def main():
    ap = argparse.ArgumentParser(description='校验知行卡片站点（data.js、详情页、index.html、style.css）')
    ap.add_argument('--site', default='', help='站点目录（如 <项目根>/05-知识卡片）')
    ap.add_argument('--root', default='', help='项目根（自动取 <root>/05-知识卡片）')
    ap.add_argument('--skip-balance-check', action='store_true', help='仅临时跳过 answer 分布检查（不建议）')
    args = ap.parse_args()
    site = args.site or (os.path.join(args.root, '05-知识卡片') if args.root else '')
    if not site:
        print('错误：须指定 --site 或 --root')
        sys.exit(2)
    errs, info = validate_static_site(site, check_balance=not args.skip_balance_check)
    print('\n'.join(info))
    if errs:
        print('FAIL', len(errs))
        show = errs if len(errs) <= 60 else errs[:45] + [f'... 中间省略 {len(errs) - 55} 条 ...'] + errs[-10:]
        for e in show:
            print(' -', e)
        sys.exit(1)
    print('SITE VALIDATION PASS')


if __name__ == '__main__':
    main()
