param(
    [ValidateSet('Check','CheckMedia','Elevate','Apply','LaunchRepair','LaunchRemove','Remove')][string]$Mode = 'Check',
    [string]$SqlInstaller = '',
    [string]$CallerSid = '',
    [switch]$StartSqlOnly
)
# Fixed privileged entry point. Never accepts commands, scripts or project roots.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$setup = Join-Path $PSScriptRoot 'setup_local_runtime.ps1'
$serviceName = 'MSSQL$OPENRIVALS'
$instanceKey = 'HKLM:\SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL'
$rebootFile = Join-Path $root 'data\installation-reboot.json'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

function Test-Busy {
    $names = @('PreServer.exe','LogServer.exe','IMServer.exe','FieldServer.exe','NPCServer.exe',
        'Engine.atm','Engine_64.atm','Engine.exe','Engine_64.exe','Updater.atm')
    if (@(Get-CimInstance Win32_Process | Where-Object { $_.Name -in $names }).Count) { return $true }
    return (@(Get-NetTCPConnection -State Listen | Where-Object {
        ($_.LocalPort -ge 15100 -and $_.LocalPort -le 15104)
    }).Count -gt 0)
}

function Get-Instance {
    $mapping = Get-ItemProperty -LiteralPath $instanceKey -ErrorAction SilentlyContinue
    $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
    $instance = if ($mapping) { $mapping.OPENRIVALS } else { $null }
    if (($instance -and $instance -ne 'MSSQL16.OPENRIVALS') -or
        ($service -and -not $instance) -or ($instance -and -not $service)) {
        throw 'OpenRivalsSqlPartial'
    }
    if ($service) {
        $command = (Get-CimInstance Win32_Service -Filter 'Name="MSSQL$OPENRIVALS"').PathName
        $executable = if ($command -match '^\s*"([^"]+\.exe)"') { $Matches[1] }
            elseif ($command -match '^\s*(.+?\.exe)(?:\s|$)') { $Matches[1] }
            else { throw 'OpenRivalsSqlPartial' }
        if (-not (Test-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($executable)) -PathType Leaf)) {
            throw 'OpenRivalsSqlBinaryMissing'
        }
    }
    return [bool]($instance -and $service)
}

function Test-Reboot {
    if (Test-Path -LiteralPath $rebootFile) {
        $saved = Get-Content -LiteralPath $rebootFile -Raw | ConvertFrom-Json
        $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')
        if ($saved.boot -eq $boot) { return $true }
    }
    return ((Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') -or
        (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired'))
}

function Invoke-GuardedSetup([string]$Operation) {
    # Redirect through Process rather than PowerShell's native-error stream:
    # a failed read-only Check must return false, not terminate this helper.
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = "$PSHOME\powershell.exe"
    $start.Arguments = "-NoLogo -NoProfile -NonInteractive -File `"$setup`" -ProjectRoot `"$root`" -Mode $Operation -Client"
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $process.WaitForExit()
        [void]$stdout.GetAwaiter().GetResult()
        [void]$stderr.GetAwaiter().GetResult()
        return $process.ExitCode
    } finally { $process.Dispose() }
}

function Test-SystemReady {
    return ((Invoke-GuardedSetup 'Check') -eq 0)
}

function Assert-LocalFile([string]$Path) {
    $item = Get-Item -LiteralPath $Path
    if ($item.PSIsContainer -or $item.Extension -ne '.exe' -or
        $item.FullName.StartsWith('\\') -or $item.FullName -notmatch '^[A-Za-z]:\\') {
        throw 'A local offline SQL engine setup.exe is required.'
    }
    $drive = New-Object System.IO.DriveInfo([IO.Path]::GetPathRoot($item.FullName))
    if ($drive.DriveType -ne [IO.DriveType]::Fixed) { throw 'Copy SQL media to a local fixed drive first.' }
    $parent = $item
    while ($null -ne $parent) {
        if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'SQL media cannot use reparse points.' }
        $parent = if ($parent -is [IO.FileInfo]) { $parent.Directory } else { $parent.Parent }
    }
    return $item.FullName
}

function Open-VerifiedMedia([string]$Path) {
    $media = Assert-LocalFile $Path
    # Keep the verified image immutable until the caller finishes using it.
    $handle = [IO.File]::Open($media, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    try {
        $signature = Get-AuthenticodeSignature -LiteralPath $media
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)' -or
            $signature.SignerCertificate.Subject -notmatch '(^|,\s*)CN=Microsoft Corporation(,|$)') {
            throw 'SQL media must have a valid Microsoft Authenticode signature.'
        }
        $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($media)
        if ($version.ProductMajorPart -ne 16 -or $version.ProductName -notlike '*SQL Server*' -or
            $version.OriginalFilename -notmatch '^(?:SQLEXPR(?:_x64(?:_[A-Za-z]+)?)?|boxstub_sql)\.exe$' -or
            $version.FileDescription -notlike '*Express*' -or (Get-Item -LiteralPath $media).Length -lt 100MB) {
            throw 'Use the full offline SQL Server 2022 Express SQLEXPR engine installer, not a downloader or another edition.'
        }
        return @{Path=$media; Handle=$handle}
    } catch {
        $handle.Dispose()
        throw
    }
}

