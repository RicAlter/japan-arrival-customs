param(
    [string]$DataDirectory,
    [string]$ExpectedSkillManifestSha256,
    [string]$ExpectedDataManifestSha256,
    [string]$Python,
    [string]$Node,
    [string]$NodeModules,
    [string]$HomeDirectory,
    [switch]$NoActivate,
    [switch]$Rollback
)
$ErrorActionPreference = 'Stop'
$skill = Split-Path -Parent $PSScriptRoot
$localRoot = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'JapanArrival'
$installFile = Join-Path $localRoot 'install.local.json'
$previousInstall = Join-Path $localRoot 'install.previous.json'

function Read-Json($Path) {
    Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}
function Read-FixedJson($Path, $Sha) {
    if ($Sha -cnotmatch '^[0-9a-f]{64}$' -or !(Test-Path -LiteralPath $Path -PathType Leaf) -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Sha) {
        throw "SOURCE_CHANGED: $Path"
    }
    Read-Json $Path
}
function Write-AtomicJson($Path, $Value) {
    $temp = "$Path.$([guid]::NewGuid().ToString('N')).tmp"
    $backup = "$temp.bak"
    try {
        $Value | ConvertTo-Json -Depth 18 | Set-Content -LiteralPath $temp -Encoding UTF8
        if ([IO.File]::Exists($Path)) {
            [IO.File]::Replace($temp, $Path, $backup)
        } else {
            [IO.File]::Move($temp, $Path)
        }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
        if ([IO.File]::Exists($backup)) { [IO.File]::Delete($backup) }
    }
}
function Find-Executable($Override, $Existing, $Name) {
    if ($Override) { return (Resolve-Path -LiteralPath $Override).Path }
    if ($Existing -and (Test-Path -LiteralPath $Existing -PathType Leaf)) {
        return $Existing
    }
    if ($Name -eq 'python.exe') {
        $py = Get-Command 'py.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($py) {
            $found = & $py.Source -3 -I -S -c 'import sys; print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath $found -PathType Leaf)) {
                return $found
            }
        }
    }
    $command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command -and $command.Source -notlike '*\Microsoft\WindowsApps\*') { return $command.Source }
    throw "SETUP_REQUIRED: 未找到 $Name，请安装或由维护人员指定本机路径。"
}

