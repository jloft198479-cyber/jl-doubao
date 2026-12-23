# save_batch.ps1 —— 主快照落盘（增量时间窗扫描轨迹 + 自动读取 tool-results 转存文件；无共享偏移）
# 验收判据唯一：本批每个 id 的 02-原始快照/<id>.json 存在。missing=0 才算过，失败写 failed_<tag>.txt 并 exit 2。
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$Tag,
  [string]$IdsFile,
  [string[]]$Ids,
  [int]$TimeoutSec = 30,
  [string]$TrajRoot,
  [string]$TrajFile,
  [double]$RecentMinutes = 60,
  [switch]$WriteFailedFile
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
Set-Utf8Console
Assert-CloudPullAllowed $OutDir
$snapDir = Join-Path $OutDir '02-原始快照'
New-Item -ItemType Directory -Force -Path $snapDir | Out-Null

$want = New-Object 'System.Collections.Generic.HashSet[string]'
if ($IdsFile -and (Test-Path -LiteralPath $IdsFile)) {
  foreach ($l in [IO.File]::ReadAllLines($IdsFile, [Text.Encoding]::UTF8)) { if ($l.Trim()) { [void]$want.Add($l.Trim()) } }
}
if ($Ids) { foreach ($part in $Ids) { foreach ($i in ("$part" -split '[,;\s]+')) { if ($i.Trim()) { [void]$want.Add($i.Trim()) } } } }
if ($want.Count -eq 0) { Write-Output 'SUMMARY present=0 new=0 already=0 missing=0 (no ids)'; return }

function Test-MainSaved([string]$Cid) { Test-Path -LiteralPath (Join-Path $snapDir ("$Cid.json")) }

$deadline = (Get-Date).AddSeconds($TimeoutSec)
$savedNow = @{}
while ($true) {
  $missing = @($want | Where-Object { -not (Test-MainSaved $_) })
  if ($missing.Count -eq 0) { break }
  foreach ($data in (Read-TrajectoryPayloads -TrajRoot $TrajRoot -TrajFile $TrajFile -WantCids $missing -RecentMinutes $RecentMinutes)) {
    $cid = [string]$data.conversation.id
    if (Test-MainSaved $cid) { continue }
    $r = Write-ConversationPayload -Data $data -SnapDir $snapDir
    if ($r) { $savedNow[$cid] = $r.File; Write-Output ("SAVED {0} -> {1} ({2} seq {3}-{4})" -f $cid, $r.File, $r.Action, $r.SeqMin, $r.SeqMax) }
  }
  if (@($want | Where-Object { -not (Test-MainSaved $_) }).Count -eq 0) { break }
  if ((Get-Date) -ge $deadline) { break }
  Start-Sleep -Milliseconds 1500
}

$missingFinal = @($want | Where-Object { -not (Test-MainSaved $_) })
foreach ($m in $missingFinal) { Write-Output ("MISSING " + $m) }
$already = $want.Count - $missingFinal.Count - $savedNow.Count
Write-Output ("SUMMARY present=" + ($want.Count - $missingFinal.Count) + " new=" + $savedNow.Count + " already=" + $already + " missing=" + $missingFinal.Count)
if ($missingFinal.Count -gt 0) {
  $hintDir = if ($Tag) { Join-Path $OutDir ("04-状态\failed_{0}.txt" -f $Tag) } else { $null }
  if ($hintDir) { [IO.File]::AppendAllText($hintDir, (($missingFinal -join "`n") + "`n"), $script:Utf8NoBom) }
  Write-Output 'HINT: 确认取数由主 Agent / Organizer（m_* / o_*）亲自调用；若结果很大，本脚本已自动读 tool-results 转存文件，仍缺可降 turn_limit 重拉。'
  exit 2
}
exit 0
