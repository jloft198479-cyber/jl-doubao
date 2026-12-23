# sync.ps1 —— 收尾兜底入库 + 账本重建（单写者；账本为派生数据，整体原子重建）
# 修复：chars 改为真实文本字符数（content[type=text].text 长度之和），不再把文件字节数当字数；另加 bytes 字段。
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [string]$TrajRoot,
  [string]$TrajFile,
  [switch]$NoScan
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
Set-Utf8Console
Assert-CloudPullAllowed $OutDir
$snapDir = Join-Path $OutDir '02-原始快照'
$stDir = Join-Path $OutDir '04-状态'
New-Item -ItemType Directory -Force -Path $snapDir | Out-Null
New-Item -ItemType Directory -Force -Path $stDir | Out-Null
$ledgerPath = Join-Path $stDir 'ledger.jsonl'

$mainNew = 0; $pageNew = 0; $seen = 0
if (-not $NoScan) {
  foreach ($data in (Read-TrajectoryPayloads -TrajRoot $TrajRoot -TrajFile $TrajFile -RecentMinutes 0)) {
    $seen++
    try { $r = Write-ConversationPayload -Data $data -SnapDir $snapDir } catch { $r = $null }
    if ($r) { if ($r.Action -eq 'page') { $pageNew++ } else { $mainNew++ } }
  }
}

$rows = New-Object System.Collections.ArrayList
foreach ($f in (Get-ChildItem -LiteralPath $snapDir -Filter '*.json' | Sort-Object Name)) {
  try { $j = [IO.File]::ReadAllText($f.FullName, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop } catch { continue }
  $cid = [string]$j.conversation.id
  $seqs = @($j.turns | ForEach-Object { [int]$_.sequence })
  $kind = if ($f.BaseName -match '__') { 'page' } else { 'main' }
  $items = @($j.turns | ForEach-Object { $_.items } | Where-Object { $_ })
  $textChars = 0
  foreach ($it in $items) {
    if ($it.type -ne 'message') { continue }
    foreach ($c in @($it.content)) {
      if ($c -and $c.type -eq 'text' -and $null -ne $c.text) { $textChars += ([string]$c.text).Length }
    }
  }
  $rec = [ordered]@{
    file            = $f.Name
    conversation_id = $cid
    title           = [string]$j.conversation.title
    kind            = $kind
    seq_min         = if ($seqs.Count) { ($seqs | Measure-Object -Minimum).Minimum } else { $null }
    seq_max         = if ($seqs.Count) { ($seqs | Measure-Object -Maximum).Maximum } else { $null }
    turns           = @($j.turns).Count
    has_more        = [bool]$j.page.has_more
    next_cursor     = $j.page.next_cursor
    truncated_items = @($items | Where-Object { $_.truncated -eq $true }).Count
    chars           = $textChars
    bytes           = $f.Length
    fetched_at      = $f.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')
  }
  [void]$rows.Add(($rec | ConvertTo-Json -Compress -Depth 6))
}
Write-FileUtf8Atomic -Path $ledgerPath -Text (($rows -join "`n") + $(if ($rows.Count) { "`n" } else { '' }))
Write-Output ("sync: payload_seen={0} new_main={1} new_page={2} ledger_rows={3} total_text_chars={4}" -f $seen, $mainNew, $pageNew, $rows.Count, (($rows | ForEach-Object { ($_ | ConvertFrom-Json).chars } | Measure-Object -Sum).Sum))
