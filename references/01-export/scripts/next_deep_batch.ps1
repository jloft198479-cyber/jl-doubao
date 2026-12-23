# next_deep_batch.ps1 —— 从快照目录重算待回翻队列（统一支持 -OutDir、-Out、-ExcludeIds 与 config.excludeIds）
# 完成判据：该会话已有任意一份快照的 seq_max < cursor；空队列输出 DEEP_QUEUE_EMPTY。
param(
  [Parameter(Mandatory=$true)][string]$OutDir,
  [int]$Top = 10,
  [string]$Out = '',
  [string]$ExcludeIds = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
$OutDir = Resolve-ProjectOutDir $OutDir
$stDir = Join-Path $OutDir '04-状态'
New-Item -ItemType Directory -Force -Path $stDir | Out-Null
if (-not $Out) { $outPath = Join-Path $stDir 'batch_deep.tsv' }
elseif ([IO.Path]::IsPathRooted($Out)) { $outPath = $Out }
else { $outPath = Join-Path $stDir $Out }

$rows = @(Get-DeepQueueRows -OutDir $OutDir -ExcludeIds $ExcludeIds)
if ($rows.Count -eq 0) {
  Write-FileUtf8Atomic -Path $outPath -Text ''
  Write-Output 'DEEP_QUEUE_EMPTY'
  return
}
$sel = if ($Top -gt 0) { @($rows | Select-Object -First $Top) } else { $rows }
Write-FileUtf8Atomic -Path $outPath -Text (($sel -join "`n") + "`n")
Write-Output ("# remaining=" + $rows.Count + " batch=" + $sel.Count + " -> " + $outPath)
$sel
