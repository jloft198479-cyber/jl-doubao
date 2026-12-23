---
name: doubao-kb-present
description: "豆包会话整理知识卡片展示子技能（data.js 唯一数据源 → 详情页生成 → quiz 答案位置均衡 → 静态校验 → 真实 Chrome 浏览器验收）。当用户要生成/更新知行卡片网页、均衡自测答案位置、检查卡片页面质量或做浏览器验收时使用。所有脚本不硬编码项目盘符路径。"
---

# 03-present · 展示子技能

脚本位于本子技能目录 `scripts/`。核心原则：**`data.js` 是唯一数据源（SSOT），`build_site.py` 只读它、绝不覆盖它。**

## 标准发布流程

```
编辑 data.js（增改卡片，遵守 references/02-distill/references/card-standard.md）
   ↓（仅当 answer 位置分布失衡时）
python -B -X utf8 balance_quiz.py --site <site>            # 先 dry-run 看计划
python -B -X utf8 balance_quiz.py --site <site> --apply    # 再落盘（只换选项位置+改 answer）
   ↓
python -B -X utf8 build_site.py --site <site>              # 只读 data.js → cards/*.html + index.html 计数
   ↓
python -B -X utf8 validate_site.py --site <site>           # 静态校验，PASS 且 exit 0
   ↓
node browser_check.mjs --site <site>                       # 真 Chrome 全断言验收，PASS 且 exit 0
```

`<site>` 即项目中的 `05-知识卡片` 目录。脚本参数也都支持用 `--root <项目根>` 替代 `--site`（自动取 `<root>/05-知识卡片`），薄壳未传参数时也可通过环境变量 `DOUBAO_KB_SITE` 提供默认站点目录。

## 各脚本职责与验收标准

| 脚本 | 行为 | 通过判据 |
|---|---|---|
| `scripts/card_validate.py` | 被 `build_site.py` / `validate_site.py` 导入，也可直接 `python card_validate.py --site <site>` | 检查 `data.js`/`app.js` 语法、字段完整性、`explanation==3`/`flow 4或5`/`pitfalls==3`、quiz 3 项且互异、`answer` 0–2、位置占比无一项超 40%、无字母选项指代、tags 1–4、`related` ≤3 且存在双向对称、`note`/`snapshot` 非 `.v1` 且真实存在（`normpath` 拼路径，无字符串替换 hack）、无 `em/i/script` 标签与 http(s) 外链；页面数与卡片数一致、无孤儿页、10 个 `REQ_IDS` 齐全、`data-card-id` 正确、所有 `href` 有效、无重复 DOM id；`index.html` 含 `app.js` 依赖的全部 DOM id 与静态计数；`style.css` 与页面中的 `font-style: italic/oblique` **硬判失败**（旧版只打印 info 未拦截） |
| `scripts/build_site.py` | 只读 `data.js` 写 `cards/<id>.html`（原子写+写后读回验证）并同步 `index.html` 静态计数 | 数据有校验错误时拒绝生成；绝不写回 `data.js`；发现孤儿页默认只警告保留，加 `--prune-orphans` 才清理 |
| `scripts/balance_quiz.py` | 固定种子生成 `[0,1,2]` 均衡位置池，交换正确项与目标位选项并更新 `answer` | 先自检除 `quiz.options` 顺序和 `quiz.answer` 外所有字段逐字节一致、选项集合不变；默认 dry-run，`--apply` 才原子写 `data.js` 并更新为正确的 SSOT 头注释 |
| `scripts/validate_site.py` | 调用 `card_validate.main()` | 打印 `SITE VALIDATION PASS` 且退出码 0，否则列错误退出 1 |
| `scripts/browser_check.mjs` | 启动 headless Chrome（`--remote-debugging-port=0` 从 `DevToolsActivePort` 读动态端口，独立临时 profile）走 CDP 验收 | 见下方 |

## `browser_check.mjs` 真实验收范围

- 无硬编码路径：Chrome 路径优先取 `--chrome` 或环境变量 `CHROME_PATH`，否则自动探测 `C:/Program Files/Google/Chrome/Application/chrome.exe`、`C:/Program Files (x86)/...`、`%LOCALAPPDATA%/Google/Chrome/...`；找不到明确报错退出。
- **动态抽卡**：从 `data.js` 读取全部卡，按 `answer = 0, 1, 2` 各挑一张（保证覆盖非 B 答案卡）+ 额外一张做详情页实测，不写死某张卡 ID。
- 总览（1280 与 390）：卡片数与计数一致、按首卡标题子串搜索与清空、按首卡分类筛选与重置、搜索不可能字符串出现空状态并通过空状态内按钮恢复、UI 点击收藏后切“收藏”筛选出现再取消、横向溢出 ≤1px、标题字体的 computed `font-style` 为 normal。
- 详情页（多张抽样，1280 + 390 抽查）：回忆展开/收起与 `aria-expanded`；先故意点错项验证反馈含“再记住这一点”、`correct` 标在正确答案上、全部选项禁用，点“重新作答”后恢复；再点正确项验证 `correct` class 与反馈含“回答正确”；点“仍需复习”与“标记为已掌握”验证互斥状态与按钮文案；收藏按钮切换。
- **持久化验证**：标记掌握+收藏后**重新加载该详情页 URL**，确认 `#learningStatus` 仍为 `已掌握`、`#favoriteButton` `aria-pressed` 仍为 `true`。
- 来源链接（2 个）与关联链接数量/格式检查、下一张导航存在；截图保存到 `<site>/work/shots/*.png`。
- 结果落盘 `<site>/work/shots/browser_check_result.json`，含 `timestamp`、`pass`、断言总数与失败明细。
- `try/finally` 中关闭 WebSocket、终止 Chrome 进程树（Windows 兜底 `taskkill /T /F`）并清理临时 profile；**任何断言失败都令最终 `process.exit(1)`**（旧版只写结果 JSON 不失败退出）。测试使用一次性临时浏览器配置，不污染用户日常浏览器学习进度。

## 已知写作层面局限（如实说明，不在代码里造假）

- `balance_quiz.py` 能把 `answer=0/1/2` 分布修到接近各 1/3，但**不能改变“正确选项在文字上更长”的比例**；校验与报告会同时打印这个比例，提醒后续人工写作逐步润色选项长度。
