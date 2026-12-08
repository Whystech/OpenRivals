param(
    [Parameter(Mandatory=$true)][string]$Program,
    [Parameter(Mandatory=$true)][string]$Address,
    [switch]$Internet,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
try {
    $programPath = (Resolve-Path -LiteralPath $Program).Path
    $ip = [System.Net.IPAddress]::Parse($Address)
    if ($ip.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork -or
        $Address -eq '0.0.0.0' -or [System.Net.IPAddress]::IsLoopback($ip)) {
        throw 'Choose an assigned LAN IPv4 address.'
    }
    if (-not (Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Address -ErrorAction SilentlyContinue)) {
        throw 'The host address is not assigned to this computer.'
    }
    if (@(Get-NetFirewallProfile | Where-Object { -not $_.Enabled }).Count) {
        throw 'All Windows Firewall profiles must remain enabled.'
    }
    $name = 'OpenRivals-Paired-Peer-15105'
    $remoteScope = if ($Internet) { 'Any' } else { 'LocalSubnet' }
    $existing = Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue
    if ($existing -and ($existing | Get-NetFirewallApplicationFilter).Program -ne $programPath) {
        throw 'The peer firewall rule belongs to a different application.'
    }
    if ($Apply) {
        $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'Windows administrator approval is required.'
        }
        if ($existing) { $existing | Remove-NetFirewallRule }
        New-NetFirewallRule -Name $name -DisplayName 'OpenRivals multiplayer peer' `
            -Group 'OpenRivals paired multiplayer' -Direction Inbound -Action Allow `
            -Enabled True -Profile Private -Program $programPath -Protocol TCP -LocalPort 15105 `
            -LocalAddress $Address -RemoteAddress $remoteScope | Out-Null
    }
    $rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name $name
    $ports = $rule | Get-NetFirewallPortFilter
    $addresses = $rule | Get-NetFirewallAddressFilter
    if ($rule.Enabled -ne 'True' -or $rule.Action -ne 'Allow' -or $rule.Profile -ne 'Private' -or
        $rule.Direction -ne 'Inbound' -or $ports.LocalPort -ne '15105' -or $ports.Protocol -ne 'TCP' -or
        $addresses.LocalAddress -ne $Address -or $addresses.RemoteAddress -ne $remoteScope -or
        ($rule | Get-NetFirewallApplicationFilter).Program -ne $programPath) {
        throw 'The scoped peer firewall rule is missing or changed.'
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
