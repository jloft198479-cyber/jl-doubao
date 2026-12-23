# triage.ps1 —— L1 分级 + 同步生成各档拉取队列（修复旧版不生成 queue_*.txt、队列漏 A 档 20 条的问题）
# 注意：分级只决定提炼优先级与展示顺序，绝不用于砍拉取范围（A/B/C 全部拉全文）。
param([Parameter(Mandatory=$true)][string]$OutDir)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
$jsonl = Join-Path $OutDir '01-索引\conversations.jsonl'
$stDir = Join-Path $OutDir '04-状态'
New-Item -ItemType Directory -Force -Path $stDir | Out-Null

$kwA = '方案|设计|复盘|调研|对比|评估|为什么|怎么|优化|教程|框架|思路|分析|踩坑|提示词|脚本|课程|规划|报告|拆解|总结|梳理|创作|撰写|大纲|策略|方法论|工作流|配置|部署|排查|故障|报错|搭建|改造|迁移|整理|研究|案例|商业模式|增长|运营|直播|财报|数据|访谈|提纲|拆书|解读|学习|入门|教学|模板|文案|口播|选题|定位|系统|流程|预设|参数|技巧|方法'
$kwC = '查询|在哪|位置|地址|路线|公交|地铁|动车|车票|收费|天气|气温|是谁|扮演者|演员|是什么意思|的意思|英文名|取名|造句|字怎么写|字体|多少钱|价格|推荐.{0,6}(鼠标|键盘|网盘|浏览器|插件|显卡|内存|手机|硬盘|电脑)|^介绍|介绍$|国籍|生日|身高|演过|歌词|对联|对句|诗句|诗词|成语|解释|含义|是什么$|谁|哪一年|年代|区别$|前.*网盘|下载|安装|卸载|设置|怎么用|如何用|能否|是不是|吗$'

$rows = @()
foreach ($l in [IO.File]::ReadAllLines($jsonl, [Text.Encoding]::UTF8)) {
  if (-not $l.Trim()) { continue }
  $r = $l | ConvertFrom-Json
  $t = [string]$r.title
  if ($r.skipped) { $tier = 'skip' }
  elseif ($t -and ($t -match $kwC) -and -not ($t -match '方案|系统|流程|方法论|复盘|脚本|提示词|模板|框架')) { $tier = 'C' }
  elseif ($t -and ($t -match $kwA)) { $tier = 'A' }
  else { $tier = 'B' }
  $rec = [ordered]@{ conversation_id=$r.conversation_id; title=$t; created_at=$r.created_at; latest_message_at=$r.latest_message_at; project_id=$r.project_id; project_name=$r.project_name; skipped=$r.skipped; tier=$tier }
  if ($null -ne $r.PSObject.Properties['cluster']) { $rec.cluster = $r.cluster }
  $rows += [pscustomobject]$rec
}
Write-FileUtf8Atomic -Path $jsonl -Text ((($rows | ForEach-Object { $_ | ConvertTo-Json -Compress -Depth 4 }) -join "`n") + "`n")
$csv = Join-Path $OutDir '01-索引\conversations.csv'
$rows | Export-Csv -LiteralPath $csv -NoTypeInformation -Encoding utf8BOM

# 按 tier 直接生成完整队列（保证队列总和 = 全部非 skipped 会话，不漏一条）
foreach ($t in @('a', 'b', 'c')) {
  $ids = @($rows | Where-Object { -not $_.skipped -and $_.tier -eq $t.ToUpper() } | ForEach-Object { [string]$_.conversation_id })
  Write-FileUtf8Atomic -Path (Join-Path $stDir ("queue_{0}.txt" -f $t)) -Text (($ids -join "`n") + $(if ($ids.Count) { "`n" } else { '' }))
}
# 兼容历史 p1/p2/p3 流：把完整 A 档轮询均分为 3 份，保证 p1+p2+p3 并集 == A 全集
$aIds = @($rows | Where-Object { -not $_.skipped -and $_.tier -eq 'A' } | ForEach-Object { [string]$_.conversation_id })
for ($i = 0; $i -lt 3; $i++) {
  $sub = New-Object System.Collections.ArrayList
  for ($j = $i; $j -lt $aIds.Count; $j += 3) { [void]$sub.Add($aIds[$j]) }
  $tag = "p$($i + 1)"
  Write-FileUtf8Atomic -Path (Join-Path $stDir ("queue_{0}.txt" -f $tag)) -Text (($sub -join "`n") + $(if ($sub.Count) { "`n" } else { '' }))
}

Write-Output ("A=" + @($rows | Where-Object tier -eq 'A').Count + " B=" + @($rows | Where-Object tier -eq 'B').Count + " C=" + @($rows | Where-Object tier -eq 'C').Count + " skip=" + @($rows | Where-Object tier -eq 'skip').Count + " queues_written=queue_a/queue_b/queue_c + queue_p1..p3(互斥且并为A)")
