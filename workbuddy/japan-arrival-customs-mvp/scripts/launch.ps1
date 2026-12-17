param(
    [Parameter(Mandatory=$true)][ValidateSet('preflight','identify','prepare','submit','current','resume','confirmed','supplement','update-master','rules','material','product-card')][string]$Action,
    [string]$Batch,
    [string]$File,
    [string]$SourceRole,
    [string]$SummaryFile,
    [string[]]$ClearCells,
    [string]$HomeDirectory
)
$ErrorActionPreference = 'Stop'
try {
$skill = Split-Path -Parent $PSScriptRoot
$release = Get-Content -LiteralPath (Join-Path $skill 'workbuddy-release.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$releaseId = $release.adapter_git_sha
if ($releaseId -cnotmatch '^[0-9a-f]{40}$') { throw 'CONFIG_INVALID: Skill version' }
if (!$HomeDirectory) {
    $installFile = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'JapanArrival/install.local.json'
    if (!(Test-Path -LiteralPath $installFile -PathType Leaf)) { throw 'SETUP_REQUIRED: 找不到本机安装配置' }
    $install = Get-Content -LiteralPath $installFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($install.release -ne $releaseId) { throw 'SETUP_REQUIRED: 当前 Skill 与本机配置版本不一致' }
    $HomeDirectory = $install.home
}
$runtime = Join-Path $HomeDirectory "workbuddy-runtime/$releaseId"
$state = Get-Content -LiteralPath (Join-Path $runtime 'runtime.local.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$adapter = Join-Path $PSScriptRoot 'operate.py'
function Assert-File($Path, $Sha) {
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Sha) {
        throw "SOURCE_CHANGED: $Path"
    }
}
Assert-File $adapter $state.adapter_sha256
Assert-File $state.python $state.python_sha256
if ($Action -eq 'rules') {
    Assert-File (Join-Path (Split-Path -Parent $PSScriptRoot) 'WORKBUDDY_SCOPE.md') $state.workbuddy_scope_sha256
}
$previousConfig = $env:ARRIVAL_MVP_CONFIG
$previousConfigSha = $env:ARRIVAL_MVP_CONFIG_SHA256
$previousMaterialSha = $env:ARRIVAL_MATERIAL_SOURCE_SHA256
$env:ARRIVAL_MVP_CONFIG = Join-Path $runtime 'profile.local.json'
$env:ARRIVAL_MVP_CONFIG_SHA256 = $state.profile_sha256
$env:ARRIVAL_MATERIAL_SOURCE_SHA256 = $state.material_source_sha256
$params = @()
if ($Batch) { $params += @('--batch', $Batch) }
if ($File) { $params += @('--file', $File) }
if ($SourceRole) { $params += @('--source-role', $SourceRole) }
if ($SummaryFile) { $params += @('--summary-file', $SummaryFile) }
if ($ClearCells) { $params += @('--clear-cells') + $ClearCells }
$previousOutputEncoding = [Console]::OutputEncoding
try {
    # The adapter emits UTF-8 even when Windows PowerShell uses a legacy code page.
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $raw = & $state.python -I -S -B -X utf8 $adapter $Action @params
    $status = $LASTEXITCODE
} finally {
    [Console]::OutputEncoding = $previousOutputEncoding
    $env:ARRIVAL_MVP_CONFIG = $previousConfig
    $env:ARRIVAL_MVP_CONFIG_SHA256 = $previousConfigSha
    $env:ARRIVAL_MATERIAL_SOURCE_SHA256 = $previousMaterialSha
}
$r = ($raw -join [Environment]::NewLine) | ConvertFrom-Json
$public = [ordered]@{
    status=$r.status; step=$r.step; batch_id=$r.batch_id; business_files=$r.business_files
    deliverables=$r.deliverables; identification=$r.identification
    material_task=$r.material_task; request=$r.request; counts=$r.counts
    query_finished=$r.query_finished
    product_card=$r.product_card
    filled_cells=$r.filled_cells; retry_after_seconds=$r.retry_after_seconds
    batch_candidates=$r.batch_candidates; source_role=$r.source_role
    summary=$r.summary; imports=$r.imports; library_imports=$r.library_imports
    library_update=$r.library_update; message=$r.message
    next_action=$r.next_action; result_kind=$r.result_kind; review_revision=$r.review_revision
    operator_submission_accepted=$r.operator_submission_accepted
    correction_file=$r.correction_file; workcopy=$r.workcopy; review_issues=$r.review_issues
    formal_output=$r.formal_output; required_files=$r.required_files; file_count=$r.file_count
    blocked_by=$r.blocked_by; missing_scope=$r.missing_scope; workbuddy_scope_file=$r.workbuddy_scope_file
    workbuddy_scope=$r.workbuddy_scope
    rules_root=if ($Action -eq 'rules') { $r.rules_root } else { $null }
    issue_count=@($r.issues | Where-Object {$_ -ne $null}).Count
    issues=@($r.issues | Select-Object -First 12); error=$r.error
}
if ($r.schema -eq 'arrival-confirmed-delivery/1' -and $r.business_files) {
    $public['receipt'] = Join-Path (Split-Path -Parent $r.business_files[0]) 'pair-save-receipt.json'
}
if ($r.error) {
    try {
        $log = Join-Path $HomeDirectory 'diagnostics'
        [IO.Directory]::CreateDirectory($log) | Out-Null
        $logFile = Join-Path $log "$([guid]::NewGuid().ToString('N')).json"
        $raw | Set-Content -LiteralPath $logFile -Encoding UTF8
        $public['diagnostic_file'] = $logFile
    } catch { Write-Verbose 'Could not save runtime diagnostics' }
}
$public | ConvertTo-Json -Depth 18 -Compress
exit $status
} catch {
    $message = $_.Exception.Message
    $code = if ($message.StartsWith('SOURCE_CHANGED:')) { 'SOURCE_CHANGED' }
        elseif ($message.StartsWith('SETUP_REQUIRED:')) { 'SETUP_REQUIRED' } else { 'CONFIG_INVALID' }
    [ordered]@{
        status='failed'; batch_id=$Batch; business_files=@()
        error=@{code=$code; category='D'; message=$message}
    } | ConvertTo-Json -Depth 5 -Compress
    exit 1
}
