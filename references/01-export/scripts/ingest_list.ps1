# ingest_list.ps1 —— L0：把 im_list_conversations 的多页返回合并写入 01-索引/conversations.jsonl
# 支持信封嵌套、多页累积、游标记录；selfIds / skipProjects 从 04-状态/config.json 读取，可用参数覆盖。
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$Traj,
  [string]$TrajRoot,
  [string]$SelfIds = '',
  [string]$SkipSelfTitlePattern
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
Set-Utf8Console
Assert-CloudPullAllowed $OutDir
$cfg = Get-ProjectConfig $OutDir

$idxDir = Join-Path $OutDir '01-索引'
New-Item -ItemType Directory -Force -Path $idxDir | Out-Null
$jsonl = Join-Path $idxDir 'conversations.jsonl'
$log = Join-Path $OutDir '04-状态\run.log'
$utf8 = New-Object System.Text.UTF8Encoding($false)

$have = @{}
$existingLines = @()
if (Test-Path -LiteralPath $jsonl) {
  foreach ($l in [IO.File]::ReadAllLines($jsonl, [Text.Encoding]::UTF8)) {
    if ($l.Trim()) { $o = $l | ConvertFrom-Json; $have[[string]$o.conversation_id] = $true; $existingLines += $l }
  }
}

if ($Traj) { $trajFile = $Traj } else { $trajFile = '' }
if (-not $TrajRoot -and -not $trajFile) { $TrajRoot = Get-SessionRoot }

# 不用 --tool 限定死（兼容直连或 execute_defer_tool），trace_reader 已统一处理两种形式
Set-Utf8Console
$py = Join-Path $PSScriptRoot 'trace_reader.py'
$argsList = @('-B', '-X', 'utf8', $py, '--tool', 'im_list_conversations')
if ($trajFile) { $argsList += @('--traj-file', $trajFile) } else { $argsList += @('--traj-root', $TrajRoot) }
$rawLines = & python @argsList 2>$null
$pages = @()
foreach ($l in @($rawLines)) {
  if (-not "$l".Trim()) { continue }
  try { $w = "$l" | ConvertFrom-Json -ErrorAction Stop; if ($w.data.conversations) { $pages += $w.data } } catch {}
}
if ($pages.Count -eq 0) { Write-Output 'NO_PAYLOAD'; exit 1 }

$selfSet = @{}
foreach ($x in @($cfg.selfIds)) { if ("$x".Trim()) { $selfSet["$x".Trim()] = $true } }
foreach ($x in ($SelfIds -split ',')) { if ($x.Trim()) { $selfSet[$x.Trim()] = $true } }
if (-not $PSBoundParameters.ContainsKey('SkipSelfTitlePattern')) { $SkipSelfTitlePattern = [string]$cfg.skipSelfTitlePattern }

$added = 0
$newRows = @()
$lastPage = $pages[-1]
foreach ($page in $pages) {
  foreach ($c in $page.conversations) {
    $cid = [string]$c.conversation_id
    if (-not $cid -or $have.ContainsKey($cid)) { continue }
    $skip = ''
    $hasProj = ($null -ne $c.PSObject.Properties['project_id'] -and $c.project_id)
    if ($cfg.skipProjects -and $hasProj) { $skip = 'project' }
    elseif ($selfSet.ContainsKey($cid) -or ($SkipSelfTitlePattern -and $c.title -match $SkipSelfTitlePattern)) { $skip = 'self' }
    $rec = [ordered]@{
      conversation_id = $cid
      title = $c.title
      created_at = $c.created_at
      latest_message_at = $c.latest_message_at
      project_id = if ($null -ne $c.PSObject.Properties['project_id']) { $c.project_id } else { $null }
      project_name = if ($null -ne $c.PSObject.Properties['project_name']) { $c.project_name } else { $null }
      skipped = $skip
    }
    $newRows += ($rec | ConvertTo-Json -Compress -Depth 5)
    $have[$cid] = $true
    $added++
  }
}
if ($newRows.Count -gt 0) {
  $allText = (($existingLines + $newRows) -join "`n") + "`n"
  Write-FileUtf8Atomic -Path $jsonl -Text $allText
}
$total = $have.Count
$hasMore = [bool]$lastPage.has_more
if (-not (Test-Path -LiteralPath (Split-Path $log -Parent))) { New-Item -ItemType Directory -Force -Path (Split-Path $log -Parent) | Out-Null }
[IO.File]::AppendAllText($log, ("{0}  [L0] pages={1} +{2} total={3} has_more={4}`n" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $pages.Count, $added, $total, $hasMore), $utf8)
$stateFile = Join-Path $OutDir '04-状态\cursor.json'
Write-FileUtf8Atomic -Path $stateFile -Text ([ordered]@{ next_cursor = $lastPage.next_cursor; has_more = $hasMore; pages_merged = $pages.Count; total = $total; updated_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') } | ConvertTo-Json -Compress)
Write-Output "pages=$($pages.Count) added=$added total=$total has_more=$hasMore next_cursor=$($lastPage.next_cursor)"
