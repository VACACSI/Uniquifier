$english = $env:UNIKK_LANGUAGE -eq 'en'
$appArguments = $args
$interactive = -not [Console]::IsOutputRedirected -and -not [Console]::IsInputRedirected

function Get-Message($russian, $englishText) {
    if ($english) { return $englishText }
    return $russian
}

$startup = [hashtable]::Synchronized(@{
    Stage = Get-Message 'Проверка окружения' 'Checking the environment'
    Ready = $false
    Failed = $false
})

function Set-StartupStage($russian, $englishText, [switch]$Announce) {
    $startup.Stage = Get-Message $russian $englishText
    if ($Announce -and -not $animation) {
        Write-Host "$($startup.Stage)..."
    }
}

$showMatrix = {
    param($ui, $startup)
    $ErrorActionPreference = 'Stop'
    $raw = $ui.RawUI
    $size = $raw.WindowSize
    # Leave room at the right and bottom so the terminal never wraps or scrolls.
    $width = $size.Width - 1
    $height = $size.Height - 1
    if ($width -lt 10 -or $height -lt 5) { return }

    $random = [Random]::new()
    $minTrail = [Math]::Max(3, [int]($height / 8))
    $maxTrail = [Math]::Max($minTrail + 1, [int]($height / 3))
    $columns = for ($column = 0; $column -lt $width; $column += 2) {
        @{
            Column = $column
            Head = $random.Next($height + $minTrail)
            Length = $random.Next($minTrail, $maxTrail + 1)
        }
    }
    $newline = [Environment]::NewLine
    $rowStride = $width + $newline.Length
    $blankRow = ' ' * $width + $newline
    $blankFrame = (($blankRow * ($height - 1)) + (' ' * $width)).ToCharArray()
    $origin = $raw.CursorPosition
    $background = $raw.BackgroundColor
    $statusRow = [int][Math]::Floor($height / 2)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    for ($frame = 0; -not $startup.Failed; $frame++) {
        if ($raw.WindowSize -ne $size) { break }
        $pixels = $blankFrame.Clone()
        foreach ($stream in $columns) {
            $firstRow = [Math]::Max(0, $stream.Head - $stream.Length + 1)
            $lastRow = [Math]::Min($height - 1, $stream.Head)
            for ($row = $firstRow; $row -le $lastRow; $row++) {
                $pixels[$row * $rowStride + $stream.Column] = [char](48 + $random.Next(10))
            }
            $stream.Head++
            if ($stream.Head -ge $height + $stream.Length) {
                $stream.Head = $random.Next(-$minTrail, 0)
                $stream.Length = $random.Next($minTrail, $maxTrail + 1)
            }
        }

        $pulse = [int][Math]::Floor($frame / 2) % 16
        $position = [Math]::Min($pulse, 16 - $pulse)
        $meter = ('·' * $position) + '◆' + ('·' * (8 - $position))
        $status = "  [$meter]  $($startup.Stage)  "
        if ($status.Length -gt $width) { $status = $status.Substring(0, $width) }
        $statusColumn = [int][Math]::Floor(($width - $status.Length) / 2)

        # Mask the rain behind the status and write it in a brighter green.
        (' ' * $status.Length).CopyTo(0, $pixels, $statusRow * $rowStride + $statusColumn, $status.Length)
        $raw.CursorPosition = $origin
        $ui.Write([ConsoleColor]::DarkGreen, $background, [string]::new($pixels))
        $raw.CursorPosition = [Management.Automation.Host.Coordinates]::new(
            $origin.X + $statusColumn, $origin.Y + $statusRow
        )
        $ui.Write([ConsoleColor]::Green, $background, $status)
        $raw.CursorPosition = [Management.Automation.Host.Coordinates]::new(
            $origin.X, $origin.Y + $height
        )
        if ($startup.Ready -and $timer.ElapsedMilliseconds -ge 950) { break }
        Start-Sleep -Milliseconds 55
    }
}

function Invoke-SetupCommand($executable, $arguments, $failure) {
    $details = @()
    if ($animation) {
        $details = & $executable @arguments 2>&1
    } else {
        & $executable @arguments
    }
    if ($LASTEXITCODE -ne 0) {
        throw ((@($details) + $failure) -join [Environment]::NewLine)
    }
}

function Initialize-Environment($venvPython) {
    $versionCheck = 'import sys; sys.exit(sys.version_info < (3, 10))'
    if (Test-Path -LiteralPath $venvPython) {
        & $venvPython -I -c $versionCheck *> $null
        $ready = $LASTEXITCODE -eq 0
    }
    if (-not $ready) {
        $launcher = foreach ($candidate in 'py.exe', 'python.exe', 'python3.exe') {
            $command = Get-Command $candidate -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if (-not $command) { continue }
            $pythonFlags = @()
            if ($candidate -eq 'py.exe') { $pythonFlags = @('-3') }
            & $command.Source @pythonFlags -I -c $versionCheck *> $null
            if ($LASTEXITCODE -eq 0) {
                $command.Source
                break
            }
        }
        if (-not $launcher) {
            throw (Get-Message 'Установите Python 3.10 или новее и повторите запуск.' 'Install Python 3.10 or newer and try again.')
        }
        Set-StartupStage 'Создание окружения .venv' 'Creating the .venv environment' -Announce
        Invoke-SetupCommand $launcher ($pythonFlags + @('-I', '-m', 'venv', '.venv')) (
            Get-Message 'Не удалось создать окружение .venv.' 'Could not create the .venv environment.'
        )
    }

    & $venvPython -I -m pip --version *> $null
    if ($LASTEXITCODE -ne 0) {
        Set-StartupStage 'Подготовка pip' 'Preparing pip'
        Invoke-SetupCommand $venvPython @('-I', '-m', 'ensurepip', '--upgrade') (
            Get-Message 'Не удалось установить pip в .venv.' 'Could not install pip in .venv.'
        )
    }

    Set-StartupStage 'Проверка зависимостей' 'Checking dependencies'
    $pipArguments = @('-I', '-m', 'pip', '--disable-pip-version-check', 'install', '-r', 'requirements.txt')
    & $venvPython @pipArguments --no-index *> $null
    if ($LASTEXITCODE -ne 0) {
        Set-StartupStage 'Установка зависимостей' 'Installing dependencies' -Announce
        Invoke-SetupCommand $venvPython $pipArguments (
            Get-Message 'Не удалось установить зависимости.' 'Could not install dependencies.'
        )
    }
}

