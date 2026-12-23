# lib.ps1 —— L0–L2 拉取公共函数（单一真源；同目录脚本 dot-source 本文件）
# 禁止在本文件写死具体项目路径或用户名。项目路径一律由 -OutDir 传入。
$script:Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$script:LibDir = $PSScriptRoot

function Set-Utf8Console {
  try {
    [Console]::OutputEncoding = $script:Utf8NoBom
    $OutputEncoding = $script:Utf8NoBom
  } catch {}
  $env:PYTHONIOENCODING = 'utf-8'
}

function Resolve-ProjectOutDir {
  param([string]$OutDir)
  if (-not $OutDir) { $OutDir = $env:DOUBAO_KB_PROJECT }
  if (-not $OutDir) { throw '必须指定 -OutDir（项目根目录，例如含 01-索引、02-原始快照 的目录）' }
  return (Resolve-Path -LiteralPath $OutDir -ErrorAction Stop).Path
}

function Assert-CloudPullAllowed {
  param([string]$OutDir)
  $p = Join-Path $OutDir '04-状态\config.json'
  if (Test-Path -LiteralPath $p) {
    try { $raw = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop } catch { $raw = $null }
    if ($raw -and ($raw.PSObject.Properties.Name -contains 'cloudCleared') -and ($raw.cloudCleared -eq $true)) {
      Write-Output 'BLOCKED_CLOUD_CLEARED: 当前项目 04-状态/config.json 标记 cloudCleared=true（用户已手动清空云端会话，本地快照为唯一原始数据源）。严禁对本项目执行云端拉取/落盘/索引或账本重建脚本，以防空云端数据覆盖本地孤本。只读体检请用 check.ps1；本地提炼/重抽请走 02-distill 子技能（l3_digest/l3_apply 等）。如用户确需为后续新产生的会话重新开放拉取，须由用户本人明确确认后修改 config.json。'
      exit 3
    }
  }
}

function Get-ProjectConfig {
  param([string]$OutDir)
  $cfg = [ordered]@{
    excludeIds             = @()
    selfIds                = @()
    skipSelfTitlePattern   = '豆包会话整理|豆包对话管理'
    skipProjects           = $true
    defaultTurnLimit       = 20
    batchSize              = 10
  }
  $p = Join-Path $OutDir '04-状态\config.json'
  if (Test-Path -LiteralPath $p) {
    try {
      $j = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
      foreach ($k in @($cfg.Keys)) {
        if ($j.PSObject.Properties.Name -contains $k -and $null -ne $j.$k) { $cfg[$k] = $j.$k }
      }
    } catch { Write-Warning "config.json 解析失败，使用默认配置: $_" }
  }
  return $cfg
}

function Get-MergedExcludeIds {
  param([string]$OutDir, [string]$ExcludeIds)
  $cfg = Get-ProjectConfig $OutDir
  $set = @{}
  foreach ($x in @($cfg.excludeIds)) { if ($x -and "$x".Trim()) { $set["$x".Trim()] = $true } }
  foreach ($x in ($ExcludeIds -split ',')) { if ($x.Trim()) { $set[$x.Trim()] = $true } }
  return @($set.Keys)
}

function Get-SessionRoot {
  $base = Join-Path $env:LOCALAPPDATA 'Doubao\User Data\Default\.doubao\agent_mode\workspace\.sessions'
  return $base
}

# 调用同目录 trace_reader.py，返回解析后的对象序列
function Invoke-TraceReader {
  param(
    [string]$Tool = 'im_get_conversation_messages',
    [string[]]$WantCids,
    [string]$TrajRoot,
    [string]$TrajFile,
    [double]$RecentMinutes = 0
  )
  Set-Utf8Console
  $py = Join-Path $script:LibDir 'trace_reader.py'
  $argsList = @('-B', '-X', 'utf8', $py, '--tool', $Tool)
  if ($WantCids -and $WantCids.Count -gt 0) { $argsList += @('--cids', ($WantCids -join ',')) }
  if ($TrajFile) { $argsList += @('--traj-file', $TrajFile) }
  elseif ($TrajRoot) { $argsList += @('--traj-root', $TrajRoot) }
  if ($RecentMinutes -gt 0) { $argsList += @('--recent-minutes', "$RecentMinutes") }

  $lines = & python @argsList 2>$null
  foreach ($l in @($lines)) {
    if (-not $l -or -not "$l".Trim()) { continue }
    try {
      $wrap = "$l" | ConvertFrom-Json -ErrorAction Stop
      if ($wrap.data) { Write-Output $wrap.data }
    } catch { }
  }
}

