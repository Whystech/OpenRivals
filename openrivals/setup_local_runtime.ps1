param(
    [Parameter(Mandatory=$true)][string]$ProjectRoot,
    [ValidateSet('Apply','Check')][string]$Mode = 'Check',
    [switch]$Client,
    [switch]$FirewallOnly
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $ProjectRoot).Path
$private = Join-Path $root 'data\private'
$bin = Join-Path $root 'runtime\Server46\Bin'
$executables = @('PreServer','LogServer','IMServer','FieldServer','NPCServer')
$programs = @($executables | ForEach-Object { @{Name=$_; Path=(Join-Path $bin "$_.exe")} })
if ($Client) {
    $clientRoot = Join-Path $root 'runtime\ACEonline46'
    $programs += @(
        @{Name='Client32'; Path=(Join-Path $clientRoot 'Engine.atm')},
        @{Name='Client64'; Path=(Join-Path $clientRoot 'Engine_64.atm')},
        @{Name='Updater'; Path=(Join-Path $clientRoot 'Updater.atm')}
    )
}
$registry = 'HKLM:\SOFTWARE\Microsoft\Microsoft SQL Server\MSSQL16.OPENRIVALS\MSSQLServer'
$tcp = Join-Path $registry 'SuperSocketNetLib\Tcp'
# NetSecurity requires unicast endpoints, excluding IPv6 loopback and multicast.
$remote = @('1.0.0.0-126.255.255.255','128.0.0.0-255.255.255.254','::2-feff:ffff:ffff:ffff:ffff:ffff:ffff:ffff')