$activationLock = $null
if (!$NoActivate) {
    [IO.Directory]::CreateDirectory($localRoot) | Out-Null
    $activationLock = [IO.File]::Open((Join-Path $localRoot 'setup.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
}
try {
    if ($Rollback) {
        if ($NoActivate) { throw 'CONFIG_INVALID: Rollback requires the active installation.' }
        $prior = Read-Json $previousInstall
        $runtimeDir = Join-Path $prior.home "workbuddy-runtime/$($prior.release)"
        $state = Read-Json (Join-Path $runtimeDir 'runtime.local.json')
        Read-FixedJson (Join-Path $runtimeDir 'profile.local.json') $state.profile_sha256 | Out-Null
        Write-AtomicJson $installFile $prior
        [ordered]@{status='rolled_back'; home=$prior.home; release=$prior.release} | ConvertTo-Json -Compress
        return
    }

    $skillManifest = Read-FixedJson (Join-Path $skill 'workbuddy-release.json') $ExpectedSkillManifestSha256
    $release = $skillManifest.adapter_git_sha
    if ($release -cnotmatch '^[0-9a-f]{40}$') { throw 'CONFIG_INVALID: Skill version' }
    foreach ($entry in $skillManifest.files.PSObject.Properties) {
        $file = Join-Path $skill $entry.Name
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $entry.Value) {
            throw "SOURCE_CHANGED: $file"
        }
    }

    $previous = if (Test-Path -LiteralPath $installFile -PathType Leaf) { Read-Json $installFile }
    if (!$HomeDirectory) {
        $HomeDirectory = if ($previous) { $previous.home } else { Join-Path $localRoot 'data' }
    }
    $HomeDirectory = [IO.Path]::GetFullPath($HomeDirectory)
    if ($previous -and !$NoActivate -and $previous.home -ne $HomeDirectory) {
        throw 'SETUP_REQUIRED: 已安装版本使用另一数据目录，请沿用它以保留批次和商品库。'
    }
    $core = Join-Path $HomeDirectory 'core'
    $runtimeDir = Join-Path $HomeDirectory "workbuddy-runtime/$release"
    $baselineFile = Join-Path $HomeDirectory 'profile.local.json'
    $baselineRuntimeFile = Join-Path $HomeDirectory 'runtime.local.json'
    if ($previous -and $previous.home -eq $HomeDirectory) {
        $priorRuntime = Join-Path $HomeDirectory "workbuddy-runtime/$($previous.release)"
        $baselineFile = Join-Path $priorRuntime 'profile.local.json'
        $baselineRuntimeFile = Join-Path $priorRuntime 'runtime.local.json'
    }
    $profile = $null
    $fresh = $false
    if (Test-Path -LiteralPath $HomeDirectory) {
        $baselineRuntime = Read-Json $baselineRuntimeFile
        $profile = Read-FixedJson $baselineFile $baselineRuntime.profile_sha256
        if ($profile.release.root -ne $core -or $profile.release.manifest_sha256 -ne $skillManifest.core_manifest_sha256 -or
            $profile.runs -ne (Join-Path $HomeDirectory 'runs') -or
            $profile.library_home -ne (Join-Path $HomeDirectory 'library')) {
            throw 'CONFIG_INVALID: 现有批次使用另一业务核心或数据目录，请维护人员核对安装记录。'
        }
    }

    $Python = Find-Executable $Python $profile.python.path 'python.exe'
    $pythonVersion = & $Python -I -S -c 'import sys; print(sys.version.split()[0]); raise SystemExit(sys.version_info < (3, 11))'
    if ($LASTEXITCODE -ne 0) { throw "SETUP_REQUIRED: 需要 Python 3.11 或以上，当前版本 $pythonVersion。" }
    $Node = Find-Executable $Node $profile.renderer.node 'node.exe'
    if (!$NodeModules) {
        $locations = @(
            $profile.renderer.node_modules,
            (Join-Path $localRoot 'dependencies/node_modules'),
            (Join-Path (Split-Path -Parent $Node) 'node_modules'),
            (Join-Path (Split-Path -Parent (Split-Path -Parent $Node)) 'node_modules')
        )
        $NodeModules = $locations | Where-Object {
            $_ -and (Test-Path -LiteralPath (Join-Path $_ '@oai/artifact-tool/package.json') -PathType Leaf)
        } | Select-Object -First 1
    }
    if (!$NodeModules -or !(Test-Path -LiteralPath (Join-Path $NodeModules '@oai/artifact-tool/package.json') -PathType Leaf)) {
        throw 'SETUP_REQUIRED: 未找到已部署的表格组件，请由维护人员配置包含 @oai/artifact-tool 的 node_modules。'
    }
    $NodeModules = (Resolve-Path -LiteralPath $NodeModules).Path

    if (!$profile) {
        if (!$DataDirectory -or !$ExpectedDataManifestSha256) {
            throw 'SETUP_REQUIRED: 首次安装需要已登记的运营资料包及清单摘要。'
        }
        $data = Read-FixedJson (Join-Path $DataDirectory 'data-manifest.json') $ExpectedDataManifestSha256
        $compatible = @($skillManifest.core_git_sha) + @($skillManifest.compatible_data_core_git_shas)
        if ($data.schema -ne 'arrival-mvp-operator-data/1' -or $data.core_git_sha -notin $compatible) {
            throw 'CONFIG_INVALID: core and operator data differ'
        }
        foreach ($entry in $data.files.PSObject.Properties) {
            if ($entry.Name -cnotmatch '^(library/active\.json|library/snapshots/[a-z0-9-]+\.sqlite3|assets/[a-z0-9-]+\.(json|xlsx))$') {
                throw "CONFIG_INVALID: unsafe data entry $($entry.Name)"
            }
            if ((Get-FileHash -LiteralPath (Join-Path $DataDirectory $entry.Name) -Algorithm SHA256).Hash -ne $entry.Value) {
                throw "SOURCE_CHANGED: $($entry.Name)"
            }
        }
        $stage = "$HomeDirectory.install-$([guid]::NewGuid().ToString('N'))"
        [IO.Directory]::CreateDirectory($stage) | Out-Null
        foreach ($entry in $data.files.PSObject.Properties) {
            $destination = Join-Path $stage $entry.Name
            [IO.Directory]::CreateDirectory((Split-Path -Parent $destination)) | Out-Null
            [IO.File]::Copy((Join-Path $DataDirectory $entry.Name), $destination)
        }
        Expand-Archive -LiteralPath (Join-Path $skill 'payload/mvp-release.zip') -DestinationPath (Join-Path $stage 'core')
        Read-FixedJson (Join-Path $stage 'core/release-manifest.json') $skillManifest.core_manifest_sha256 | Out-Null
        $profile = [ordered]@{
            version=$skillManifest.version
            python=@{}
            release=@{root=$core; manifest_sha256=$skillManifest.core_manifest_sha256}
            runs=(Join-Path $HomeDirectory 'runs')
            library_home=(Join-Path $HomeDirectory 'library')
            renderer=@{}
            batches=@{}
            matching=@{
                sources=@()
                layout_contract=(Join-Path $HomeDirectory 'assets/layout.json')
                layout_sha256=$data.files.PSObject.Properties['assets/layout.json'].Value
            }
            delivery=@{vat_rate=$data.vat_rate}
        }
        foreach ($field in @('tax_history','tax_catalogue','internal_template')) {
            $relative = 'assets/' + $field.Replace('_','-') + '.xlsx'
            $profile.delivery[$field] = @{path=(Join-Path $HomeDirectory $relative);sha256=$data.files.PSObject.Properties[$relative].Value}
        }
        $fresh = $true
    }

    $profile.version = $skillManifest.version
    $profile.python = @{path=$Python; sha256=(Get-FileHash -LiteralPath $Python).Hash.ToLowerInvariant()}
    $profile.renderer = @{node=$Node; node_modules=$NodeModules}
    $state = [ordered]@{
        python=$Python
        python_sha256=$profile.python.sha256
        adapter_sha256=$skillManifest.files.PSObject.Properties['scripts/operate.py'].Value
        profile_sha256=''
        workbuddy_scope_sha256=$skillManifest.files.PSObject.Properties['WORKBUDDY_SCOPE.md'].Value
        material_source_sha256=$skillManifest.files.PSObject.Properties['payload/material-source.zip'].Value
    }
    $target = if ($fresh) { Join-Path $stage "workbuddy-runtime/$release" } else { $runtimeDir }
    [IO.Directory]::CreateDirectory($target) | Out-Null
    $profileFile = Join-Path $target 'profile.local.json'
    $stateFile = Join-Path $target 'runtime.local.json'
    if (Test-Path -LiteralPath $stateFile -PathType Leaf) {
        # Re-running an installed release must not replace the active pair mid-run.
        $installedState = Read-Json $stateFile
        $installedProfile = Read-FixedJson $profileFile $installedState.profile_sha256
        if ($installedProfile.python.path -ne $Python -or $installedProfile.renderer.node -ne $Node -or
            $installedProfile.renderer.node_modules -ne $NodeModules) {
            throw 'SETUP_REQUIRED: 该版本已绑定运行组件，请先恢复安装时的组件位置。'
        }
    } else {
        Write-AtomicJson $profileFile $profile
        $state.profile_sha256 = (Get-FileHash -LiteralPath $profileFile).Hash.ToLowerInvariant()
        Write-AtomicJson $stateFile $state
    }
    if ($fresh) {
        [IO.File]::Copy($profileFile, (Join-Path $stage 'profile.local.json'))
        [IO.File]::Copy($stateFile, (Join-Path $stage 'runtime.local.json'))
        [IO.Directory]::Move($stage, $HomeDirectory)
    }

    $preflight = & (Join-Path $PSScriptRoot 'launch.ps1') -Action preflight -HomeDirectory $HomeDirectory
    if ($LASTEXITCODE -ne 0) { throw "SETUP_REQUIRED: 安装预检未通过。 $preflight" }
    if (!$NoActivate) {
        if ($previous -and $previous.release -ne $release) {
            Write-AtomicJson $previousInstall $previous
        }
        Write-AtomicJson $installFile ([ordered]@{home=$HomeDirectory; release=$release})
    }
    $preflight
} finally {
    if ($activationLock) { $activationLock.Dispose() }
}