# 解包任意形态的工具结果文本（供手工从 tool-results/*.txt 补写时调用）
function Get-PayloadText {
  param([string]$Raw, [int]$Depth = 0)
  if ($Depth -gt 8 -or [string]::IsNullOrWhiteSpace($Raw)) { return $null }
  $t = $Raw.Trim()
  if ($t -match '^<persisted-output>' -and $t -match 'Full output saved to:\s*([^\r\n]+\.txt)') {
    $sp = $Matches[1].Trim()
    if (Test-Path -LiteralPath $sp) { return Get-PayloadText ([IO.File]::ReadAllText($sp, [Text.Encoding]::UTF8)) ($Depth + 1) }
  }
  if ($t.StartsWith('{"schema_version":1')) { return $t }
  try { $o = $t | ConvertFrom-Json -ErrorAction Stop } catch { return $null }
  foreach ($prop in @('text', 'content')) {
    $v = $o.$prop
    if ($null -eq $v) { continue }
    if ($v -is [string]) { $r = Get-PayloadText $v ($Depth + 1); if ($r) { return $r } }
    else {
      foreach ($item in @($v)) {
        if ($item -is [string]) { $r = Get-PayloadText $item ($Depth + 1); if ($r) { return $r } }
        elseif ($item.text) { $r = Get-PayloadText ([string]$item.text) ($Depth + 1); if ($r) { return $r } }
      }
    }
  }
  return $null
}

function Get-SeqRange {
  param($Data)
  $seqs = @($Data.turns | ForEach-Object { [int]$_.sequence })
  if ($seqs.Count -eq 0) { return @(0, 0) }
  return @(($seqs | Measure-Object -Minimum).Minimum, ($seqs | Measure-Object -Maximum).Maximum)
}

function Write-FileUtf8Atomic {
  param([string]$Path, [string]$Text)
  $tmp = "$Path.tmp.$PID"
  [IO.File]::WriteAllText($tmp, $Text, $script:Utf8NoBom)
  Move-Item -LiteralPath $tmp -Destination $Path -Force
}

# 把会话 payload 写入快照目录：绝不覆盖更新的主快照，原子写入。
function Write-ConversationPayload {
  param($Data, [string]$SnapDir)
  if ($null -eq $Data -or $null -eq $Data.conversation) { return $null }
  $cid = [string]$Data.conversation.id
  if ([string]::IsNullOrWhiteSpace($cid) -or -not $Data.turns) { return $null }
  if (-not (Test-Path -LiteralPath $SnapDir)) { New-Item -ItemType Directory -Force -Path $SnapDir | Out-Null }

  $mm = Get-SeqRange $Data
  $newMin = [int]$mm[0]; $newMax = [int]$mm[1]
  $mainPath = Join-Path $SnapDir ("$cid.json")
  $target = $mainPath; $kind = 'main'

  if (Test-Path -LiteralPath $mainPath) {
    $ex = $null
    try { $ex = Get-Content -LiteralPath $mainPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop } catch { }
    if ($ex -and $ex.turns) {
      $mm2 = Get-SeqRange $ex
      $exMin = [int]$mm2[0]; $exMax = [int]$mm2[1]
      $exTurns = @($ex.turns).Count; $newTurns = @($Data.turns).Count
      $exMore = [bool]$ex.page.has_more; $newMore = [bool]$Data.page.has_more
      if ($newMax -lt $exMin) {
        # 严格早于主快照起点 → 独立回翻页
        $kind = 'page'
        $target = Join-Path $SnapDir ("{0}__{1}.json" -f $cid, $newMin)
        if (Test-Path -LiteralPath $target) { return $null }
      } elseif ($newMin -lt $exMin -and $newMax -ge $exMin) {
        # 跨界页（起点早于主快照、尾部与主快照重叠）→ 也存为独立页，绝不丢弃（读取时按 turn_id 合并去重）
        $kind = 'page'
        $target = Join-Path $SnapDir ("{0}__{1}.json" -f $cid, $newMin)
        if (Test-Path -LiteralPath $target) { return $null }
      } elseif (($newMax -gt $exMax) -or ($exMore -and -not $newMore -and $newMin -le $exMin -and $newMax -ge $exMax)) {
        $target = $mainPath   # 仅向更新的轮次扩展，或把未翻完的主页补全为到底页时才覆盖主快照
      } else {
        return $null
      }
    }
  }
  $jsonText = ($Data | ConvertTo-Json -Compress -Depth 100)
  Write-FileUtf8Atomic -Path $target -Text $jsonText
  return [pscustomobject]@{ Action = $(if ($kind -eq 'page') { 'page' } else { 'main' }); File = (Split-Path $target -Leaf); Cid = $cid; SeqMin = $newMin; SeqMax = $newMax }
}

