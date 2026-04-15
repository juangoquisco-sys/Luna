param(
    [string]$HostName = "127.0.0.1",
    [int]$UiPort = 8502,
    [int]$ApiPort = 8602,
    [int]$DbPort = 5434
)

$ErrorActionPreference = "Stop"

function Test-HttpOk {
    param(
        [string]$Url,
        [int]$TimeoutSec = 5
    )
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec $TimeoutSec
        return @{
            ok = ($response.StatusCode -eq 200)
            status = $response.StatusCode
            body = $response.Content
        }
    } catch {
        return @{
            ok = $false
            status = 0
            body = $_.Exception.Message
        }
    }
}

$checks = @(
    @{
        name = "PostgreSQL"
        ok = (Test-NetConnection $HostName -Port $DbPort -WarningAction SilentlyContinue).TcpTestSucceeded
        detail = "$HostName`:$DbPort"
    },
    @{
        name = "Backend TCP"
        ok = (Test-NetConnection $HostName -Port $ApiPort -WarningAction SilentlyContinue).TcpTestSucceeded
        detail = "$HostName`:$ApiPort"
    },
    @{
        name = "Frontend TCP"
        ok = (Test-NetConnection $HostName -Port $UiPort -WarningAction SilentlyContinue).TcpTestSucceeded
        detail = "$HostName`:$UiPort"
    }
)

$apiHealth = Test-HttpOk -Url "http://$HostName`:$ApiPort/health"
$uiHealth = Test-HttpOk -Url "http://$HostName`:$UiPort/healthz"
$uiRoot = Test-HttpOk -Url "http://$HostName`:$UiPort/"

$checks += @{
    name = "Backend /health"
    ok = $apiHealth.ok
    detail = $apiHealth.body
}
$checks += @{
    name = "Frontend /healthz"
    ok = $uiHealth.ok
    detail = $uiHealth.body
}
$checks += @{
    name = "Frontend /"
    ok = $uiRoot.ok
    detail = "HTTP " + $uiRoot.status
}

$failed = @($checks | Where-Object { -not $_.ok })

foreach ($check in $checks) {
    $color = if ($check.ok) { "Green" } else { "Red" }
    $status = if ($check.ok) { "OK" } else { "FAIL" }
    Write-Host ("[{0}] {1} - {2}" -f $status, $check.name, $check.detail) -ForegroundColor $color
}

if ($failed.Count -gt 0) {
    exit 1
}

exit 0
