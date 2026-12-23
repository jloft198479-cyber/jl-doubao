# jl-doubao

面向 AI Agent 的「豆包会话整理与知识化」技能包：把本机豆包历史会话整理为完整快照、精华笔记、知识卡片台账与离线网页，并可做全文本重抽与诚实校验。

所有路径均通过参数传入（`--root` / `-OutDir` 等），脚本按自身所在目录定位资源，**不包含任何个人绝对路径或盘符硬编码**。

## 目录结构

```text
jl-doubao/
├── SKILL.md                        # 总入口：全局铁律 + 子技能路由
└── references/
    ├── 01-export/                  # L0–L2：会话拉取、游标分页、落盘快照、索引体检
    │   ├── SKILL.md
    │   └── scripts/                # PowerShell + Python 脚本
    ├── 02-distill/                 # L3–L5：提炼/全文本重抽、聚合、台账、校验
    │   ├── SKILL.md
    │   ├── references/card-standard.md
    │   └── scripts/                # l3_digest / l3_apply / l3_progress / l4_build / l5_check ...
    └── 03-present/                 # 数据源 → 详情页 → quiz → 静态校验 → 浏览器验收
        ├── SKILL.md
        └── scripts/
```

## 环境要求

- Windows 10/11（PowerShell 5.1 或 PowerShell 7+）；脚本保持 UTF-8 with BOM 以兼容 5.1
- Python 3.9+（仅使用标准库，无需 `pip install`）
- 可选：Node.js + Chrome（仅 `03-present` 的离线站点校验/浏览器验收需要）

## 安装

把本仓库克隆或复制到你的 Agent 技能目录即可，例如：

```powershell
git clone https://github.com/jloft198479-cyber/jl-doubao.git "$HOME\.agents\skills\jl-doubao"
```

也可以把现有技能目录用 Junction/软链接挂载到技能扫描目录（路径按你的环境自行替换）。技能不依赖仓库所在盘符。

## 使用

1. 让 Agent 先阅读 `SKILL.md`（总入口与铁律），再按需读取 `references/0X-*/SKILL.md`。
2. 调用脚本时传入你的项目根目录，例如：

```powershell
python -B -X utf8 "references\02-distill\scripts\l3_digest.py" --root "<你的项目根>" --mode full
```

`<项目根>` 下约定的目录结构（由技能自动初始化/读写）：

```text
<项目根>/
├── 02-原始快照/        # 每个会话一个 <cid>.json
├── 03-精华/            # L4 聚合生成的精华笔记
├── 04-状态/            # 索引、config.json、cards.jsonl、cards_provenance.json 等
└── 05-知识卡片/        # 可选：data.js / work/ledger 等台账与卡片站点数据
```

## 核心特性

- **完整链路**：L0 拉取 → L1 清洗 → L2 落盘索引 → L3 提炼/全文本重抽 → L4 聚合 → L5 校验 → 展示站点。
- **跨 Agent 稳定执行**：`l3_progress.py --next` 单命令输出 `merge / dispatch / done`，确定性判断进度、自动重派失败/缺失/写错会话的草稿，支持断点续跑。
- **安全边界**：默认只读本地数据；`config.json` 中 `cloudCleared: true` 时 01-export 写库脚本硬阻断（退出码 3 `BLOCKED_CLOUD_CLEARED`）；脱敏规则覆盖手机号、证件、银行卡、API Key、JWT 等。
- **可验证**：全流程提供隔离测试方式，不触碰正式库。

## 说明

本项目为个人开源的 Agent 技能包，请按自身数据与合规要求使用。