$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem

$projectName = 'nuke-hevc-reader'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pluginDir = Join-Path $projectRoot 'plugins'
$binaries = @(Get-ChildItem -LiteralPath $pluginDir -Directory | Where-Object {
    $_.Name -match '^\d+\.\d+$'
} | Sort-Object Name | ForEach-Object {
    $name = if ($_.Name -like '16.*') { 'hevcConverter.exe' } else { 'hevcReader.dll' }
    Get-Item -LiteralPath (Join-Path $_.FullName $name)
})
if ($binaries.Count -eq 0) {
    throw 'Build at least one plugin before packaging the release.'
}

$dist = New-Item -ItemType Directory -Path (Join-Path $projectRoot 'dist') -Force
$releasePath = Join-Path $dist.FullName "$projectName-windows-x64.zip"
$tempPath = Join-Path $dist.FullName ([Guid]::NewGuid().ToString('N') + '.zip')
try {
    $zip = [IO.Compression.ZipFile]::Open($tempPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($file in 'LICENSE', 'init.py', 'nuke_hevc.py', 'hevc_convert.py') {
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zip, (Join-Path $projectRoot $file), "$projectName/$file") | Out-Null
        }
        foreach ($binary in $binaries) {
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zip, $binary.FullName,
                "$projectName/plugins/$($binary.Directory.Name)/$($binary.Name)") | Out-Null
        }
    } finally {
        $zip.Dispose()
    }
    Move-Item -LiteralPath $tempPath -Destination $releasePath -Force
} finally {
    if (Test-Path -LiteralPath $tempPath) {
        Remove-Item -LiteralPath $tempPath
    }
}
Write-Output $releasePath
