# check.ps1 —— 真体检：一致性 + live 覆盖率 + 真实回翻到底率（按每会话最早页 has_more）+ 全量页截断统计
# 参数：
#   -IdsFile <文件>   额外验收某批 id 是否全部落主快照
#   -AllowPartial     拉取中途查看进度时使用（不因队列未拉完而 exit 1）；收尾验收绝不加此开关
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$IdsFile,
  [switch]$AllowPartial
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
$fail = @()
$idxPath    = Join-Path $OutDir '01-索引\conversations.jsonl'
$snapDir    = Join-Path $OutDir '02-原始快照'
$ledgerPath = Join-Path $OutDir '04-状态\ledger.jsonl'
$stDir      = Join-Path $OutDir '04-状态'

$idx = @()
foreach ($l in [IO.File]::ReadAllLines($idxPath, [Text.Encoding]::UTF8)) { if ($l.Trim()) { $idx += ($l | ConvertFrom-Json) } }
$live = @($idx | Where-Object { -not $_.skipped })
$idSet = @{}; foreach ($o in $idx) { $idSet[[string]$o.conversation_id] = $o }
$exSet = @{}; foreach ($e in (Get-MergedExcludeIds -OutDir $OutDir -ExcludeIds '')) { $exSet[$e] = $true }

