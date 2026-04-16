param(
    [ValidateSet("Docker", "Local")]
    [string]$Mode = "Docker",
    [switch]$NoOpenBrowser
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$DockerPort = 8502
$ApiPort = 8602
$DefaultLocalPort = 8502
$LocalOpenerPort = 8711
$DockerService = "luna_app"
$AppUrl = "http://localhost"
$DockerDesktopExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
$LocalBackendOutLog = Join-Path $ProjectRoot "backend.local.out.log"
$LocalBackendErrLog = Join-Path $ProjectRoot "backend.local.err.log"
$LocalUiOutLog = Join-Path $ProjectRoot "streamlit.local.out.log"
$LocalUiErrLog = Join-Path $ProjectRoot "streamlit.local.err.log"
$LocalOpenerOutLog = Join-Path $ProjectRoot "local_opener.out.log"
$LocalOpenerErrLog = Join-Path $ProjectRoot "local_opener.err.log"

function Get-LunaLanUrl {
    param([int]$Port)
    try {
        $lanIp = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
            Where-Object {
                $_.IPAddress -notlike "127.*" -and
                $_.IPAddress -notlike "169.254.*" -and
                $_.InterfaceAlias -notmatch "WSL|Loopback|vEthernet"
            } |
            Sort-Object InterfaceMetric, SkipAsSource |
            Select-Object -First 1 -ExpandProperty IPAddress
        if ($lanIp) {
            return "http://$lanIp`:$Port"
        }
    } catch {
    }
    return $null
}

function Test-LunaApiHttp {
    param([int]$Port)
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "$AppUrl`:$Port/health" -TimeoutSec 4
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Test-LunaHttp {
    param([int]$Port)
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "$AppUrl`:$Port" -TimeoutSec 4
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Wait-LunaHttp {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 90
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-LunaHttp -Port $Port) {
            return $true
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Wait-LunaApiHttp {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 60
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-LunaApiHttp -Port $Port) {
            return $true
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Test-LunaLocalOpenerHttp {
    param([int]$Port)
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "$AppUrl`:$Port/health" -TimeoutSec 4
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Wait-LunaLocalOpenerHttp {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 45
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-LunaLocalOpenerHttp -Port $Port) {
            return $true
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Test-DockerApiAvailable {
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & docker version 1>$null 2>$null
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Wait-DockerApi {
    param([int]$TimeoutSeconds = 90)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-DockerApiAvailable) {
            return $true
        }
        Start-Sleep -Seconds 3
    }
    return $false
}

function Get-LunaStreamlitProcesses {
    Get-CimInstance Win32_Process |
        Where-Object {
            $_.Name -eq "python.exe" -and
            $_.CommandLine -and
            $_.CommandLine -match "streamlit" -and
            $_.CommandLine -match "app[\\/]+main\.py"
        }
}

function Get-LunaApiProcesses {
    Get-CimInstance Win32_Process |
        Where-Object {
            $_.Name -eq "python.exe" -and
            $_.CommandLine -and
            $_.CommandLine -match "uvicorn" -and
            $_.CommandLine -match "luna\.backend_api:app"
        }
}

function Get-LunaLocalOpenerProcesses {
    Get-CimInstance Win32_Process |
        Where-Object {
            $_.Name -eq "python.exe" -and
            $_.CommandLine -and
            $_.CommandLine -match "luna_local_opener\.py"
        }
}

function Get-ProcessPortFromCommandLine {
    param([string]$CommandLine)
    $commandText = if ($null -eq $CommandLine) { "" } else { $CommandLine }
    $match = [regex]::Match($commandText, "--server\.port(?:=|\s+)(\d+)")
    if ($match.Success) {
        return [int]$match.Groups[1].Value
    }
    return $DefaultLocalPort
}

function Stop-LunaLocalProcesses {
    $processes = @(Get-LunaStreamlitProcesses)
    foreach ($process in $processes) {
        try {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop
            Write-Host "Cerrada instancia local duplicada PID $($process.ProcessId)." -ForegroundColor Yellow
        } catch {
            Write-Warning "No se pudo cerrar la instancia local PID $($process.ProcessId): $($_.Exception.Message)"
        }
    }

    $apiProcesses = @(Get-LunaApiProcesses)
    foreach ($process in $apiProcesses) {
        try {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop
            Write-Host "Cerrada instancia backend duplicada PID $($process.ProcessId)." -ForegroundColor Yellow
        } catch {
            Write-Warning "No se pudo cerrar la instancia backend PID $($process.ProcessId): $($_.Exception.Message)"
        }
    }
}

function Ensure-LunaLocalOpener {
    if (Test-LunaLocalOpenerHttp -Port $LocalOpenerPort) {
        Write-Host "Local opener ya estaba activo en $AppUrl`:$LocalOpenerPort." -ForegroundColor Green
        return
    }

    $openerProcesses = @(Get-LunaLocalOpenerProcesses)
    foreach ($process in $openerProcesses) {
        try {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop
            Write-Host "Cerrada instancia local opener duplicada PID $($process.ProcessId)." -ForegroundColor Yellow
        } catch {
            Write-Warning "No se pudo cerrar el local opener PID $($process.ProcessId): $($_.Exception.Message)"
        }
    }

    Write-Host "Levantando local opener en el puerto $LocalOpenerPort..." -ForegroundColor Cyan
    Remove-Item $LocalOpenerOutLog, $LocalOpenerErrLog -ErrorAction SilentlyContinue
    Start-Process `
        -FilePath "python" `
        -ArgumentList @("luna_local_opener.py") `
        -WorkingDirectory $ProjectRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $LocalOpenerOutLog `
        -RedirectStandardError $LocalOpenerErrLog | Out-Null

    if (-not (Wait-LunaLocalOpenerHttp -Port $LocalOpenerPort)) {
        throw "LUNA local opener no respondio en el puerto $LocalOpenerPort."
    }
}

function Start-DockerDesktopEngine {
    if (Test-DockerApiAvailable) {
        return
    }

    Write-Host "Docker API no disponible. Reiniciando Docker Desktop..." -ForegroundColor Yellow
    Get-Process | Where-Object { $_.ProcessName -match "Docker Desktop|com\.docker|docker-sandbox" } |
        ForEach-Object {
            try {
                Stop-Process -Id $_.Id -Force -ErrorAction Stop
            } catch {
            }
        }

    Start-Sleep -Seconds 3
    if (-not (Test-Path $DockerDesktopExe)) {
        throw "No se encontro Docker Desktop en $DockerDesktopExe."
    }

    Start-Process $DockerDesktopExe | Out-Null
    if (-not (Wait-DockerApi -TimeoutSeconds 120)) {
        throw "Docker Desktop no recupero el engine a tiempo."
    }
}

function Test-DockerServiceRunning {
    try {
        $services = docker compose ps --services --status running 2>$null
        return $services -contains $DockerService
    } catch {
        return $false
    }
}

function Verify-LunaDockerStack {
    if (-not (Wait-LunaApiHttp -Port $ApiPort -TimeoutSeconds 90)) {
        throw "LUNA backend HTTP no respondio en el puerto $ApiPort."
    }
    if (-not (Wait-LunaHttp -Port $DockerPort -TimeoutSeconds 120)) {
        throw "LUNA frontend no respondio en el puerto $DockerPort."
    }
}

function Get-FreePort {
    param([int]$StartPort)
    $port = $StartPort
    while ($true) {
        $listeners = Get-NetTCPConnection -LocalPort $port -ErrorAction SilentlyContinue
        if (-not $listeners) {
            return $port
        }
        $port += 1
    }
}

Push-Location $ProjectRoot
try {
    if ($Mode -eq "Docker") {
        Stop-LunaLocalProcesses
        Ensure-LunaLocalOpener
        Start-DockerDesktopEngine

        if (-not (Test-DockerServiceRunning) -or -not (Test-LunaHttp -Port $DockerPort)) {
            Write-Host "Levantando LUNA en Docker..." -ForegroundColor Cyan
            try {
                docker compose up -d --build | Out-Null
            } catch {
                Start-DockerDesktopEngine
                docker compose up -d --build | Out-Null
            }
        } else {
            Write-Host "LUNA Docker ya estaba activa." -ForegroundColor Green
        }

        Verify-LunaDockerStack

        $url = "$AppUrl`:$DockerPort"
        $lanUrl = Get-LunaLanUrl -Port $DockerPort
        Write-Host "LUNA lista en $url" -ForegroundColor Green
        Write-Host "Backend LUNA en $AppUrl`:$ApiPort" -ForegroundColor Green
        if ($lanUrl) {
            Write-Host "LUNA LAN en $lanUrl" -ForegroundColor Green
        }
        if (-not $NoOpenBrowser) {
            Start-Process $url | Out-Null
        }
        return
    }

    if ((Test-DockerApiAvailable) -and (Test-DockerServiceRunning) -and (Test-LunaHttp -Port $DockerPort)) {
        $targetPort = Get-FreePort -StartPort ($DockerPort + 1)
        Write-Host "Docker ya usa el puerto $DockerPort. La instancia local arrancara en $targetPort." -ForegroundColor Yellow
    } else {
        $targetPort = Get-FreePort -StartPort $DefaultLocalPort
    }

    Ensure-LunaLocalOpener

    $existingLocal = @(Get-LunaStreamlitProcesses)
    $existingApi = @(Get-LunaApiProcesses)
    if ($existingLocal.Count -gt 0) {
        $first = $existingLocal[0]
        $port = Get-ProcessPortFromCommandLine -CommandLine $first.CommandLine
        $url = "$AppUrl`:$port"
        $lanUrl = Get-LunaLanUrl -Port $port
        Write-Host "Ya existe una instancia local en $url (PID $($first.ProcessId))." -ForegroundColor Green
        if ($lanUrl) {
            Write-Host "LUNA LAN en $lanUrl" -ForegroundColor Green
        }
        if (-not $NoOpenBrowser) {
            Start-Process $url | Out-Null
        }
        return
    }

    if ($existingApi.Count -eq 0 -or -not (Test-LunaApiHttp -Port $ApiPort)) {
        Write-Host "Levantando backend LUNA local en el puerto $ApiPort..." -ForegroundColor Cyan
        Remove-Item $LocalBackendOutLog, $LocalBackendErrLog -ErrorAction SilentlyContinue
        Start-Process `
            -FilePath "python" `
            -ArgumentList @("-m", "uvicorn", "luna.backend_api:app", "--host", "127.0.0.1", "--port", "$ApiPort") `
            -WorkingDirectory $ProjectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $LocalBackendOutLog `
            -RedirectStandardError $LocalBackendErrLog | Out-Null

        if (-not (Wait-LunaApiHttp -Port $ApiPort)) {
            throw "LUNA backend local no respondio en el puerto $ApiPort."
        }
    } else {
        Write-Host "Backend LUNA local ya estaba activo en $AppUrl`:$ApiPort." -ForegroundColor Green
    }

    Write-Host "Levantando LUNA local en el puerto $targetPort..." -ForegroundColor Cyan
    $previousApiUrl = $env:LUNA_API_URL
    $env:LUNA_API_URL = "$AppUrl`:$ApiPort"
    try {
        Remove-Item $LocalUiOutLog, $LocalUiErrLog -ErrorAction SilentlyContinue
        $process = Start-Process `
            -FilePath "python" `
            -ArgumentList @("-m", "streamlit", "run", "app/main.py", "--server.port", "$targetPort") `
            -WorkingDirectory $ProjectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $LocalUiOutLog `
            -RedirectStandardError $LocalUiErrLog `
            -PassThru
    }
    finally {
        if ($null -eq $previousApiUrl) {
            Remove-Item Env:LUNA_API_URL -ErrorAction SilentlyContinue
        } else {
            $env:LUNA_API_URL = $previousApiUrl
        }
    }

    if (-not (Wait-LunaHttp -Port $targetPort)) {
        throw "LUNA local no respondio en el puerto $targetPort."
    }

    $url = "$AppUrl`:$targetPort"
    $lanUrl = Get-LunaLanUrl -Port $targetPort
    Write-Host "LUNA local lista en $url (PID $($process.Id))." -ForegroundColor Green
    Write-Host "Backend LUNA en $AppUrl`:$ApiPort" -ForegroundColor Green
    if ($lanUrl) {
        Write-Host "LUNA LAN en $lanUrl" -ForegroundColor Green
    }
    if (-not $NoOpenBrowser) {
        Start-Process $url | Out-Null
    }
}
finally {
    Pop-Location
}
