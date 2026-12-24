# -*- coding: utf-8 -*-
"""L4 聚合：把 04-状态/cards.jsonl 聚合为 03-精华 笔记（支持 --out-ess 输出到临时目录做演练）。

改进：
- 参数化 --root / --cards / --out-ess，不写死路径；清除不可达死代码。
- 同一主题内按归一化文本完全去重：同文多来源合并为一条结论并列出全部来源会话链接。
- 总览数字与档位分布全部由输入动态计算，不再写死“1659（A 374…）”。
- 资产库还原原文时校验 ref 的序号边界与 U/A 角色，越界记录警告而不是崩溃；索引位置与 L3 完全一致。
- 脱敏覆盖手机号、身份证、银行卡、API Key（sk- 等）、JWT、常见 key/token/secret 赋值。
- 输出兜底清洗：把历史卡片中误入的控制字符还原为对应反斜杠文本（如 \\x0b→\\v），
  并在单行摘要/列表项中把换行转义为 \\n，避免 Windows 路径反斜杠被 JSON 转义吞掉后弄脏 03-精华。"""
import argparse
import collections
import glob
import json
import os
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapshot_io import load_msgs, load_index_rows

CLUSTER_THEME = {
    '提示词工程': '提示词工程·AI绘画与视频',
    '项目开发·章鱼Pi/代码': '章鱼Pi 与 Agent 开发',
    '内容创作·增长盒子/头条': '内容创作·微头条与选题',
    '图像视频生成': '图像视频与音频创作',
    '生活与消费': '消费与生活选购',
}
THEMES = ['章鱼Pi 与 Agent 开发', '提示词工程·AI绘画与视频', '图像视频与音频创作',
          '内容创作·微头条与选题', '商业观察与行业案例', 'AI 模型选型与平台',
          'AI 开发工具与配置', '电脑与系统排障', '软件使用与效率技巧',
          '读书笔记与知识科普', '消费与生活选购', '医疗健康', '翻译与英文', '其他杂项问答']
THEME_DESC = {
    '章鱼Pi 与 Agent 开发': '章鱼Pi、Pi 原生、Solo、子 Agent、顾问模式、技能体系、记忆隔离等架构与工程决策',
    '提示词工程·AI绘画与视频': '写提示词的套路、模板与踩坑：人像还原、即梦、视频提示词、审核规避等',
    '图像视频与音频创作': '即梦画布、修图、数字人、图片分析、音画同步等实操记录',
    '内容创作·微头条与选题': '头条号「增长盒子」微头条/公众号/抖音的选题方法、改稿经验与文案',
    '商业观察与行业案例': '商业案例、公司财报、行业观察、消费品牌与足球等',
    'AI 模型选型与平台': '各家大模型的优缺点、价格/额度、选型建议与平台动态',
    'AI 开发工具与配置': 'Claude Code、OpenCode、Trae、OpenRouter、API 配置与报错排查',
    '电脑与系统排障': 'Windows、PowerShell、硬件、C 盘、系统还原、报错排查',
    '软件使用与效率技巧': 'Obsidian、飞书、Notion、iPhone、7-Zip 等软件用法与快捷键',
    '读书笔记与知识科普': '书籍、历史、诗词、科学、行业知识等学习类内容',
    '消费与生活选购': '手机、网盘、洗发水、火锅底料、输入法等生活消费选购',
    '医疗健康': '用药、就医流程与身体小问题',
    '翻译与英文': '中英互译、术语解释与英文表达',
    '其他杂项问答': '低价值或无法归类的零散问答',
}