try {
    if ($FirewallOnly -and -not $Client) { throw 'Firewall-only setup requires the explicit Client switch.' }
    foreach ($program in $programs) {
        if (-not (Test-Path -LiteralPath $program.Path)) {
            throw "Missing bundled executable: $($program.Name)"
        }
    }
    foreach ($library in @('System32\d3dx9_43.dll','SysWOW64\d3dx9_43.dll')) {
        if (-not (Test-Path -LiteralPath (Join-Path $env:SystemRoot $library) -PathType Leaf)) {
            throw 'Install the packaged Microsoft legacy DirectX runtime using dashboard setup.'
        }
    }
    if (@(Get-NetFirewallProfile | Where-Object { -not $_.Enabled }).Count) {
        throw 'All Windows Firewall profiles must be enabled before starting the bundled servers.'
    }
    if ($Mode -eq 'Apply') {
        $gameListeners = @(Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -ge 15100 -and $_.LocalPort -le 15104 })
        if ($gameListeners.Count) { throw 'Stop the game servers before changing SQL runtime settings.' }
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'This explicit setup operation requires administrator approval.'
        }
        if (-not $FirewallOnly) {
            $seeds = Join-Path $root 'runtime\Server46\DB'
            if (-not (Test-Path -LiteralPath $seeds -PathType Container)) {
                throw 'Missing packaged seed backup directory.'
            }
            if ((Get-Item -LiteralPath $seeds).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'The packaged seed directory cannot be a reparse point.'
            }
            & icacls.exe $seeds /grant 'NT SERVICE\MSSQL$OPENRIVALS:(OI)(CI)RX' | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not grant SQL read access to packaged seed backups.' }
            New-Item -ItemType Directory -Path $private -Force | Out-Null
            $grants = @("*$($identity.User.Value):(OI)(CI)F", '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F')
            & icacls.exe $private /inheritance:r /grant:r $grants | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not protect the private runtime directory.' }
            $before = Join-Path $private 'system-before.json'
            if (-not (Test-Path -LiteralPath $before)) {
                $snapshot = @{
                    LoginMode = (Get-ItemProperty $registry).LoginMode
                    Tcp = Get-ItemProperty $tcp | Select-Object Enabled,ListenOnAllIPs
                    Addresses = @(Get-ChildItem $tcp | ForEach-Object {
                        Get-ItemProperty $_.PSPath | Select-Object PSChildName,Enabled,TcpPort,TcpDynamicPorts
                    })
                }
                $snapshot | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $before -Encoding UTF8
            }
            $loopback = @(Get-ChildItem $tcp | Where-Object {
                (Get-ItemProperty $_.PSPath).IpAddress -eq '127.0.0.1'
            })
            if ($loopback.Count -ne 1) { throw 'Expected exactly one SQL IPv4 loopback registry entry.' }
        }
        foreach ($program in $programs) {
            $name = $program.Name
            foreach ($direction in @('Inbound','Outbound')) {
                $ruleName = "OpenRivals-$name-$direction"
                $existing = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
                if ($existing) {
                    $application = $existing | Get-NetFirewallApplicationFilter
                    if ($application.Program -ne $program.Path) {
                        throw "Existing firewall rule belongs to a different installation: $ruleName"
                    }
                    $existing | Set-NetFirewallRule -Enabled True -Action Block -Profile Any -RemoteAddress $remote | Out-Null
                } else {
                    New-NetFirewallRule -Name $ruleName -DisplayName $ruleName -Group 'OpenRivals local runtime' `
                        -Direction $direction -Action Block -Profile Any -Enabled True `
                        -Program $program.Path -RemoteAddress $remote | Out-Null
                }
            }
        }
        if (-not $FirewallOnly) {
            foreach ($key in Get-ChildItem $tcp) {
                if ($key.PSChildName -eq 'IPAll') { continue }
                Set-ItemProperty $key.PSPath Enabled -Value 0
                Set-ItemProperty $key.PSPath TcpDynamicPorts -Value ''
                Set-ItemProperty $key.PSPath TcpPort -Value ''
            }
            Set-ItemProperty $loopback[0].PSPath Enabled -Value 1
            Set-ItemProperty $loopback[0].PSPath TcpPort -Value '14333'
            Set-ItemProperty $tcp Enabled -Value 1
            Set-ItemProperty $tcp ListenOnAllIPs -Value 0
            Set-ItemProperty (Join-Path $tcp 'IPAll') TcpDynamicPorts -Value ''
            Set-ItemProperty (Join-Path $tcp 'IPAll') TcpPort -Value ''
            Set-ItemProperty $registry LoginMode -Value 2
            $config = Join-Path $root 'runtime\Server46\config\global.cfg'
            & icacls.exe $config /inheritance:r /grant:r "*$($identity.User.Value):F" '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not protect the game database configuration.' }
            Restart-Service -Name 'MSSQL$OPENRIVALS'
            $deadline = (Get-Date).AddSeconds(30)
            do {
                Start-Sleep -Milliseconds 500
                $listener = @(Get-NetTCPConnection -State Listen -LocalPort 14333 -ErrorAction SilentlyContinue)
            } until ($listener.Count -or (Get-Date) -ge $deadline)
        }
    }
    $listener = @(Get-NetTCPConnection -State Listen -LocalPort 14333 -ErrorAction SilentlyContinue)
    $service = Get-CimInstance Win32_Service -Filter 'Name="MSSQL$OPENRIVALS"'
    if ($listener.Count -ne 1 -or $listener[0].LocalAddress -ne '127.0.0.1' -or
        $listener[0].OwningProcess -ne $service.ProcessId) {
        throw 'The dedicated SQL instance must listen only on 127.0.0.1:14333.'
    }
    $other = @(Get-NetTCPConnection -State Listen -OwningProcess $service.ProcessId |
        Where-Object { $_.LocalAddress -notin @('127.0.0.1','::1') })
    if ($other.Count) {
        if ($Mode -eq 'Apply') { Stop-Service -Name 'MSSQL$OPENRIVALS' }
        throw 'SQL unexpectedly opened a non-loopback listener; do not start the game servers.'
    }
    foreach ($program in $programs) {
        $name = $program.Name
        foreach ($direction in @('Inbound','Outbound')) {
            $rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name "OpenRivals-$name-$direction"
            $application = $rule | Get-NetFirewallApplicationFilter
            $addresses = @($rule | Get-NetFirewallAddressFilter | Select-Object -ExpandProperty RemoteAddress)
            if ($rule.Enabled -ne 'True' -or $rule.Action -ne 'Block' -or
                $rule.Direction -ne $direction -or $rule.Profile -ne 'Any' -or
                $application.Program -ne $program.Path -or
                @(Compare-Object ($remote | Sort-Object) ($addresses | Sort-Object)).Count) {
                throw "Required local-only firewall protection is missing or changed: $name/$direction"
            }
        }
    }
    @{ready=$true; sql_address='127.0.0.1:14333'; remote_game_access='blocked'} | ConvertTo-Json -Compress
} catch {
    if ($Mode -eq 'Apply') {
        [IO.File]::WriteAllText((Join-Path $root 'data\runtime-setup-error.txt'), "$_`r`n$($_.InvocationInfo.PositionMessage)")
    }
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
