# cluster.ps1 —— L1 聚类并生成 01-索引/对话地图.md（修复旧版忽略 -OutDir 硬编码 $root 的问题）
param([Parameter(Mandatory=$true)][string]$OutDir)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
$idx = Join-Path $OutDir '01-索引\conversations.jsonl'

$rules = @(
  @{ n='项目开发·章鱼Pi/代码'; kw=@('章鱼','1-Pi','Pi-UI','Solo','编辑器','仓库','代码','git','Git','架构','评审','顾问','斜杠','技能','SKILL','MCP','Agent','智能体','插件','工作台','接口','API','部署','重构','测试') },
  @{ n='内容创作·增长盒子/头条'; kw=@('微头条','头条','选题','爆款','稿件','增长盒子','自媒体','公众号','写书','框架拟定','文案','种草','标题','发布','流量','粉丝','阅读量') },
  @{ n='提示词工程'; kw=@('提示词','Prompt','prompt','指令','系统消息','角色设定') },
  @{ n='AI模型与产品选型'; kw=@('模型','GPT','DeepSeek','Kimi','Qwen','千问','豆包','Gemini','Claude','LongCat','GLM','benchmark','对比','评测','Sway','manus','Cursor','Claude Code') },
  @{ n='图像视频生成'; kw=@('图片','绘画','生图','视频','动漫','写真','海报','画风','分镜','数字人','抠图','配音','照片','图像','即梦','风格','Logo','logo','绘图','画面','镜头','人物图') },
  @{ n='知识解释与学习'; kw=@('含义','是什么','为什么','解释','历史','人物','诗词','翻译','英语','概念','原理','区别','大白话','科普','研究','死因','朝代','原因','是否','结局','导演','关系','大脑','规定','情况','咨询','探讨','讨论','标准','逻辑') },
  @{ n='技术排障与工具'; kw=@('电脑','卡顿','安装','软件','报错','命令','PowerShell','Vue','Python','Windows','浏览器','网络','硬盘','驱动','端口','Docker','数据库','SQL','Excel','Word','PPT','网址','密码','快捷键','设置','盘','内存','显卡','文件','文件夹','系统','账号','注册','下载','清理','进程','env','npm','git配置') },
  @{ n='生活与消费'; kw=@('推荐','好吃','餐厅','旅游','价格','手机','鞋','眼镜','医保','医院','路线','天气','公交','怎么去','多少','购买','对比哪','酒店','机票') }
)

$rows = @()
foreach ($line in [IO.File]::ReadAllLines($idx, [Text.Encoding]::UTF8)) {
  if ([string]::IsNullOrWhiteSpace($line)) { continue }
  $o = $line | ConvertFrom-Json
  if ($o.skipped) { $o | Add-Member -NotePropertyName cluster -NotePropertyValue 'skipped' -Force; $rows += $o; continue }
  $t = [string]$o.title
  $hit = '其他·未归类'
  foreach ($r in $rules) {
    foreach ($k in $r.kw) { if ($t -like "*$k*") { $hit = $r.n; break } }
    if ($hit -ne '其他·未归类') { break }
  }
  $o | Add-Member -NotePropertyName cluster -NotePropertyValue $hit -Force
  $rows += $o
}

$sb = New-Object System.Text.StringBuilder
foreach ($o in $rows) { [void]$sb.AppendLine(($o | ConvertTo-Json -Compress -Depth 6)) }
Write-FileUtf8Atomic -Path $idx -Text $sb.ToString()

$live = @($rows | Where-Object { -not $_.skipped })
$md = New-Object System.Text.StringBuilder
[void]$md.AppendLine('# 对话地图（L1 聚类视图）')
[void]$md.AppendLine('')
[void]$md.AppendLine(('生成时间：' + (Get-Date).ToString('yyyy-MM-dd HH:mm') + '　｜　依据：01-索引/conversations.jsonl 的 cluster 字段（按标题关键词规则聚类）'))
[void]$md.AppendLine('')
[void]$md.AppendLine(('有效会话：' + $live.Count + ' 条（已排除项目会话与自指会话）。分档口径：A=优先提炼 / B=标准提炼 / C=精简提炼。**A、B、C 三档全部拉取全文，不因档位跳过拉取。**'))
[void]$md.AppendLine('')
[void]$md.AppendLine('| 簇 | 条数 | A | B | C | 时间跨度 |')
[void]$md.AppendLine('|---|---|---|---|---|---|')
foreach ($g in ($live | Group-Object cluster | Sort-Object Count -Descending)) {
  $a = @($g.Group | Where-Object tier -eq 'A').Count
  $b = @($g.Group | Where-Object tier -eq 'B').Count
  $c = @($g.Group | Where-Object tier -eq 'C').Count
  $d = @($g.Group | Sort-Object created_at)
  if ($d.Count -gt 0) { $span = ([datetime]$d[0].created_at).ToString('yyyy-MM') + ' ~ ' + ([datetime]$d[-1].created_at).ToString('yyyy-MM') } else { $span = '-' }
  [void]$md.AppendLine(('| ' + $g.Name + ' | ' + $g.Count + ' | ' + $a + ' | ' + $b + ' | ' + $c + ' | ' + $span + ' |'))
}
[void]$md.AppendLine('')
[void]$md.AppendLine('## 各簇代表作（标题仅作检索线索，不代表价值判断；优先 A 档、按时间倒序）')
foreach ($g in ($live | Group-Object cluster | Sort-Object Count -Descending)) {
  [void]$md.AppendLine('')
  [void]$md.AppendLine(('### ' + $g.Name + '（' + $g.Count + ' 条）'))
  $rep = $g.Group | Sort-Object @{E={ $_.tier -ne 'A' }}, @{E={ [datetime]$_.created_at }; Descending=$true } | Select-Object -First 12
  foreach ($r in $rep) { [void]$md.AppendLine(('- ' + ([datetime]$r.created_at).ToString('yyyy-MM-dd') + '　' + $r.title + '　`' + $r.conversation_id + '`')) }
}
Write-FileUtf8Atomic -Path (Join-Path $OutDir '01-索引\对话地图.md') -Text $md.ToString()
Write-Output ('clusters=' + @($live | Group-Object cluster).Count + ' live=' + $live.Count)