def theme_of(c):
    cl = c.get('cluster', '')
    if cl in CLUSTER_THEME:
        return CLUSTER_THEME[cl]
    T = set(c.get('tags') or [])
    if cl == '索引外':
        return '章鱼Pi 与 Agent 开发'
    if '章鱼Pi' in T or T & {'Pi', 'models.json', '配置覆盖', '顾问机制', '顾问模式', '顾问模块', '子Agent', '虾指挥', 'Skill', '技能体系', '方法论', '企业Agent', '五堵墙', '长文阅读', '三层架构', '对抗训练', '女娲', 'perspective skill', '智能体架构', '文档精简', '写作规则', 'Agent执行', '双工作制', 'Claw', '开发准则', 'ADR', '安全执行', '编辑器', '编辑器bug', '列表结构', 'ZWNJ', '气泡宽度', '复审', '复制功能', 'Solo', 'slogan', '数字人助教', '交互原型', '前端交互设计', '配置默认值', '写盘', 'TOOLS.md', 'web-search', 'Gateway'}:
        return '章鱼Pi 与 Agent 开发'
    if T & {'微头条', '选题', '头条', '头条文案', '公众号', '文案', '改稿', '写作', '相声术语', '爆款文案', '招生文案', '标题', '小红书', '短视频脚本', '口播文案', '口播', '抖音直播', '直播标签', '直播复盘'}:
        return '内容创作·微头条与选题'
    if '提示词' in T:
        return '提示词工程·AI绘画与视频'
    if T & {'修图', '数字人', '图生图', '旧照片', '人像还原', '图像处理', '矢量化', '字形规范', '抖音段子', 'AI玩梗', '歌词', '意象清单', '吉他', '指弹技巧', '花衬衫和油泼面', '歌曲背景', '音乐创作', '抖音创作实验室', '改歌词', 'AI音乐', '画图', '绘画', '人像', '海报', '插画', '动漫', '图片', '图像', '即梦', '音乐', '配乐', '歌曲', '歌词改编'}:
        return '图像视频与音频创作'
    if T & {'商业', '商业模式', '市场报告', '财报', '营收', '商业案例', '行业', '万达', '泡泡玛特', '字节跳动', '腾讯', '足球', '皇马', '中国足球', '汽车', '智驾', '智能驾驶', '登月', '品牌对比', '315晚会', '外卖', '竞争格局', '加盟', '胖东来', '商业地产', '中亚', '药品', '白俄罗斯建仓', '苏超', '营销案例', '体育', '景区代步车', '市场', '品类报告', '竞品调研', '餐饮创意', '国补', '定位理论', '刘润', '求证', '三鹿', '食品安全', '冰与火之歌', '出版', '公司治理', '英伟达', '咨询', '书法培训班', '合作方案', '版权', '训练数据', '品牌', '并购', '票房', '市值', '企业家', '公司', '股票', '财经', '创业', '价格战'}:
        return '商业观察与行业案例'
    if T & {'模型选型', '模型使用', '模型', '模型对比', '模型版本', '版本', 'Provider ID', '上下文窗口', '定价', 'API', 'API配置', 'DeepSeek', 'GLM', 'Kimi', 'MiMo', '豆包Code', 'Seed', 'LongCat', '豆包2.2', '千问', 'Codex', 'reasoning_effort', '思考模式', '免费额度', '套餐', 'AFP', '火山方舟', 'Credits', '上下文', '幻觉', '模型ID', 'OpenRouter', '订阅费用', '预览版', 'MiniCPM', '端侧模型', '本地部署'}:
        return 'AI 模型选型与平台'
    if T & {'Claude Code', 'Claude', 'OpenCode', 'Cursor CLI', 'TRAE', '配置', 'API配置', 'API Key', '权限确认', 'JSON', '登录', 'Agent', 'OpenClaw', 'Manus', '编程', '代码', 'CLI', 'MCP', 'Skill', '技能', '开源', '开源工具'}:
        return 'AI 开发工具与配置'
    if T & {'Windows', 'PowerShell', '报错排查', '排查', 'Edge', '报错', '驱动', '网卡', 'WiFi', '路由器', '端口', '系统', '弹窗', '浏览器', '代理', 'VPN', 'IP', '开始菜单', '装机', '硬盘', '系统还原点', '系统备份', '系统稳定性', '电脑配置', '主机', '硬件', '进程', '电脑卡顿', 'C盘瘦身', '无声音', 'Junction', 'mklink', 'NTFS', '注册表', '显卡', 'Mac mini', '风控', '合规边界', '网络安全', '合规', '应急', '协议'}:
        return '电脑与系统排障'
    if T & {'Obsidian', '飞书', 'Notion', 'FlowUs', '幕布', '导出', 'iPhone', 'iOS', '7-Zip', '快捷键', '同步', '宝塔', 'MongoDB', '运维', 'Capacitor', '混合应用', 'WebView', 'GitHub模板', '个人博客', 'React', 'Electron', 'GPUIX', '超椭圆', 'Squircle', '设计', '用户体验', '设计原则', '网站设计', '豆包', '搜索引擎', '字节系', '软件推荐', '剪映', '字体', '编辑器', 'Markdown', '软件', '工具'}:
        return '消费与生活选购' if T & {'手机', '手机参数', '荣耀', '手机芯片', '骁龙', '天玑', '麒麟', '芯片'} else '软件使用与效率技巧'
    if T & {'读书笔记', '古诗', '历史', '科普', '动物', '成语', '语文', '文学', '人物', '明星', '网红', '电影', '电视剧', '奥斯卡', '音乐人', '乐队', '歌手', '导演', '文化', '取名', '宗教', '考古', '数学', '物理', '化学', '红楼梦', '观沧海', '知识管理', 'RAG', 'LLM Wiki', 'OKF', '量子', '历史人物', '考古', '碑刻', '杨振宁', '生平', 'AI破案', '冷案', '南大碎尸案', '白银案', '教学备案', '课件', '道德与法治', '职业规划', '吴恩达', 'AI', '知识超图', '开源项目'}:
        return '读书笔记与知识科普'
    if T & {'消费', '洗发水', '网盘', '冰箱', '火锅底料', '辣椒酱', '输入法', '语音输入法', '千问输入法', '秘塔回响', 'UI设计', 'APP推荐', '软件推荐', '手机', '手机参数', '手机芯片', '荣耀', '骁龙', '天玑', '麒麟', '芯片', '沐浴露', 'AI工具', 'AI平台', 'AI发型', '饮食', '美食', '价格', '房租', '出行', '动车', '高速收费', '服装', '穿搭', '香烟', '电动车', '咖啡', '茶', '消费指引'}:
        return '消费与生活选购'
    if T & {'动画形象', '简笔画', '卡通'}:
        return '图像视频与音频创作'
    if T & {'健康', '用药', '就医流程', '头皮护理'}:
        return '医疗健康'
    if T & {'翻译', '英文翻译', '英语', '英文', '术语', '英语单词'}:
        return '翻译与英文'
    if cl == 'AI模型与产品选型':
        return 'AI 模型选型与平台'
    if cl == '技术排障与工具':
        return '电脑与系统排障'
    if cl == '知识解释与学习':
        return '读书笔记与知识科普'
    return '其他杂项问答'


