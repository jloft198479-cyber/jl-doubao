---
name: doubao-kb-export
description: "豆包会话知识化流水线的拉取子技能：L0 建索引、L1 分级聚类、L2 主快照与长会话回翻拉取、收尾 sync 与真体检 check。把豆包历史会话原样拉成本地 JSON 快照，用于全量备份后整理与清空。"
---

# 子技能 1：豆包会话拉取与验收（L0–L2）

> 本文件是总技能包 `jl-doubao` 的子技能，也可被单独路由加载。
> 脚本统一在本文件同级的 `scripts/` 目录下（相对路径以本子技能目录为基准）。所有脚本通过 `-OutDir` 指定项目根，不写死任何机器路径。

## 0. 六条铁律（违反任何一条都不得放行）

> **前置硬阻断（最高优先级）**：动手前先检查 `<项目根>/04-状态/config.json`。若其中 `"cloudCleared": true`（表示用户已手动清空云端会话，本地快照为唯一数据源），**禁止在本项目根上运行 `ingest_list.ps1`、`queue.ps1` 取号拉取、`next_deep_batch.ps1`、`save_batch.ps1`、`save_deep.ps1`、`sync.ps1` 及任何云端读取接口回翻**。这些写库脚本已内置硬熔断（报 `BLOCKED_CLOUD_CLEARED`、退出码 3）。此模式下本项目只允许：① `check.ps1` 只读体检本地快照；② 进入 `02-distill` 做纯本地 L3–L5 提炼/全文本重抽；③ 进入 `03-present` 更新卡片网页。只有用户明确要求拉取“清空后新产生的云端会话”并明确同意时，才可在确认备份后调整标记，绝不可自行去掉保护。

1. **拉取不筛**：禁止按标题关键词决定不拉某条。A/B/C 分级只决定提炼优先级和展示顺序，三档全部拉全文。
2. **不设条数上限**：批量任务指令写「循环到队列清零为止」，中途被上下文压缩后读状态卡续跑，不问「要不要继续」。
3. **取数者必须是轨迹必落盘的人**：发起 `im_get_conversation_messages` / `im_list_conversations` 的必须是主 Agent（`m_*`）或 Organizer（`o_*`）本人。**绝不派 `s_*` 执行子 Agent 取数**（其实测轨迹常不落盘，数据拉到了也回扫不到）。
4. **只读云端、不碰记忆**：只调用会话读取工具；不调用任何 memory 读写接口、不发消息、不改标题、不删会话、不代点清空。
5. **排除项必须由用户拍板**：`project_id` 项目会话默认跳过（仅记索引）；用户明确放弃回翻的会话写进 `<项目根>/04-状态/config.json` 的 `excludeIds`（通用脚本内禁止硬编码 id）。
6. **清空按钮只能用户本人点**：L5 或任何工具都不代点清空、不调用删除接口。原始快照不出本机。

## 1. 开工前检查

- 当前运行时是否有 `im_list_conversations` / `im_get_conversation_messages`（用 `tool_search` 查一次确认）：没有就停下告诉用户只能在豆包客户端会话内拉取，不解析本地 `User Data` 缓存、不装额外软件。
- 环境：Windows + PowerShell 7（`pwsh`）+ Python 3（无需第三方包）。中文路径一律用 `-LiteralPath`，写文件统一 UTF-8 无 BOM。
- 目录约定：
  ```
  <项目根>/
  ├─ 01-索引/          conversations.jsonl / conversations.csv / 对话地图.md
  ├─ 02-原始快照/      <cid>.json（主快照）与 <cid>__<起始seq>.json（回翻页）
  └─ 04-状态/          config.json / ledger.jsonl / queue_*.txt / batch_*.txt / run.log
  ```
- `config.json` 示例（可选，缺省用默认）：
  ```json
  { "excludeIds": ["<用户拍板放弃回翻的cid>"], "selfIds": ["<任务自身会话id>"], "skipSelfTitlePattern": "豆包会话整理|豆包对话管理", "skipProjects": true, "defaultTurnLimit": 20, "batchSize": 10 }
  ```

## 2. 工具语义与两个关键真相

- 接口：`im_get_conversation_messages(conversation_id, cursor?, turn_limit)`；不带 `cursor` 取最近一页，`page.next_cursor` 指向更早一页的边界。全链路固定 `turn_limit=20`（不要中途来回换）。
- **cursor 完成判据**：返回页满足 `seq_max < cursor`（例：cursor=56 返回 seq 26–51）。所以「该会话已有任意一份快照的 `seq_max < cursor`」即算该游标指向的页已拉过。**严禁**用 `min <= cursor <= max`（会导致无限重复排队）。
- **回翻是否到底**：看该会话**所有快照中 `sequence` 最小的那一页**的 `page.has_more` 是否为 `false`。主快照的 `has_more` 只是最近一页的旧字段，回翻补齐后也不会变，绝不能拿主快照 `has_more` 判断「未回翻」。

## 3. 标准命令

以下 `$S` 指本子技能的 `scripts` 目录（即本技能包的 `references/01-export/scripts`，与技能安装位置无关）。

