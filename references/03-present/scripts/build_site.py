# -*- coding: utf-8 -*-
"""知行卡片站点生成器（只读 data.js，绝不覆盖 data.js）。

正向流：编辑 data.js（唯一数据源）→ build_site.py 生成 cards/<id>.html 并同步 index.html 静态计数。
用法：
  python build_site.py --site <站点目录>      或      python build_site.py --root <项目根>
"""
import argparse
import html
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from card_validate import load_cards, validate_data


def esc(s):
    return html.escape(str(s), quote=True)


def detail_html(c, cards, idx):
    nxt = cards[(idx + 1) % len(cards)]
    rel = {x['id']: x for x in cards}
    qr = ''.join('<span></span>' for _ in range(80))
    explain = ''.join(
        f'<div class="explain-item"><span class="explain-index">{i:02d}</span><div><h3>{esc(e["title"])}</h3><p>{esc(e["text"])}</p></div></div>'
        for i, e in enumerate(c['explanation'], 1))
    flow = ''.join(f'<div class="flow-step"><b>{i:02d}</b>{esc(x)}</div>' for i, x in enumerate(c['flow'], 1))
    pitfalls = ''.join(f'<li>{esc(x)}</li>' for x in c['pitfalls'])
    letters = 'ABC'
    options = ''.join(
        f'<button class="quiz-option" type="button" data-option="{i}" aria-pressed="false"><span class="letter">{letters[i]}</span><span>{esc(o)}</span></button>'
        for i, o in enumerate(c['quiz']['options']))
    related = ''.join(
        f'<a class="related-card" href="{esc(r)}.html"><small>关联知识 · {esc(rel[r]["number"])}</small><strong>{esc(rel[r]["title"])}</strong></a>'
        for r in c['related'] if r in rel)
    return f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="{esc(c['summary'])}"><title>{esc(c['title'])} · 知行卡片</title>
