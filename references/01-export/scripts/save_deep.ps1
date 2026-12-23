# save_deep.ps1 —— 长会话回翻页落盘（判据：seq_max < cursor；读取 tool-results 转存文件；绝不覆盖主快照为更小范围）
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$ItemsFile,
  [string]$Tag = 'deep',
  [int]$TimeoutSec = 30,
  [string]$TrajRoot,
  [string]$TrajFile,
  [double]$RecentMinutes = 60
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
Set-Utf8Console
Assert-CloudPullAllowed $OutDir
$snapDir = Join-Path $OutDir '02-原始快照'
New-Item -ItemType Directory -Force -Path $snapDir | Out-Null
if (-not $ItemsFile) { $ItemsFile = Join-Path $OutDir '04-状态\batch_deep.tsv' }
if (-not (Test-Path -LiteralPath $ItemsFile)) { throw "清单不存在: $ItemsFile" }

$items = @()
foreach ($l in [IO.File]::ReadAllLines($ItemsFile, [Text.Encoding]::UTF8)) {
  if (-not $l.Trim()) { continue }
  $p = $l -split "`t"
  if ($p.Count -lt 2) { continue }
  $cur = 0
  if ([int]::TryParse($p[1].Trim(), [ref]$cur)) {
    $items += [pscustomobject]@{ Cid = $p[0].Trim(); Cursor = $cur; Title = $(if ($p.Count -gt 2) { $p[2] } else { '' }) }
  }
}
if ($items.Count -eq 0) { Write-Output 'SUMMARY present=0 new=0 already=0 missing=0 (no items)'; exit 0 }

function Test-ItemDone($it) {
  foreach ($r in (Get-SnapshotRanges -SnapDir $snapDir -Cid $it.Cid)) { if ($r.Max -lt $it.Cursor) { return $true } }
  return $false
}

$doneAtStart = @{}
foreach ($it in $items) { $doneAtStart["$($it.Cid)|$($it.Cursor)"] = (Test-ItemDone $it) }
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$savedNew = @{}
while ($true) {
  $pending = @($items | Where-Object { -not (Test-ItemDone $_) })
  if ($pending.Count -eq 0) { break }
  $pendIds = @($pending | ForEach-Object { $_.Cid } | Select-Object -Unique)
  foreach ($data in (Read-TrajectoryPayloads -TrajRoot $TrajRoot -TrajFile $TrajFile -WantCids $pendIds -RecentMinutes $RecentMinutes)) {
    $cid = [string]$data.conversation.id
    if ($cid -notin $pendIds) { continue }
    $r = Write-ConversationPayload -Data $data -SnapDir $snapDir
    if ($r) {
      $savedNew["$cid|$($r.File)"] = $true
      Write-Output ("SAVED {0} -> {1} ({2} seq {3}-{4})" -f $cid, $r.File, $r.Action, $r.SeqMin, $r.SeqMax)
    }
  }
  if (@($items | Where-Object { -not (Test-ItemDone $_) }).Count -eq 0) { break }
  if ((Get-Date) -ge $deadline) { break }
  Start-Sleep -Milliseconds 1500
}

$missing = @($items | Where-Object { -not (Test-ItemDone $_) })
foreach ($m in $missing) { Write-Output ("MISSING " + $m.Cid + " cursor=" + $m.Cursor) }
$presentCount = $items.Count - $missing.Count
$alreadyCnt = @($items | Where-Object { $doneAtStart["$($_.Cid)|$($_.Cursor)"] }).Count
Write-Output ("SUMMARY present=" + $presentCount + " new=" + ($presentCount - $alreadyCnt) + " already=" + $alreadyCnt + " missing=" + $missing.Count)
if ($missing.Count -gt 0) {
  Write-Output 'HINT: 确认调用参数带了清单里的 cursor；若结果过大已自动读转存文件，仍缺可降 turn_limit 重拉（游标链可平滑接续）。'
  exit 2
}
exit 0