function Install-LegacyDirectX {
    $libraries = @((Join-Path $env:SystemRoot 'System32\d3dx9_43.dll'),
        (Join-Path $env:SystemRoot 'SysWOW64\d3dx9_43.dll'))
    if (@($libraries | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) }).Count -eq 0) { return }
    $media = Assert-LocalFile (Join-Path $root 'installers\directx_Jun2010_redist.exe')
    $handle = [IO.File]::Open($media, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    $temporary = $null
    $setupHandle = $null
    try {
        $signature = Get-AuthenticodeSignature -LiteralPath $media
        $expected = '053f76dcbb28802e23341b6a787e3b0791c0fa5c8d4d011b1044172dbf89c73b'
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)' -or
            (Get-FileHash -LiteralPath $media -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) {
            throw 'The packaged Microsoft DirectX offline runtime failed verification.'
        }
        $temporary = Join-Path ([IO.Path]::GetTempPath()) ('OpenRivalsDirectX-' + [Guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $temporary | Out-Null
        $extractor = Start-Process -FilePath $media -ArgumentList @('/Q',"/T:`"$temporary`"") -Wait -PassThru
        if ($extractor.ExitCode -ne 0) { throw 'DirectX offline extraction failed.' }
        $setup = Assert-LocalFile (Join-Path $temporary 'DXSETUP.exe')
        $setupHandle = [IO.File]::Open($setup, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
        $signature = Get-AuthenticodeSignature -LiteralPath $setup
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)') {
            throw 'The extracted Microsoft DirectX setup failed signature verification.'
        }
        $process = Start-Process -FilePath $setup -WorkingDirectory $temporary -ArgumentList @('/silent') -Wait -PassThru
        if ($process.ExitCode -ne 0) { throw 'DirectX runtime installation failed.' }
        if (@($libraries | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) }).Count) {
            throw 'The required DirectX helper libraries are still missing.'
        }
    } finally {
        if ($null -ne $setupHandle) { $setupHandle.Dispose() }
        $handle.Dispose()
        if ($null -ne $temporary -and (Test-Path -LiteralPath $temporary)) {
            Remove-Item -LiteralPath $temporary -Recurse -Force
        }
    }
}

try {
    if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) {
        throw 'Use 64-bit Windows PowerShell for SQL Server 2022 setup.'
    }
    if ($Mode -eq 'Check') {
        $installed = Get-Instance
        $running = $installed -and (Get-Service -Name $serviceName).Status -eq 'Running'
        $ready = if ($running) { Test-SystemReady } else { $false }
        @{sql_installed=$installed; sql_running=$running; system_ready=$ready; busy=(Test-Busy);
            reboot_required=(Test-Reboot)} | ConvertTo-Json -Compress
        exit 0
    }
    if ($Mode -eq 'CheckMedia') {
        $verified = Open-VerifiedMedia (Join-Path $root 'installers\SQLEXPR_x64_ENU.exe')
        try {
            @{available=$true} | ConvertTo-Json -Compress
        } finally { $verified.Handle.Dispose() }
        exit 0
    }
    if (Test-Busy) { throw 'Stop the game and native servers before setup.' }
    if ($Mode -eq 'LaunchRepair') {
        $verified = Open-VerifiedMedia (Join-Path $root 'installers\SQLEXPR_x64_ENU.exe')
        try {
            # Microsoft Setup handles its own elevation and lets the user choose
            # Maintenance > Repair for the dedicated OPENRIVALS instance.
            $process = Start-Process -FilePath $verified.Path -Wait -PassThru
            if ($process.ExitCode -ne 0) { throw 'Microsoft SQL Setup did not finish successfully.' }
        } finally { $verified.Handle.Dispose() }
        @{completed=$true} | ConvertTo-Json -Compress
        exit 0
    }
    if ($Mode -eq 'LaunchRemove') {
        $helper = $PSCommandPath.Replace("'", "''")
        $sid = $identity.User.Value
        $command = "& '$helper' -Mode Remove -CallerSid '$sid'; exit `$LASTEXITCODE"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
        try {
            $process = Start-Process -FilePath "$PSHOME\powershell.exe" -Verb RunAs -Wait -PassThru `
                -ArgumentList @('-NoLogo','-NoProfile','-NonInteractive','-EncodedCommand',$encoded)
        } catch {
            if ($_.Exception.HResult -eq -2147023673 -or
                $_.Exception.InnerException.NativeErrorCode -eq 1223) { exit 42 }
            throw
        }
        if ($process.ExitCode -in @(42,45,3010)) { exit $process.ExitCode }
        if ($process.ExitCode -ne 0) { throw 'Microsoft SQL Setup could not remove OPENRIVALS.' }
        @{completed=$true} | ConvertTo-Json -Compress
        exit 0
    }
    if ($Mode -eq 'Elevate') {
        # No privileged Python, panel, game or caller-supplied script.
        $helper = $PSCommandPath.Replace("'", "''")
        $media = $SqlInstaller.Replace("'", "''")
        $sid = $identity.User.Value
        $startSwitch = if ($StartSqlOnly) { ' -StartSqlOnly' } else { '' }
        $command = "& '$helper' -Mode Apply -CallerSid '$sid' -SqlInstaller '$media'$startSwitch; exit `$LASTEXITCODE"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
        try {
            $process = Start-Process -FilePath "$PSHOME\powershell.exe" -Verb RunAs -Wait -PassThru `
                -ArgumentList @('-NoLogo','-NoProfile','-NonInteractive','-EncodedCommand',$encoded)
        } catch {
            if ($_.Exception.HResult -eq -2147023673 -or
                $_.Exception.InnerException.NativeErrorCode -eq 1223) { exit 42 }
            throw
        }
        if ($process.ExitCode -eq 3010) { exit 3010 }
        if ($process.ExitCode -in @(43,44,45)) { exit $process.ExitCode }
        if ($process.ExitCode -ne 0) { throw 'Elevated setup failed or was cancelled.' }
        @{completed=$true} | ConvertTo-Json -Compress
        exit 0
    }
    if (-not $isAdmin -or $CallerSid -ne $identity.User.Value) { exit 45 }
    if (Test-Reboot) { exit 3010 }
    if ($Mode -eq 'Remove') {
        $mapping = Get-ItemProperty -LiteralPath $instanceKey -ErrorAction SilentlyContinue
        if ($mapping -and $mapping.OPENRIVALS -and $mapping.OPENRIVALS -ne 'MSSQL16.OPENRIVALS') {
            throw 'Unexpected OPENRIVALS instance identity.'
        }
        if (-not $mapping.OPENRIVALS -and -not (Get-Service -Name $serviceName -ErrorAction SilentlyContinue)) {
            throw 'No registered OPENRIVALS instance exists to remove.'
        }
        $verified = Open-VerifiedMedia (Join-Path $root 'installers\SQLEXPR_x64_ENU.exe')
        try {
            if (Test-Busy) { throw 'Game or native servers started during SQL removal.' }
            $process = Start-Process -FilePath $verified.Path -Wait -PassThru `
                -ArgumentList @('/Q','/ACTION=Uninstall','/INSTANCENAME=OPENRIVALS',
                    '/FEATURES=SQLENGINE','/IACCEPTSQLSERVERLICENSETERMS')
            if ($process.ExitCode -in @(3010,1641)) { exit 3010 }
            if ($process.ExitCode -ne 0) { throw 'Microsoft SQL Setup failed to remove OPENRIVALS.' }
        } finally { $verified.Handle.Dispose() }
        $mapping = Get-ItemProperty -LiteralPath $instanceKey -ErrorAction SilentlyContinue
        if ($mapping.OPENRIVALS -or (Get-Service -Name $serviceName -ErrorAction SilentlyContinue)) {
            throw 'OPENRIVALS remains registered after Microsoft SQL Setup.'
        }
        @{completed=$true} | ConvertTo-Json -Compress
        exit 0
    }
    $installed = Get-Instance
    if ($StartSqlOnly) {
        if (-not $installed) { throw 'The dedicated OPENRIVALS SQL instance is not installed.' }
        $service = Get-Service -Name $serviceName
        if ($service.Status -ne 'Running') {
            Start-Service -Name $serviceName
            $service.WaitForStatus([ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(30))
        }
        # Return before any firewall/configuration changes. The unelevated
        # worker must inspect existing databases before deciding what is safe.
        @{completed=$true} | ConvertTo-Json -Compress
        exit 0
    }
    if (-not $installed) {
        if (-not $SqlInstaller) { throw 'Supply the local Microsoft SQL Server 2022 Express offline SQLEXPR installer.' }
        # Reverify after UAC, even if discovery already checked packaged media.
        $verified = Open-VerifiedMedia $SqlInstaller
        $media = $verified.Path
        try {
            if (Test-Busy) { throw 'Game or native servers started during setup.' }
            $account = $identity.Name
            # No SQL password on the command line. The guarded runtime routine
            # creates the restricted game login later using parameterized SQL.
            & $media /Q /ACTION=Install /FEATURES=SQLENGINE /INSTANCENAME=OPENRIVALS `
                /INSTANCEID=OPENRIVALS /IACCEPTSQLSERVERLICENSETERMS /UpdateEnabled=False `
                /SQLSYSADMINACCOUNTS="$account" /TCPENABLED=0 /NPENABLED=0 `
                /SQLSVCSTARTUPTYPE=Automatic *> $null
            $exitCode = $LASTEXITCODE
        } finally { $verified.Handle.Dispose() }
        if ($exitCode -in @(3010,1641)) {
            $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')
            New-Item -ItemType Directory -Path (Join-Path $root 'data') -Force | Out-Null
            @{boot=$boot} | ConvertTo-Json | Set-Content -LiteralPath $rebootFile -Encoding UTF8
            exit 3010
        }
        if ($exitCode -ne 0 -or -not (Get-Instance)) { throw 'SQL offline engine setup did not complete.' }
    }
    if (Test-Busy) { throw 'Game or native servers started during setup.' }
    Install-LegacyDirectX
    # Critical no-op path: never restart SQL or reapply policy on a ready machine.
    if (-not (Test-SystemReady)) {
        if ((Invoke-GuardedSetup 'Apply') -ne 0) { throw 'Guarded SQL setup failed.' }
    }
    if (-not (Test-SystemReady)) { throw 'System verification failed.' }
    @{completed=$true} | ConvertTo-Json -Compress
    exit 0
} catch {
    # Deliberately do not print exception text, paths, SQL output or credentials.
    if ($_.Exception.Message -eq 'OpenRivalsSqlBinaryMissing') { exit 43 }
    if ($_.Exception.Message -eq 'OpenRivalsSqlPartial') { exit 44 }
    [Console]::Error.WriteLine('OpenRivals system setup failed. Check offline SQL/DirectX media, UAC and the dedicated OPENRIVALS instance.')
    exit 1
}
