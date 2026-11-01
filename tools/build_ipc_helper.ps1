# Build the optional ClassIsland IPC helper and update its bundled archive.
# Keep this file ASCII-only for Windows PowerShell 5.1.
param(
    [string]$Configuration = "Release"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$projectDir = Join-Path $root "classisland-ipc-helper"
$project = Join-Path $projectDir "ClassIslandIpcHelper.csproj"
$output = Join-Path $projectDir "bin\$Configuration\net472"
$destination = Join-Path $root "src\dsr\assets\classisland-ipc-helper.zip"
$tempZip = Join-Path $projectDir "classisland-ipc-helper.tmp.zip"

Push-Location $projectDir
try {
    dotnet restore $project
    if ($LASTEXITCODE -ne 0) {
        throw "dotnet restore failed"
    }

    dotnet build $project -c $Configuration --no-restore
    if ($LASTEXITCODE -ne 0) {
        throw "dotnet build failed"
    }

    if (-not (Test-Path (Join-Path $output "ClassIslandIpcHelper.exe"))) {
        throw "helper output not found: $output"
    }
    if (Test-Path $tempZip) {
        Remove-Item -LiteralPath $tempZip -Force
    }
    Compress-Archive -Path (Join-Path $output "*") `
        -DestinationPath $tempZip -CompressionLevel Optimal
    Move-Item -LiteralPath $tempZip -Destination $destination -Force

    $item = Get-Item $destination
    Write-Output ("IPC helper bundle: {0} ({1:N0} bytes)" -f `
        $item.FullName, $item.Length)
}
finally {
    Pop-Location
}
