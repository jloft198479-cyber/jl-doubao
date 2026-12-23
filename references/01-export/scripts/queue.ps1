# queue.ps1 —— 待拉清单生成器（队列派生自索引与磁盘快照，天然幂等）
# 用法：
#   queue.ps1 -OutDir <项目根> -Status
#   queue.ps1 -OutDir <项目根> -Tag a -Top 10 -IdsOnly     # 写 batch_a.txt（本批）与 pending_a.txt（全部剩余）
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$Tag,
  [int]$Top = 0,
  [switch]$Status,
  [switch]$Deep,
  [switch]$IdsOnly,
  [string]$ExcludeIds = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
$idxPath = Join-Path $OutDir '01-索引\conversations.jsonl'
$snapDir = Join-Path $OutDir '02-原始快照'
$stDir   = Join-Path $OutDir '04-状态'
New-Item -ItemType Directory -Force -Path $stDir | Out-Null

$have = @{}
foreach ($f in Get-ChildItem -LiteralPath $snapDir -Filter '*.json' -ErrorAction SilentlyContinue) {
  if ($f.BaseName -notmatch '__') { $have[$f.BaseName] = $true }
}
$idx = @{}
foreach ($l in [IO.File]::ReadAllLines($idxPath, [Text.Encoding]::UTF8)) {
  if ($l.Trim()) { $o = $l | ConvertFrom-Json; $idx[[string]$o.conversation_id] = $o }
}

if ($Status) {
  $liveAll = @($idx.Values | Where-Object { -not $_.skipped })
  $liveDone = @($liveAll | Where-Object { $have[[string]$_.conversation_id] })
  Write-Output ("索引总条目=" + $idx.Count + " 有效(live)=" + $liveAll.Count + " 已入库主快照=" + $have.Count + " live已覆盖=" + $liveDone.Count + " live待拉=" + ($liveAll.Count - $liveDone.Count))
  foreach ($t in @('A', 'B', 'C')) {
    $sub = @($liveAll | Where-Object tier -eq $t)
    $done = @($sub | Where-Object { $have[[string]$_.conversation_id] })
    Write-Output ("{0}档: 总={1} 已入库={2} 待拉={3}" -f $t, $sub.Count, $done.Count, ($sub.Count - $done.Count))
  }
  return
}

if ($Deep) {
  $rows = @(Get-DeepQueueRows -OutDir $OutDir -ExcludeIds $ExcludeIds)
  $exCnt = (Get-MergedExcludeIds -OutDir $OutDir -ExcludeIds $ExcludeIds).Count
  Write-FileUtf8Atomic -Path (Join-Path $stDir 'queue_deep.tsv') -Text (($rows -join "`n") + $(if ($rows.Count) { "`n" } else { '' }))
  if ($rows.Count -eq 0) { Write-Output 'DEEP_QUEUE_EMPTY'; return }
  if ($Top -gt 0) {
    $sel = @($rows | Select-Object -First $Top)
    Write-FileUtf8Atomic -Path (Join-Path $stDir 'batch_deep.tsv') -Text (($sel -join "`n") + "`n")
    Write-Output ("# deep_queue=" + $rows.Count + " batch=" + $sel.Count + " (excludeIds生效数=" + $exCnt + ")")
    $sel
  } else {
    Write-Output ("deep_queue=" + $rows.Count)
    $rows
  }
  return
}

if ($Tag) {
  $q = Join-Path $stDir ("queue_" + $Tag + ".txt")
  if (Test-Path -LiteralPath $q) {
    $ids = @([IO.File]::ReadAllLines($q, [Text.Encoding]::UTF8) | Where-Object { $_.Trim() })
  } elseif ($Tag.ToLower() -in @('a', 'b', 'c')) {
    $ids = @($idx.Values | Where-Object { -not $_.skipped -and $_.tier -eq $Tag.ToUpper() } | ForEach-Object { [string]$_.conversation_id } | Sort-Object)
  } else {
    throw "队列不存在: $q"
  }
  $ex = Get-MergedExcludeIds -OutDir $OutDir -ExcludeIds $ExcludeIds
  $exSet = @{}; foreach ($e in $ex) { $exSet[$e] = $true }
  $pending = @($ids | Where-Object { -not $have[$_] -and -not $exSet.ContainsKey($_) })
  Write-FileUtf8Atomic -Path (Join-Path $stDir ("pending_" + $Tag + ".txt")) -Text (($pending -join "`n") + $(if ($pending.Count) { "`n" } else { '' }))
  $take = if ($Top -gt 0) { [math]::Min($Top, $pending.Count) } else { $pending.Count }
  $selected = if ($take -gt 0) { @($pending | Select-Object -First $take) } else { @() }
  # 每次取批都写 batch_<tag>.txt（本批），pending_<tag>.txt 始终是全部剩余，语义不再漂移
  Write-FileUtf8Atomic -Path (Join-Path $stDir ("batch_" + $Tag + ".txt")) -Text (($selected -join "`n") + $(if ($selected.Count) { "`n" } else { '' }))
  if ($IdsOnly) { $selected } else { Write-Output ("# tag=$Tag 队列=" + $ids.Count + " 待拉=" + $pending.Count + " 本批=" + $selected.Count + " -> batch_" + $Tag + ".txt"); $selected }
  return
}

Write-Output '用法: -OutDir <项目根> -Status | -Tag <a|b|c|p1..> [-Top N] [-IdsOnly] | -Deep [-Top N] [-ExcludeIds 逗号分隔]'