function Initialize-FFmpeg {
    $bin = Join-Path $PSScriptRoot 'bin'
    $missing = @('ffmpeg.exe', 'ffprobe.exe' | Where-Object {
        -not (Test-Path -LiteralPath (Join-Path $bin $_) -PathType Leaf) -and
            -not (Get-Command $_ -CommandType Application -ErrorAction SilentlyContinue)
    })
    if ($missing.Count -eq 0) { return }

    Set-StartupStage 'Установка FFmpeg и FFprobe' 'Installing FFmpeg and FFprobe' -Announce
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $release = 'ffmpeg-9.1-essentials_build'
    $url = "https://github.com/GyanD/codexffmpeg/releases/download/9.1/$release.zip"
    $sha256 = 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd'
    $staging = Join-Path $bin ('.ffmpeg-' + [Guid]::NewGuid().ToString('N'))
    $archive = Join-Path $staging 'ffmpeg.zip'
    try {
        New-Item -ItemType Directory -Path $staging | Out-Null
        Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing -TimeoutSec 300
        $archiveStream = [IO.File]::OpenRead($archive)
        $archiveHasher = [Security.Cryptography.SHA256]::Create()
        try {
            $archiveHash = [BitConverter]::ToString($archiveHasher.ComputeHash($archiveStream)).Replace('-', '')
        } finally {
            $archiveHasher.Dispose()
            $archiveStream.Dispose()
        }
        if ($archiveHash -ne $sha256) {
            throw (Get-Message 'Контрольная сумма архива не совпала.' 'The archive checksum did not match.')
        }

        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($archive)
        try {
            foreach ($tool in $missing) {
                $entry = $zip.GetEntry("$release/bin/$tool")
                if (-not $entry) { throw "$tool is missing from the archive." }
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $staging $tool))
            }
        } finally {
            $zip.Dispose()
        }
        foreach ($tool in $missing) {
            Move-Item -LiteralPath (Join-Path $staging $tool) -Destination (Join-Path $bin $tool)
        }
    } catch {
        $message = Get-Message 'Не удалось установить FFmpeg и FFprobe. Проверьте интернет и повторите запуск.' 'Could not install FFmpeg and FFprobe. Check your internet connection and run the launcher again.'
        throw "$message`n$($_.Exception.Message)"
    } finally {
        foreach ($tool in $missing) {
            Remove-Item -LiteralPath (Join-Path $staging $tool) -ErrorAction SilentlyContinue
        }
        Remove-Item -LiteralPath $archive, $staging -ErrorAction SilentlyContinue
    }
}

Set-Location -LiteralPath $PSScriptRoot
$animation = $null
if ($interactive) {
    $Host.UI.RawUI.WindowTitle = 'IOSGram Uniquifier'
}

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$hasher = [Security.Cryptography.SHA256]::Create()
try {
    $rootBytes = [Text.Encoding]::UTF8.GetBytes($PSScriptRoot.ToUpperInvariant())
    $rootHash = [BitConverter]::ToString($hasher.ComputeHash($rootBytes)).Replace('-', '')
} finally {
    $hasher.Dispose()
}
$mutex = [Threading.Mutex]::new($false, "Unikk-$rootHash")
$startupError = $null
try {
    if ($interactive -and $Host.UI.RawUI.WindowSize.Width -ge 11 -and $Host.UI.RawUI.WindowSize.Height -ge 6) {
        Clear-Host
        $animation = [PowerShell]::Create()
        try {
            [void]$animation.AddScript($showMatrix.ToString()).AddArgument($Host.UI).AddArgument($startup)
            $rendering = $animation.BeginInvoke()
        } catch {
            Write-Verbose $_.Exception.Message
            $animation.Dispose()
            $animation = $null
        }
    }
    try {
        [void]$mutex.WaitOne()
    } catch [Threading.AbandonedMutexException] {
        # The previous launcher exited before initialization finished. Retry it.
    }
    try {
        Initialize-Environment $venvPython
        Initialize-FFmpeg
    } finally {
        $mutex.ReleaseMutex()
    }
    Set-StartupStage 'Загрузка интерфейса' 'Opening the interface'
    $startup.Ready = $true
} catch {
    $startupError = $_.Exception.Message
} finally {
    if ($animation) {
        $startup.Failed = -not $startup.Ready
        try {
            [void]$animation.EndInvoke($rendering)
        } catch {
            Write-Verbose $_.Exception.Message
        } finally {
            $animation.Dispose()
        }
    }
    $mutex.Dispose()
}

if ($startupError) {
    if ($animation) { Clear-Host }
    Write-Host $startupError -ForegroundColor Red
    if ($interactive) {
        Write-Host (Get-Message 'Нажмите любую клавишу для выхода.' 'Press any key to exit.')
        [void][Console]::ReadKey($true)
    }
    exit 1
}

if ($animation) { $env:UNIKK_CLEAR_STARTUP = '1' }
$env:PYTHONUTF8 = '1'
& $venvPython main.py @appArguments
exit $LASTEXITCODE