CTRL_CHAR_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
CTRL_TO_BACKSLASH = {
    '\x01': '\\1', '\x07': '\\7', '\x08': '\\b', '\x0b': '\\v', '\x0c': '\\f',
}


def clean_controls(s, flatten_newlines=False):
    """还原/清理历史卡片误入的控制字符；单行字段用 flatten_newlines 把真换行转为字面 \\n。"""
    if not isinstance(s, str):
        return s
    s = CTRL_CHAR_RE.sub(
        lambda m: CTRL_TO_BACKSLASH.get(m.group(0), f'\\x{ord(m.group(0)):02x}'), s
    )
    if flatten_newlines:
        s = s.replace('\r\n', '\\n').replace('\r', '\\n').replace('\n', '\\n')
    return s


def mask(s, flatten_newlines=False):
    s = clean_controls(s, flatten_newlines=flatten_newlines)
    s = re.sub(r'(?<!\d)1[3-9]\d{9}(?!\d)', '***', s)
    s = re.sub(r'(?<!\d)\d{17}[\dXx](?!\d)', '***', s)
    s = re.sub(r'(?<!\d)\d{16,19}(?!\d)', '***', s)
    s = re.sub(r'\bsk-[A-Za-z0-9_-]{12,}\b', '***', s)
    s = re.sub(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b', '***', s)
    s = re.sub(r'((?:api[_-]?key|token|secret|password|passwd)\s*[:=]\s*[\'"]?)[A-Za-z0-9_\-]{12,}', r'\1***', s, flags=re.I)
    return s


def one_line(s):
    return clean_controls(str(s), flatten_newlines=True)


def norm_text(s):
    return re.sub(r'\s+', '', s)


def link(cid, up=2):
    return f"[{cid}]({'../' * up}02-原始快照/{cid}.json)"


def render_bullets(pairs, indent_up=2):
    """pairs: [(text, date, cid)]；同归一化文本合并为一条并列来源，保持行格式可被台账解析。"""
    groups = collections.OrderedDict()
    for text, date, cid in pairs:
        key = norm_text(text)
        if not key:
            continue
        if key not in groups:
            groups[key] = [text, date, [cid]]
        else:
            if cid not in groups[key][2]:
                groups[key][2].append(cid)
    out = []
    for _, (text, date, cids) in groups.items():
        links_s = ' / '.join(link(c, up=indent_up) for c in cids)
        out.append(f"- {mask(text, flatten_newlines=True)}（{date}，{links_s}）")
    return out


def one_liner(c):
    if c.get('no_value'):
        return '无长期价值：' + c.get('reason', '')[:40]
    cs = c.get('conclusions') or []
    return cs[0] if cs else (c.get('decisions') or ['（见资产）'])[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--cards', default='')
    ap.add_argument('--out-ess', default='', help='精华输出目录（默认 <root>/03-精华；测试可指向临时目录）')
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    cards_path = args.cards or os.path.join(root, '04-状态', 'cards.jsonl')
    ess = args.out_ess or os.path.join(root, '03-精华')
    snap_dir = os.path.join(root, '02-原始快照')

    cards = [json.loads(l) for l in open(cards_path, encoding='utf-8') if l.strip()]
    cards.sort(key=lambda c: (THEMES.index(theme_of(c)) if theme_of(c) in THEMES else 99, c.get('date', '')))
    for d in ('主题', '资产库'):
        os.makedirs(os.path.join(ess, d), exist_ok=True)

    groups = collections.defaultdict(list)
    for c in cards:
        groups[theme_of(c)].append(c)

    for th in THEMES:
        cs = groups.get(th, [])
        if not cs:
            continue
        L = [f"# {th}", '', f"> {THEME_DESC[th]}", f"> 共 {len(cs)} 个会话；来源：`04-状态/cards.jsonl`。",
             "> 链接指向 02-原始快照 原文（主快照 + 回翻页合并）。", '']
        conc = [(x, c['date'], c['conversation_id']) for c in cs for x in (c.get('conclusions') or [])]
        L.append('## 结论与知识')
        b = render_bullets(conc, indent_up=2)
        L.extend(b if b else ['- （本主题无结论类条目）'])
        L.append('')
        dec = [(x, c['date'], c['conversation_id']) for c in cs for x in (c.get('decisions') or [])]
        L.append('## 决策与踩坑')
        b = render_bullets(dec, indent_up=2)
        L.extend(b if b else ['- （无）'])
        L.append('')
        L.append('## 可复用资产')
        n = 0
        for c in cs:
            for a in c.get('assets') or []:
                L.append(f"- 【{a['type']}】{one_line(a.get('name', ''))}：{one_line(a.get('summary', ''))}（{c['date']}，{link(c['conversation_id'], 2)}；原文见 [资产库](../资产库/{a['type']}.md)）")
                n += 1
        if not n:
            L.append('- （无）')
        L.append('')
        L.append('## 未完成事项')
        b = render_bullets([(x, c['date'], c['conversation_id']) for c in cs for x in (c.get('todos') or [])], indent_up=2)
        L.extend(b if b else ['- （无）'])
        L.append('')
        L.append('## 本主题会话清单')
        L.append('| 日期 | 会话 | 一句话 |')
        L.append('|---|---|---|')
        for c in cs:
            ol = mask(one_liner(c), flatten_newlines=True).replace('|', '｜')[:70]
            ttl = one_line(c.get('title', '')).replace('|', '｜')
            L.append(f"| {c['date']} | [{ttl}](../../02-原始快照/{c['conversation_id']}.json) | {ol} |")
        open(os.path.join(ess, '主题', th + '.md'), 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')

    # ---------- 资产库 ----------
    res_cache, warns = {}, []
    files = {'提示词': [], '脚本': [], '文案模板': [], '书单资源': []}
    for c in cards:
        for a in c.get('assets') or []:
            t = a['type'] if a['type'] in files else '脚本'
            files[t].append((c, a))
    for t, items in files.items():
        L = [f'# 资产库 · {t}', '', f'> 从全量会话抽取出的「{t}」类可复用资产，按日期倒序；原文完整保留（对手机号/证件/密钥等做了 *** 脱敏）。',
             '> 每条带来源会话，点 conversation_id 可回看 02-原始快照 上下文。', '']
        if not items:
            L.append('（本次会话中未抽取到该类资产。）')
        for c, a in sorted(items, key=lambda x: x[0]['date'], reverse=True):
            cid = c['conversation_id']
            ref = str(a.get('ref') or '')
            m = re.fullmatch(rf'{re.escape(cid)}#(U|A)#(\d+)', ref)
            if cid not in res_cache:
                res_cache[cid] = load_msgs(cid, snap_dir, clean=False)
            msgs = res_cache[cid]
            txt = ''
            if m:
                tag, idx = m.group(1), int(m.group(2))
                if 0 <= idx < len(msgs):
                    exp_role = 'user' if tag == 'U' else 'assistant'
                    if msgs[idx]['role'] == exp_role:
                        txt = msgs[idx]['text']
                    else:
                        warns.append(f'{ref} 角色不符({msgs[idx]["role"]})，按序号原文还原')
                        txt = msgs[idx]['text']
            if not txt:
                warns.append(f'{cid} 资产 ref 无法定位，未伪造原文: {ref} {a.get("name")}')
            L.append(f"## {one_line(a.get('name', ''))}")
            L.append('')
            L.append(f"- 摘要：{one_line(a.get('summary', ''))}")
            L.append(f"- 来源：[{cid}](../../02-原始快照/{cid}.json)｜{one_line(c.get('title', ''))}｜{c['date']}｜{c['cluster']}｜ref `{ref}`")
            L.append('')
            fence = '````' if '````' not in txt else '`````'
            L.append(f"{fence}text")
            L.append(mask(txt) if txt else '（ref 定位失败，请打开上方来源快照核查）')
            L.append(fence)
            L.append('')
        open(os.path.join(ess, '资产库', t + '.md'), 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')

    # ---------- 决策日志 / 未完成事项 ----------
    for fname, title, desc, key in [('决策日志.md', '决策日志', '跨会话汇总的「当时为什么这么定、踩过什么坑、怎么解的」，按日期倒序；每条带来源会话。', 'decisions'),
                                     ('未完成事项.md', '未完成事项', '待办、搁置的想法、待拍板/待确认的事项，按日期倒序；每条带来源会话。', 'todos')]:
        L = [f'# {title}', '', f'> {desc}', '']
        rows = [(x, c['date'], c['conversation_id']) for c in cards for x in (c.get(key) or [])]
        rows.sort(key=lambda r: r[1], reverse=True)
        # 日期倒序合并去重（render_bullets 保留先出现项日期，此处已按日期倒序）
        b = render_bullets(rows, indent_up=1)
        L.extend(b if b else ['（无）'])
        open(os.path.join(ess, fname), 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')

    # ---------- 总览（动态数字） ----------
    nv = [c for c in cards if c.get('no_value')]
    n_assets = sum(len(c.get('assets') or []) for c in cards)
    idx_rows = load_index_rows(root)
    tier_cnt = collections.Counter(r.get('tier') for r in idx_rows if not r.get('skipped'))
    extra_cids = len(cards) - sum(1 for c in cards if str(c['conversation_id']) in {str(r['conversation_id']) for r in idx_rows})
    tier_desc = ' + '.join(f"{k} {tier_cnt[k]}" for k in ('A', 'B', 'C') if tier_cnt.get(k)) or '按索引档位统计'
    if extra_cids:
        tier_desc += f" + 额外收录 {extra_cids}"
    L = ['# 03-精华 · 总览', '',
         f'> 豆包会话整理 L4 产物：把 {len(cards)} 个会话（{tier_desc}）的 L3 卡片聚合成人能读的笔记。',
         f'> 共 {len(cards)} 个会话（有内容 {len(cards) - len(nv)} / 无长期价值 {len(nv)}），可复用资产 {n_assets} 条；完全同文条目已合并并列来源。',
         '> 注意：本目录是 L3 卡片的聚合视图，结论完整度取决于上游 L3 输入覆盖（详见 `04-状态/校验报告.md`）。敏感信息已用 *** 脱敏。', '',
         '## 怎么读', '',
         '- 想按主题看结论 → `主题/<主题名>.md`',
         '- 想找现成能用的提示词/脚本/文案 → `资产库/`',
         '- 想查「当时怎么定的/踩了什么坑」→ `决策日志.md`',
         '- 想查待办与待拍板 → `未完成事项.md`', '',
         '## 主题速查', '',
         '| 主题 | 会话数 | 主题笔记 |', '|---|---|---|']
    for th in THEMES:
        cs = groups.get(th, [])
        if cs:
            L.append(f"| {th} | {len(cs)} | [{th}.md](主题/{th}.md) |")
    L.append('')
    for th in THEMES:
        cs = groups.get(th, [])
        if not cs:
            continue
        L.append(f'## {th}（{len(cs)}）')
        L.append('')
        L.append('> ' + THEME_DESC[th])
        L.append('')
        L.append('| 日期 | 会话 | 一句话摘要 |')
        L.append('|---|---|---|')
        for c in sorted(cs, key=lambda x: x['date'], reverse=True):
            ol = mask(one_liner(c), flatten_newlines=True).replace('|', '｜')[:80]
            ttl = one_line(c.get('title', '')).replace('|', '｜')
            L.append(f"| {c['date']} | [{ttl}](../02-原始快照/{c['conversation_id']}.json) | {ol} |")
        L.append('')
    open(os.path.join(ess, '总览.md'), 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')

    for th in THEMES:
        if groups.get(th):
            print(f'{th}: {len(groups[th])}')
    print('assets', {k: len(v) for k, v in files.items()}, 'cards', len(cards), 'ref_warns', len(warns))
    if warns:
        for w in warns[:10]:
            print('WARN', w)


if __name__ == '__main__':
    main()