# 扫描轨迹中的会话 payload（走 trace_reader.py，支持转存文件与大 turn_limit）
function Read-TrajectoryPayloads {
  param(
    [string]$TrajRoot,
    [string]$TrajFile,
    [string[]]$WantCids,
    [double]$RecentMinutes = 0
  )
  Invoke-TraceReader -Tool 'im_get_conversation_messages' -WantCids $WantCids -TrajRoot $TrajRoot -TrajFile $TrajFile -RecentMinutes $RecentMinutes
}

# 读取会话全部快照覆盖区间（主快照 + __*.json）
function Get-SnapshotRanges {
  param([string]$SnapDir, [string]$Cid)
  $ranges = @()
  foreach ($f in (Get-ChildItem -LiteralPath $SnapDir -Filter "$Cid*.json" -ErrorAction SilentlyContinue)) {
    if ($f.BaseName -ne $Cid -and -not $f.BaseName.StartsWith("${Cid}__")) { continue }
    try { $j = [IO.File]::ReadAllText($f.FullName, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop } catch { continue }
    $seqs = @($j.turns | ForEach-Object { [int]$_.sequence })
    if ($seqs.Count -gt 0) {
      $ranges += [pscustomobject]@{ File=$f.Name; Min=($seqs | Measure-Object -Minimum).Minimum; Max=($seqs | Measure-Object -Maximum).Maximum; More=[bool]$j.page.has_more; Next=[string]$j.page.next_cursor }
    }
  }
  return $ranges
}

# 共享的深翻队列计算：判据统一为「该会话已有任意一份快照的 seq_max < cursor」
function Get-DeepQueueRows {
  param([string]$OutDir, [string]$ExcludeIds)
  $snapDir = Join-Path $OutDir '02-原始快照'
  $ex = Get-MergedExcludeIds -OutDir $OutDir -ExcludeIds $ExcludeIds
  $exSet = @{}; foreach ($e in $ex) { $exSet[$e] = $true }

  $byCid = @{}
  foreach ($f in (Get-ChildItem -LiteralPath $snapDir -Filter '*.json' -ErrorAction SilentlyContinue)) {
    try { $j = [IO.File]::ReadAllText($f.FullName, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop } catch { continue }
    $cid = [string]$j.conversation.id
    $seqs = @($j.turns | ForEach-Object { [int]$_.sequence })
    if ($seqs.Count -eq 0) { continue }
    if (-not $byCid.ContainsKey($cid)) { $byCid[$cid] = New-Object System.Collections.ArrayList }
    [void]$byCid[$cid].Add([pscustomobject]@{
      min = ($seqs | Measure-Object -Minimum).Minimum
      max = ($seqs | Measure-Object -Maximum).Maximum
      more = [bool]$j.page.has_more
      next = [string]$j.page.next_cursor
      title = [string]$j.conversation.title
    })
  }

  $rows = New-Object System.Collections.ArrayList
  foreach ($cid in ($byCid.Keys | Sort-Object)) {
    if ($exSet.ContainsKey($cid)) { continue }
    $seen = @{}
    foreach ($r in $byCid[$cid]) {
      if (-not $r.more) { continue }
      $cur = 0
      if (-not [int]::TryParse($r.next, [ref]$cur)) { continue }
      if ($seen.ContainsKey($cur)) { continue }
      $covered = $false
      foreach ($o in $byCid[$cid]) { if ($o.max -lt $cur) { $covered = $true; break } }
      if ($covered) { continue }
      $seen[$cur] = $true
      [void]$rows.Add(("{0}`t{1}`t{2}" -f $cid, $cur, $r.title))
    }
  }
  return @($rows)
}