| 阶段 | 命令 | 说明 |
|---|---|---|
| L0 建索引 | `& "$S\ingest_list.ps1" -OutDir $P [-Traj <本Agent轨迹路径>]` | 自动合并该轨迹里所有页的 `im_list_conversations` payload（含嵌套信封），写 `conversations.jsonl` 与 `cursor.json`；输出 `has_more=true` 时需拿 `cursor.json` 的 `next_cursor` 继续调列表工具再跑 |
| L1 分级 | `& "$S\triage.ps1" -OutDir $P` | 写 `tier` 并生成 `queue_a/b/c.txt`（全集不漏）及互斥且并为 A 的 `queue_p1..p3.txt` |
| L1 聚类 | `& "$S\cluster.ps1" -OutDir $P` | 写 `cluster` 和 `01-索引/对话地图.md`（明确三档全拉） |
| 主拉取取号 | `& "$S\queue.ps1" -OutDir $P -Tag a -Top 10 -IdsOnly` | 每次同时写 `batch_a.txt`（本批）与 `pending_a.txt`（全部剩余）；按 `b`、`c` 同理 |
| 主拉取落盘 | `& "$S\save_batch.ps1" -OutDir $P -Tag a -IdsFile "$P\04-状态\batch_a.txt" -TimeoutSec 30` | 末行 `SUMMARY present=10 new=... already=... missing=0` 且退出码 0 才过；`missing>0` 退出码为 2 |
| 回翻取号 | `& "$S\next_deep_batch.ps1" -OutDir $P -Top 10` | 空队列输出 `DEEP_QUEUE_EMPTY`；否则写 `batch_deep.tsv`（`id<TAB>cursor<TAB>title`），自动并上 `config.json` 的 `excludeIds` |
| 回翻落盘 | `& "$S\save_deep.ps1" -OutDir $P -ItemsFile "$P\04-状态\batch_deep.tsv" -TimeoutSec 30` | 回翻页存为 `<cid>__<minSeq>.json`，绝不覆盖最近主快照为更小范围 |
| 收尾补漏+账本 | `& "$S\sync.ps1" -OutDir $P` | 全量扫轨迹补漏并从快照目录原子重建 `ledger.jsonl`（`chars` 为真实文本字符数，`bytes` 为字节数）；纯重建可加 `-NoScan` |
| 真体检 | `& "$S\check.ps1" -OutDir $P` | 末行 `CHECK: PASS` 才代表拉完；拉取中途看进度可加 `-AllowPartial`；验收某批加 `-IdsFile` |

### 单批主拉取固定动作（主 Agent 亲做）

1. `queue.ps1 -Tag a -Top 10 -IdsOnly`（拿到本批 id）。
2. 同一轮里并行调 5–10 条 `im_get_conversation_messages(conversation_id=<id>, turn_limit=20)`（失败等 5 秒重试 1 次，仍失败记下跳过，下轮自动重排）。
3. 同一轮立刻跑 `save_batch.ps1`：要求 `missing=0`。若上下文快满，做完当前批落盘即停并更新状态卡。
4. 依次把 `a`、`b`、`c`（或 p1..p3 + b + c）跑到 `queue.ps1 -OutDir $P -Status` 显示 `live待拉=0`。
5. 循环 `next_deep_batch.ps1` → 对每行带 `cursor` 调接口（`turn_limit=20`）→ `save_deep.ps1`，直到输出 `DEEP_QUEUE_EMPTY`。
6. 收尾只跑一次 `sync.ps1` → `check.ps1`（无 `-AllowPartial`）→ 必须 `CHECK: PASS`。

## 4. 数据如何从轨迹到磁盘（排错必读）

- 轨迹文件位于 `%LOCALAPPDATA%/Doubao/User Data/Default/.doubao/agent_mode/workspace/.sessions/<session>/agents/<agent>/system/trajectory.jsonl`。
- 工具返回是**信封套信封**：`role=tool` 的 `content` 常是 `{"error_code":0,"content":[{"type":"text","text":"{\"schema_version\":1,...}"}]}`。`scripts/trace_reader.py` 递归解包字符串、数组、`text`/`content` 字段。
- **大响应转存**：超过框架阈值时轨迹正文只剩 `<persisted-output>... Full output saved to: .../tool-results/xxx.txt`。`trace_reader.py` **会自动读取转存 `.txt` 文件**，无需手工补写。手工补写单文件时可 dot-source `lib.ps1` 后用 `Get-PayloadText` + `Write-ConversationPayload`。
- `trace_reader.py` 不用跨进程共享偏移（避免并发流吃掉彼此的进度）。`save_batch`/`save_deep` 默认只扫最近 60 分钟修改的轨迹文件（`-RecentMinutes` 可调，`-TrajFile` 可指定单文件），`sync` 扫全部，因此速度快且幂等：快照文件存在即跳过，重复跑不会重复写。

## 5. 真体检判据（`check.ps1` 会卡住什么）

- **硬失败（`CHECK: FAIL` 且退出码 1）**：快照 JSON 损坏、文件名与 `conversation.id` 不符、账本与快照文件不一一对应（提示跑 `sync.ps1`）、存在索引外的未知会话主快照、以及（未加 `-AllowPartial` 时）live 主快照有缺失或某会话**最早一页仍 `has_more=true`**（且不在 `config.excludeIds`）。
- **如实打印但不判失败**：`config.excludeIds` 中已拍板放弃回翻的会话（单独列出数量与 id）；全量主+回翻页按 `item_id` 去重后的 `truncated=true` 消息项总数（接口截断无法靠重拉消除）；标记 `skipped` 但已有快照的数量（如保留的项目会话快照）。
- 只有 `check.ps1`（无 `-AllowPartial`）输出 `CHECK: PASS`、`next_deep_batch.ps1` 输出 `DEEP_QUEUE_EMPTY`、用户明确拍板排除项已写入 `config.json` 三样同时成立，才能向用户汇报「拉取完成」。
