[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

function Invoke-BuildTool {
    & $uv run --locked --no-dev --group build @args
    if ($LASTEXITCODE -ne 0) {
        throw "Build command failed (exit $LASTEXITCODE): $args"
    }
}

# PyInstaller collects every Qt Quick module. Keep the ones that our QML files import.
function Remove-UnusedQtQuick([string]$pySide) {
    $used = @(
        'QtQml', 'QtQml/Models', 'QtQml/WorkerScript', 'QtQuick', 'QtQuick/Window', 'QtQuick/Layouts', 'QtQuick/Templates'
        'QtQuick/Controls', 'QtQuick/Controls/impl', 'QtQuick/Controls/Basic', 'QtQuick/Controls/Basic/impl'
        'QtQuick/Dialogs', 'QtQuick/Dialogs/quickimpl', 'QtQuick/Shapes'
    )
    $qmlRoot = (Get-Item -LiteralPath (Join-Path $pySide 'qml')).FullName
    foreach ($file in Get-ChildItem -LiteralPath $qmlRoot -Recurse -File) {
        $module = [System.IO.Path]::GetDirectoryName($file.FullName).Substring($qmlRoot.Length).Trim('\').Replace('\', '/')
        if ($module -notin $used -or $file.Extension -eq '.qmltypes') {
            Remove-Item -LiteralPath $file.FullName
        }
    }
    Get-ChildItem -LiteralPath $qmlRoot -Recurse -Directory |
        Sort-Object { $_.FullName.Length } -Descending |
        Where-Object { -not (Get-ChildItem -LiteralPath $_.FullName -Force) } |
        Remove-Item
    $libraries = @(
        'Qt6Labs*', 'Qt6QmlLocalStorage.dll', 'Qt6QuickControls2FluentWinUI3*', 'Qt6QuickControls2Fusion*'
        'Qt6QuickControls2Imagine*', 'Qt6QuickControls2Material*', 'Qt6QuickControls2Universal*'
        'Qt6QuickNativeStyle*', 'Qt6QuickParticles*', 'Qt6QuickTimeline*', 'Qt6QuickVectorImage*'
    )
    foreach ($name in $libraries) {
        Remove-Item -Path (Join-Path $pySide $name)
    }
}

if ($env:OS -ne 'Windows_NT') {
    throw 'Build DLX Tray on Windows x64.'
}

$uv = (Get-Command uv.exe -CommandType Application | Select-Object -First 1).Source
$previousBuildEnvironment = $env:UV_PROJECT_ENVIRONMENT
$previousPath = $env:PATH
$buildLock = $null
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $workDir = (New-Item -Path 'build/pyinstaller' -ItemType Directory -Force).FullName
    $buildLock = [System.IO.File]::Open((Join-Path $workDir 'build.lock'), 'OpenOrCreate', 'Write', 'None')
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $workDir '.venv'
    $dlxLockPath = (Get-Item -LiteralPath 'scripts/deeplx.lock.json').FullName
    $dlxLock = Get-Content -LiteralPath $dlxLockPath -Raw | ConvertFrom-Json
    Invoke-BuildTool python scripts/fetch_deeplx.py
    Invoke-BuildTool python scripts/fetch_ocr_models.py
    $ocrLock = Get-Content -LiteralPath 'scripts/ocr_models.lock.json' -Raw | ConvertFrom-Json
    # Only the pinned files, whatever else a developer keeps in the folder.
    $models = foreach ($name in $ocrLock.models.PSObject.Properties.Name) {
        '--add-data', "$((Get-Item -LiteralPath (Join-Path $ocrLock.target "$name.traineddata")).FullName):tessdata"
    }

    $catalog = Join-Path $workDir 'uk.qm'
    Invoke-BuildTool pyside6-lrelease src/dlx_tray/i18n/uk.ts -qm $catalog

    $appName = 'DLX Tray'
    $appIcon = (Get-Item -LiteralPath 'src/dlx_tray/resources/dlx-tray.ico').FullName
    $qmlDir = (Get-Item -LiteralPath 'src/dlx_tray/ui/qml').FullName
    $versionFile = Join-Path $workDir 'version-info.txt'
    Invoke-BuildTool python scripts/write_windows_version.py $versionFile

    $pyInstallerArgs = @(
        '--onedir', '--windowed', '--noupx', '--noconfirm'
        '--name', $appName
        '--icon', $appIcon
        '--version-file', $versionFile
        '--specpath', $workDir
        '--workpath', (Join-Path $workDir 'analysis')
        '--distpath', 'dist'
        '--copy-metadata', 'dlx-tray'
        '--add-data', "${catalog}:dlx_tray/i18n"
        '--add-data', "${appIcon}:dlx_tray/resources"
        '--add-data', "${dlxLockPath}:dlx_tray/resources"
        '--add-data', "${qmlDir}:dlx_tray/ui/qml"
        $models
        'src/dlx_tray/__main__.py'
    )
    # Qt uses the system ICU. Keep unrelated DLLs on the caller's PATH out of the bundle.
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    Invoke-BuildTool python -I -m PyInstaller @pyInstallerArgs

    $distDir = Join-Path 'dist' $appName
    Remove-UnusedQtQuick (Join-Path $distDir '_internal/PySide6')
    Copy-Item -LiteralPath $dlxLock.target -Destination (Join-Path $distDir 'deeplx.exe')
    Copy-Item -LiteralPath 'scripts/licenses/dlx.txt' -Destination (Join-Path $distDir 'DLX-LICENSE.txt')
    # The wheel of the text recognition brings the licenses of Tesseract and of its libraries.
    $wheel = Get-Item -Path (Join-Path $env:UV_PROJECT_ENVIRONMENT 'Lib/site-packages/tesserocr-*.dist-info/licenses')
    $licenses = Join-Path $distDir '_internal/tesserocr-licenses'
    Copy-Item -LiteralPath $wheel.FullName -Destination $licenses -Recurse
    # PDFium and its libraries have theirs in the wheel of its Python package.
    $wheel = Get-Item -Path (Join-Path $env:UV_PROJECT_ENVIRONMENT 'Lib/site-packages/pypdfium2-*.dist-info/licenses')
    Copy-Item -LiteralPath $wheel.FullName -Destination (Join-Path $distDir '_internal/pypdfium2-licenses') -Recurse
    Write-Host "Built $(Join-Path $distDir "$appName.exe")"
}
finally {
    $env:PATH = $previousPath
    $env:UV_PROJECT_ENVIRONMENT = $previousBuildEnvironment
    if ($null -ne $buildLock) {
        $buildLock.Dispose()
    }
    Pop-Location
}
