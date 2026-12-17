[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Version = 'all'
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$branches = '15.1', '16.0', '17.0', '17.1'

if ($Version -ne 'all') {
    $branch = ($Version -split 'v')[0]
    if ($branch -notin $branches -or $Version -notmatch '^\d+\.\d+(v\d+)?$') {
        throw "Unsupported Nuke version '$Version'. Supported branches: $($branches -join ', ')."
    }
    $branches = @($branch)
}

# Match stable releases only and sort numerically so v10 precedes v9.
$targets = foreach ($branch in $branches) {
    $filter = if ($Version -match 'v\d+$') { "Nuke$Version" } else { "Nuke${branch}v*" }
    $install = Get-ChildItem -LiteralPath $env:ProgramFiles -Directory -Filter $filter |
        Where-Object {
            $_.Name -match '^Nuke\d+\.\d+v\d+$' -and
                (Test-Path -LiteralPath (Join-Path $_.FullName 'cmake/NukeConfig.cmake') -PathType Leaf)
        } |
        Sort-Object { [int]($_.Name -split 'v')[-1] } -Descending |
        Select-Object -First 1

    if ($install) {
        $install.Name.Substring(4)
    } elseif ($Version -eq 'all') {
        Write-Warning "Skipping Nuke $branch. No stable installation with an SDK found in '$env:ProgramFiles'."
    } else {
        throw "No stable Nuke $Version installation with an SDK found in '$env:ProgramFiles'."
    }
}
if (-not $targets) {
    throw 'No supported Nuke installations with an SDK found.'
}

foreach ($target in $targets) {
    $branch = ($target -split 'v')[0]
    $buildDir = Join-Path $projectRoot "build/nuke-$branch-x64"
    $nukeDir = Join-Path $env:ProgramFiles "Nuke$target/cmake"

    $generator = if ($branch -eq '15.1') { 'Visual Studio 16 2019' } else { 'Visual Studio 17 2022' }
    Write-Host "Building for Nuke $target with $generator"
    cmake -S $projectRoot -B $buildDir -G $generator -A x64 "-DNuke_DIR=$nukeDir"
    if ($LASTEXITCODE) { throw "Configuration failed for Nuke $target" }

    cmake --build $buildDir --config Release
    if ($LASTEXITCODE) { throw "Build failed for Nuke $target" }
}