<link rel="stylesheet" href="../style.css"><script src="../data.js" defer></script><script src="../app.js" defer></script></head>
<body data-card-id="{esc(c['id'])}"><div class="shell">
<header class="site-header detail-header"><a class="brand" href="../index.html"><span class="brand-mark" aria-hidden="true"><span></span><span></span><span></span><span></span><span></span><span></span><span></span><span></span><span></span></span><span>知行卡片<small>DOUBAO KNOWLEDGE ARCHIVE</small></span></a><a class="back-link" href="../index.html">← 返回知识库</a></header>
<main class="detail-main">
<div class="breadcrumb">CARD / {esc(c['number'])} &nbsp;—&nbsp; {esc(c['categoryShort'])} &nbsp;·&nbsp; {c['minutes']} MIN</div>
<section class="detail-hero"><div><p class="eyebrow">{esc(c['difficulty'])} · Knowledge card</p><h1>{esc(c['title'])}</h1><p class="question">问题：{esc(c['question'])}</p></div>
<div class="detail-side"><div class="detail-meta"><span>学习状态：<strong id="learningStatus">未学习</strong></span><span>来源记录：{esc(c['sourceDate'])}</span></div>
<div class="detail-actions"><button class="button secondary" id="favoriteButton" type="button" aria-pressed="false"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3.5h12v17l-6-4-6 4z"/></svg><span>收藏</span></button><button class="button secondary" type="button" data-copy="memoryText">复制记忆句</button></div></div></section>
<div class="detail-layout"><nav class="toc" aria-label="本页目录"><span class="toc-label">ON THIS CARD</span><a href="#core">核心结论</a><a href="#explain">分层理解</a><a href="#example">对比示例</a><a href="#pitfalls">易混点</a><a href="#quiz">自测与复习</a><a href="#sources">来源与关联</a><div class="toc-rule"></div><small>建议先读结论，再遮住答案回忆，最后完成自测。</small></nav>
<article class="article">
<section class="article-section" id="core"><div class="section-kicker">01 / Core idea</div><h2>先记住这一句</h2><div class="takeaway">{esc(c['takeaway'])}</div>
<div class="recall-panel"><button class="recall-toggle" id="recallToggle" type="button" aria-expanded="false" aria-controls="recallAnswer"><span>先回忆，再显示答案</span><b aria-hidden="true">＋</b></button><div class="recall-answer" id="recallAnswer" hidden><strong>这张卡解决什么问题？</strong><br>{esc(c['question'])}<br><br><strong>一句话回答：</strong>{esc(c['takeaway'])}</div></div></section>
<section class="article-section" id="explain"><div class="section-kicker">02 / Understand</div><h2>拆开来看，就清楚了</h2><div class="explain-list">{explain}</div></section>
<section class="article-section"><div class="section-kicker">03 / Mental model</div><h2>把逻辑串起来</h2><div class="flow">{flow}</div></section>
<section class="article-section" id="example"><div class="section-kicker">04 / Example</div><h2>{esc(c['exampleLabel'])}</h2><div class="compare"><div><span class="compare-label">不够好的做法</span><p>{esc(c['exampleBefore'])}</p></div><div class="better"><span class="compare-label">更清晰的做法</span><p id="exampleText">{esc(c['exampleAfter'])}</p></div></div><button class="button secondary" type="button" data-copy="exampleText" style="margin-top:12px">复制示例</button></section>
<section class="article-section" id="pitfalls"><div class="section-kicker">05 / Watch out</div><h2>三个容易踩的坑</h2><ul class="pitfalls">{pitfalls}</ul></section>
<section class="article-section"><div class="section-kicker">06 / Remember</div><h2>留下一个记忆钩子</h2><div class="memory-box"><div class="qr-block" aria-hidden="true">{qr}</div><p id="memoryText">{esc(c['memory'])}</p></div></section>
<section class="article-section" id="quiz"><div class="section-kicker">07 / Active recall</div><h2>真的理解了吗？</h2><div class="quiz-box"><p class="quiz-question">{esc(c['quiz']['question'])}</p><div class="quiz-options">{options}</div><p class="quiz-feedback" id="quizFeedback" role="status" hidden></p><div class="quiz-footer"><small>选择后立即查看解析，可重新作答。</small><button class="button secondary" id="retryQuiz" type="button" hidden>重新作答</button></div></div></section>
<section class="article-section"><div class="section-kicker">08 / Your progress</div><h2>给这次学习做个标记</h2><div class="mastery-panel"><p>“已掌握”表示不看答案也能复述并应用；还不确定时，加入待复习即可。</p><div class="mastery-buttons"><button class="button" id="masterButton" type="button" aria-pressed="false">标记为已掌握</button><button class="button secondary" id="reviewButton" type="button" aria-pressed="false">仍需复习</button></div><p class="muted" data-storage-note style="margin:14px 0 0;font-size:11px">学习记录仅保存在当前浏览器</p></div></section>
<section class="article-section"><div class="section-kicker">09 / Source & links</div><h2>回到原始语境</h2><div class="sources"><a class="source-link" href="{esc(c['note'])}"><span>精华主题笔记</span><span>↗</span></a><a class="source-link" href="{esc(c['snapshot'])}"><span>原始会话快照</span><span>↗</span></a></div><p class="source-note">本卡是基于上述笔记的教学化重构，示例用于解释方法；原记录日期为 {esc(c['sourceDate'])}，不代表实时信息。</p></section>
<section class="article-section"><div class="section-kicker">10 / Keep connecting</div><h2>接着建立联系</h2><div class="related-grid">{related}</div></section>
<nav class="next-nav" aria-label="下一张卡片"><a class="back-link" href="../index.html">← 全部卡片</a><a href="{esc(nxt['id'])}.html">下一张：{esc(nxt['title'])} →</a></nav>
</article></div></main>
<footer class="site-footer"><span>知行卡片 · CARD {esc(c['number'])}</span><span>阅读 → 回忆 → 自测 → 复习</span></footer></div></body></html>
'''


def atomic_write(path, content):
    tmp = path + f'.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)
    os.replace(tmp, path)


def update_index(site_dir, n):
    p = os.path.join(site_dir, 'index.html')
    s = open(p, encoding='utf-8').read()
    s = re.sub(r'(<strong id="totalCards">)\d+(</strong>)', lambda m: f'{m.group(1)}{n}{m.group(2)}', s)
    s = re.sub(r'(<span id="masteredCount">)\d+(</span> / )\d+', lambda m: f'{m.group(1)}0{m.group(2)}{n}', s)
    s = re.sub(r'(data-status="all" aria-pressed="true">全部 <span class="count">)\d+(</span>)', lambda m: f'{m.group(1)}{n}{m.group(2)}', s)
    s = re.sub(r'(<span id="resultCount" role="status">显示 )\d+ / \d+( 张卡片)', lambda m: f'{m.group(1)}{n} / {n}{m.group(2)}', s)
    s = re.sub(r'(<span>共 )\d+( 张知识卡)', lambda m: f'{m.group(1)}{n}{m.group(2)}', s)
    atomic_write(p, s)


def main():
    ap = argparse.ArgumentParser(description='只读 data.js 生成详情页并更新 index 计数（绝不写回 data.js）')
    ap.add_argument('--site', default='')
    ap.add_argument('--root', default='')
    ap.add_argument('--prune-orphans', action='store_true', help='删除不在 data.js 中的孤儿详情页 HTML（默认只警告不删除）')
    args = ap.parse_args()
    site = args.site or (os.path.join(args.root, '05-知识卡片') if args.root else os.environ.get('DOUBAO_KB_SITE', ''))
    if not site:
        print('错误：须通过 --site、--root 或环境变量 DOUBAO_KB_SITE 指定站点目录')
        sys.exit(2)
    site = os.path.abspath(site)
    data_js = os.path.join(site, 'data.js')
    cards = load_cards(data_js)
    errs = validate_data(cards, site)
    if errs:
        print('数据未通过校验（未生成任何页面）:'); print('\n'.join(' - ' + e for e in errs[:30])); sys.exit(1)

    cards_dir = os.path.join(site, 'cards')
    os.makedirs(cards_dir, exist_ok=True)
    for i, c in enumerate(cards):
        out_p = os.path.join(cards_dir, c['id'] + '.html')
        content = detail_html(c, cards, i)
        atomic_write(out_p, content)
        # 真实读回校验
        back = open(out_p, encoding='utf-8').read()
        if f'data-card-id="{c["id"]}"' not in back:
            print(f'写后读回校验失败: {out_p}'); sys.exit(1)
    update_index(site, len(cards))

    valid_ids = {c['id'] for c in cards}
    orphans = [f[:-5] for f in os.listdir(cards_dir) if f.endswith('.html') and f[:-5] not in valid_ids]
    if args.prune_orphans:
        for oid in orphans:
            os.remove(os.path.join(cards_dir, oid + '.html'))
    print(f'build_site: cards={len(cards)} pages_written={len(cards)} data_js_untouched=True orphans={len(orphans)}' + ('（已按 --prune-orphans 清理）' if args.prune_orphans and orphans else ('（保留未删，如需清理加 --prune-orphans）' if orphans else '')))


if __name__ == '__main__':
    main()