$snaps = @(Get-ChildItem -LiteralPath $snapDir -Filter '*.json' -ErrorAction SilentlyContinue)
$main = @(); $pages = @(); $broken = 0; $mismatch = 0
$byCid = @{}
foreach ($f in $snaps) {
  $isPage = $f.BaseName -match '__'
  if ($isPage) { $pages += $f } else { $main += $f }
  try { $j = [IO.File]::ReadAllText($f.FullName, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop } catch { $broken++; continue }
  $cid = [string]$j.conversation.id
  if (-not $isPage -and $cid -ne $f.BaseName) { $mismatch++ }
  $seqs = @($j.turns | ForEach-Object { [int]$_.sequence })
  if ($seqs.Count -gt 0) {
    if (-not $byCid.ContainsKey($cid)) { $byCid[$cid] = New-Object System.Collections.ArrayList }
    [void]$byCid[$cid].Add([pscustomobject]@{ min=($seqs | Measure-Object -Minimum).Minimum; max=($seqs | Measure-Object -Maximum).Maximum; more=[bool]$j.page.has_more })
  }
}
$have = @{}; foreach ($f in $main) { $have[$f.BaseName] = $true }

# 真实回翻状态：以「该会话所有快照中 seq_min 最小的那一份」是否 has_more 判定是否翻到最早
$notBottom = New-Object System.Collections.ArrayList
$notBottomExcluded = New-Object System.Collections.ArrayList
foreach ($cid in $byCid.Keys) {
  $earliest = $byCid[$cid] | Sort-Object min | Select-Object -First 1
  if ($earliest.more) {
    if ($exSet.ContainsKey($cid)) { [void]$notBottomExcluded.Add($cid) } else { [void]$notBottom.Add($cid) }
  }
}
# 跨全部主+回翻快照统计截断 item（去重 turn/item 无需：item_id 全局唯一，但同 turn 跨文件重叠可能重复计数，这里按 item_id 去重）
$truncItems = @{}
foreach ($f in $snaps) {
  try { $j = [IO.File]::ReadAllText($f.FullName, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop } catch { continue }
  foreach ($t in @($j.turns)) { foreach ($it in @($t.items)) { if ($it -and $it.truncated -eq $true) { $k = if ($it.item_id) { [string]$it.item_id } else { "$cid|$($t.sequence)|$($it.content)" }; $truncItems[$k] = $true } } }
}

$led = @(); $ledFiles = @{}; $ledMissingSnap = 0
if (Test-Path -LiteralPath $ledgerPath) {
  foreach ($l in [IO.File]::ReadAllLines($ledgerPath, [Text.Encoding]::UTF8)) {
    if (-not $l.Trim()) { continue }
    $r = $l | ConvertFrom-Json; $led += $r
    $fn = if ($r.file) { [string]$r.file } else { ([string]$r.conversation_id) + '.json' }
    $ledFiles[$fn] = $true
    if (-not (Test-Path -LiteralPath (Join-Path $snapDir $fn))) { $ledMissingSnap++ }
  }
}
$allSnapFiles = @{}; foreach ($f in $snaps) { $allSnapFiles[$f.Name] = $true }
$snapNoLedger = @($allSnapFiles.Keys | Where-Object { -not $ledFiles[$_] }).Count
$unknownOrphan = @($main | Where-Object { -not $idSet[$_.BaseName] }).Count
$skippedWithSnap = @($main | Where-Object { $idSet[$_.BaseName] -and $idSet[$_.BaseName].skipped }).Count

$liveMissing = @($live | Where-Object { -not $have[[string]$_.conversation_id] })
Write-Output ("[一致性] 索引 总=" + $idx.Count + " live=" + $live.Count + " | 快照 主=" + $main.Count + " 回翻页=" + $pages.Count + " 损坏=" + $broken + " id不符=" + $mismatch + " 索引外未知id=" + $unknownOrphan + " 已标记跳过但有快照=" + $skippedWithSnap)
Write-Output ("[一致性] 账本 行=" + $led.Count + " 缺快照=" + $ledMissingSnap + " 缺账本=" + $snapNoLedger)
Write-Output ("[覆盖] live主快照 " + ($live.Count - $liveMissing.Count) + "/" + $live.Count + " 未拉=" + $liveMissing.Count)
foreach ($t in @('A', 'B', 'C')) {
  $sub = @($live | Where-Object tier -eq $t)
  $d = @($sub | Where-Object { $have[[string]$_.conversation_id] }).Count
  Write-Output ("[覆盖] $t 档 " + $d + "/" + $sub.Count + " 未拉=" + ($sub.Count - $d))
}
Write-Output ("[深度] 已翻到底(最早页 has_more=false)会话=" + (@($byCid.Keys).Count - $notBottom.Count - $notBottomExcluded.Count) + " | 待回翻(非排除)=" + $notBottom.Count + " | 用户已拍板放弃回翻=" + $notBottomExcluded.Count + $(if ($notBottomExcluded.Count) { " (" + ($notBottomExcluded -join ',') + ")" } else { '' }))
Write-Output ("[截断] 全量(主+回翻、按 item_id 去重) truncated 消息项=" + $truncItems.Count + "（接口超长截断，如实保留，不计失败）")
foreach ($q in (Get-ChildItem -LiteralPath $stDir -Filter 'queue_*.txt' -ErrorAction SilentlyContinue | Where-Object Name -notlike 'queue_deep*' | Sort-Object Name)) {
  $qids = @([IO.File]::ReadAllLines($q.FullName, [Text.Encoding]::UTF8) | Where-Object { $_.Trim() })
  $d = @($qids | Where-Object { $have[$_] }).Count
  Write-Output ("[队列] " + $q.BaseName + " " + $d + "/" + $qids.Count)
}

if ($broken -gt 0) { $fail += "损坏快照 $broken" }
if ($mismatch -gt 0) { $fail += "文件名/id 不符 $mismatch" }
if ($ledMissingSnap -gt 0) { $fail += "账本指向缺失快照 $ledMissingSnap" }
if ($snapNoLedger -gt 0) { $fail += "快照缺账本 $snapNoLedger（跑 sync.ps1 重建）" }
if ($unknownOrphan -gt 0) { $fail += "索引外未知快照 $unknownOrphan" }
if (-not $AllowPartial) {
  if ($liveMissing.Count -gt 0) { $fail += "live 主快照缺 $($liveMissing.Count) 条" }
  if ($notBottom.Count -gt 0) { $fail += "$($notBottom.Count) 个会话最早页仍 has_more=true（未回翻到底）" }
}
if ($IdsFile) {
  if (-not (Test-Path -LiteralPath $IdsFile)) { $fail += "验收清单不存在: $IdsFile" }
  else {
    $expect = @([IO.File]::ReadAllLines($IdsFile, [Text.Encoding]::UTF8) | Where-Object { $_.Trim() })
    $missing = @($expect | Where-Object { -not $have[$_] })
    Write-Output ("[本批] 应到=" + $expect.Count + " 已到=" + ($expect.Count - $missing.Count) + " 缺失=" + $missing.Count)
    if ($missing.Count -gt 0) { Write-Output ("[本批] 缺失 id: " + ($missing -join ', ')); $fail += "本批 $($missing.Count) 条未落盘" }
  }
}

if ($fail.Count -gt 0) { Write-Output ("CHECK: FAIL -> " + ($fail -join '; ')); exit 1 }
Write-Output "CHECK: PASS"
exit 0
