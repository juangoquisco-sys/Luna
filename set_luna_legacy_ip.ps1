param(
    [string]$LegacyIp = "172.16.10.105",
    [int]$PrefixLength = 24,
    [string]$InterfaceAlias = "Ethernet",
    [int]$Port = 8502
)

$ErrorActionPreference = "Stop"

function Test-IsAdministrator {
    $currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($currentIdentity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-Step {
    param([string]$Message)
    Write-Host "==> $Message" -ForegroundColor Cyan
}

if (-not (Test-IsAdministrator)) {
    Write-Error "Ejecuta este script como Administrador. Necesita permisos elevados para agregar la IP secundaria $LegacyIp."
}

$existing = Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias $InterfaceAlias -ErrorAction Stop |
    Where-Object { $_.IPAddress -eq $LegacyIp }
if ($existing) {
    Write-Host "La IP $LegacyIp ya esta asignada al adaptador $InterfaceAlias." -ForegroundColor Green
    exit 0
}

Write-Step "Verificando si $LegacyIp ya esta ocupada en la red"
$reply = Test-Connection -ComputerName $LegacyIp -Count 2 -Quiet
$neighbor = Get-NetNeighbor -AddressFamily IPv4 -IPAddress $LegacyIp -ErrorAction SilentlyContinue |
    Where-Object { $_.LinkLayerAddress -and $_.LinkLayerAddress -ne "00-00-00-00-00-00" -and $_.State -notin @("Unreachable", "Incomplete") }

if ($reply -or $neighbor) {
    Write-Error "La IP $LegacyIp parece estar en uso. No se asignara para evitar conflicto."
}

Write-Step "Agregando $LegacyIp/$PrefixLength al adaptador $InterfaceAlias"
New-NetIPAddress `
    -InterfaceAlias $InterfaceAlias `
    -IPAddress $LegacyIp `
    -PrefixLength $PrefixLength `
    -SkipAsSource $true `
    -ErrorAction Stop | Out-Null

Start-Sleep -Seconds 2

Write-Step "Validando puerto $Port en $LegacyIp"
$listen = Test-NetConnection -ComputerName $LegacyIp -Port $Port -WarningAction SilentlyContinue

if ($listen.TcpTestSucceeded) {
    Write-Host "Listo. LUNA deberia responder en http://$LegacyIp`:$Port/" -ForegroundColor Green
    exit 0
}

Write-Warning "La IP secundaria se agrego, pero el puerto $Port no respondio todavia."
Write-Host "Revisa que Docker o Streamlit sigan levantados y prueba http://$LegacyIp`:$Port/" -ForegroundColor Yellow
