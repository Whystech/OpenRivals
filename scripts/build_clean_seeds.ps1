param(
    [Parameter(Mandatory=$true)][string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
Import-Module SQLPS -DisableNameChecking
$output = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $output) { throw 'Use a new empty output directory for each seed build.' }
New-Item -ItemType Directory -Path $output | Out-Null
$builderSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$grants = & icacls.exe $output /grant "*${builderSid}:(OI)(CI)F" 'NT SERVICE\MSSQL$OPENRIVALS:(OI)(CI)M'
if ($LASTEXITCODE -ne 0) { throw 'Could not grant the builder and dedicated SQL service access to seed output.' }
$server = New-Object Microsoft.SqlServer.Management.Smo.Server('lpc:.\OPENRIVALS')
$server.ConnectionContext.StatementTimeout = 180
$names = [ordered]@{
    atum2_db_account = 'acc.bak'
    atum2_db_1 = 'db_1.bak'
    atum2_db_arena = 'arena.bak'
}
$result = @()
try {
    foreach ($name in $names.Keys) {
        $source = $server.Databases[$name]
        if ($null -eq $source) { throw "Missing source schema: $name" }
        $temporary = 'OpenRivalsSeed_' + [Guid]::NewGuid().ToString('N')
        $destination = New-Object Microsoft.SqlServer.Management.Smo.Database($server, $temporary)
        $destination.Collation = $source.Collation
        $destination.CompatibilityLevel = $source.CompatibilityLevel
        $connection = $null
        $readerConnection = $null
        $created = $false
        try {
            $destination.Create()
            $created = $true
            $destination.SetOwner('sa')
            $destination.RecoveryModel = [Microsoft.SqlServer.Management.Smo.RecoveryModel]::Simple
            $destination.Alter()
            $builder = New-Object System.Data.SqlClient.SqlConnectionStringBuilder
            $builder['Data Source'] = 'lpc:.\OPENRIVALS'
            $builder['Initial Catalog'] = $temporary
            $builder['Integrated Security'] = $true
            $builder['Application Name'] = 'OpenRivals clean seed builder'
            $connection = New-Object System.Data.SqlClient.SqlConnection($builder.ConnectionString)
            $connection.Open()
            $scripter = New-Object Microsoft.SqlServer.Management.Smo.Scripter($server)
            $scripter.Options.WithDependencies = $true
            $scripter.Options.IncludeDatabaseContext = $false
            $scripter.Options.ScriptOwner = $false
            $scripter.Options.Permissions = $false
            $scripter.Options.ExtendedProperties = $false
            $scripter.Options.DriAll = $true
            $scripter.Options.Indexes = $true
            $scripter.Options.Triggers = $true
            $objects = @($source.Tables | Where-Object { -not $_.IsSystemObject })
            $objects += @($source.Views | Where-Object { -not $_.IsSystemObject })
            $objects += @($source.StoredProcedures | Where-Object { -not $_.IsSystemObject })
            $objects += @($source.UserDefinedFunctions | Where-Object { -not $_.IsSystemObject })
            $objects += @($source.UserDefinedDataTypes)
            $objects += @($source.UserDefinedTableTypes)
            [Microsoft.SqlServer.Management.Sdk.Sfc.Urn[]]$urns = @($objects | ForEach-Object { $_.Urn })
            $tree = $scripter.DiscoverDependencies($urns, $true)
            $walker = New-Object Microsoft.SqlServer.Management.Smo.DependencyWalker($server)
            $wanted = New-Object 'System.Collections.Generic.HashSet[string]'
            $seen = New-Object 'System.Collections.Generic.HashSet[string]'
            foreach ($urn in $urns) { [void]$wanted.Add($urn.Value) }
            $ordered = @()
            foreach ($node in $walker.WalkDependencies($tree)) {
                if ($wanted.Contains($node.Urn.Value) -and $seen.Add($node.Urn.Value)) {
                    $ordered += $node.Urn
                }
            }
            if ($seen.Count -ne $wanted.Count) { throw 'Schema dependency discovery omitted requested objects.' }
            # Defer table binding for procedures that qualify their original database.
            $types = @('UserDefinedDataType', 'UserDefinedTableType', 'UserDefinedFunction')
            $ordered = @($ordered | Where-Object { $_.Type -in $types }) +
                @($ordered | Where-Object { $_.Type -eq 'StoredProcedure' }) +
                @($ordered | Where-Object { $_.Type -notin ($types + @('StoredProcedure')) })
            $scripter.Options.WithDependencies = $false
            $repairs = @()
            foreach ($urn in $ordered) {
            foreach ($batch in $scripter.Script([Microsoft.SqlServer.Management.Sdk.Sfc.Urn[]]@($urn))) {
                if ($urn.Type -eq 'StoredProcedure' -and $urn.GetAttribute('Name') -eq 'atum_UpdateHappyHourEventDate') {
                    $pattern = '(?i)(INSERT\s+INTO\s+atum2_db_account\.dbo\.ti_HappyHourEvent)\s+(VALUES\s*\()'
                    if ([regex]::Matches($batch, $pattern).Count -eq 1) {
                        $columns = '(ServerGroupID,DayOfWeek,StartTime,EndTime,EXPRate,SPIRate,EXPRepairRate,' +
                            'DropItemRate,DropRareItemRate,WarPointRate,InfluenceType,MinLevel,MaxLevel)'
                        $batch = [regex]::Replace($batch, $pattern, ('$1 ' + $columns + ' $2'))
                        $repairs += 'atum_UpdateHappyHourEventDate: name the original 13 insert columns; newer nullable columns retain defaults.'
                    }
                }
                if ($batch -match '(?im)^\s*(USE\s+|ALTER\s+DATABASE\s+)') {
                    throw 'A schema script attempted to change database context.'
                }
                $command = $connection.CreateCommand()
                try {
                    $command.CommandTimeout = 180
                    $command.CommandText = $batch
                    try { [void]$command.ExecuteNonQuery() }
                    catch {
                        $declaration = [regex]::Match($batch, '(?im)^\s*CREATE\s+(?:PROCEDURE|FUNCTION|VIEW|TABLE)\s+\S+')
                        throw "Schema batch failed ($($declaration.Value.Trim())): $($_.Exception.Message)"
                    }
                } finally { $command.Dispose() }
            }
            }
            $builder['Initial Catalog'] = $name
            $readerConnection = New-Object System.Data.SqlClient.SqlConnection($builder.ConnectionString)
            $readerConnection.Open()
            $templates = @($source.Tables | Where-Object { -not $_.IsSystemObject -and $_.Name.StartsWith('ti_') })
            $rowsCopied = [long]0
            $templateCounts = @()
            foreach ($table in $templates) {
                if (@($table.Columns | Where-Object { $_.Name -match 'Account|Password|Email|IPAddr' }).Count) {
                    throw 'A template table contains identity-related columns; refusing to copy it.'
                }
                $columns = @($table.Columns | Where-Object { -not $_.Computed -and $_.DataType.Name -ne 'timestamp' })
                $fields = @($columns | ForEach-Object { '[' + $_.Name.Replace(']',']]') + ']' }) -join ','
                $qualified = '[' + $table.Schema.Replace(']',']]') + '].[' + $table.Name.Replace(']',']]') + ']'
                $command = $readerConnection.CreateCommand()
                $reader = $null
                $bulk = $null
                try {
                    $command.CommandTimeout = 180
                    $command.CommandText = "SELECT $fields FROM $qualified"
                    $reader = $command.ExecuteReader([System.Data.CommandBehavior]::SequentialAccess)
                    $options = [System.Data.SqlClient.SqlBulkCopyOptions]::KeepIdentity -bor
                        [System.Data.SqlClient.SqlBulkCopyOptions]::KeepNulls -bor
                        [System.Data.SqlClient.SqlBulkCopyOptions]::TableLock
                    $bulk = New-Object System.Data.SqlClient.SqlBulkCopy($connection, $options, $null)
                    $bulk.DestinationTableName = $qualified
                    $bulk.BulkCopyTimeout = 180
                    $bulk.EnableStreaming = $true
                    foreach ($column in $columns) { [void]$bulk.ColumnMappings.Add($column.Name, $column.Name) }
                    $bulk.WriteToServer($reader)
                } finally {
                    if ($null -ne $bulk) { $bulk.Dispose() }
                    if ($null -ne $reader) { $reader.Dispose() }
                    $command.Dispose()
                }
                $counts = @()
                foreach ($countConnection in @($readerConnection, $connection)) {
                    $countCommand = $countConnection.CreateCommand()
                    try {
                        $countCommand.CommandTimeout = 180
                        $countCommand.CommandText = "SELECT COUNT_BIG(*) FROM $qualified"
                        $counts += [long]$countCommand.ExecuteScalar()
                    } finally { $countCommand.Dispose() }
                }
                if ($counts[0] -ne $counts[1]) { throw "Template row count mismatch: $qualified" }
                $rowsCopied += $counts[1]
                $templateCounts += @{table=$qualified;rows=$counts[1]}
            }
            $destination.Tables.Refresh()
            foreach ($table in $destination.Tables) {
                if ($table.IsSystemObject) { continue }
                $table.Refresh()
                if (-not $table.Name.StartsWith('ti_')) {
                    $qualified = '[' + $table.Schema.Replace(']',']]') + '].[' + $table.Name.Replace(']',']]') + ']'
                    $countCommand = $connection.CreateCommand()
                    try {
                        $countCommand.CommandText = "SELECT COUNT_BIG(*) FROM $qualified"
                        if ([long]$countCommand.ExecuteScalar() -ne 0) {
                            throw 'A non-template table is populated; refusing to create a seed backup.'
                        }
                    } finally { $countCommand.Dispose() }
                }
            }
            foreach ($collection in @('Tables','Views','StoredProcedures','UserDefinedFunctions')) {
                $destination.$collection.Refresh()
                $expected = @($source.$collection | Where-Object { -not $_.IsSystemObject }).Count
                $actual = @($destination.$collection | Where-Object { -not $_.IsSystemObject }).Count
                if ($expected -ne $actual) { throw "Schema object count mismatch: $collection" }
            }
            $backup = New-Object Microsoft.SqlServer.Management.Smo.Backup
            $backup.Action = [Microsoft.SqlServer.Management.Smo.BackupActionType]::Database
            $backup.Database = $temporary
            $backup.Initialize = $true
            $backup.Checksum = $true
            $path = Join-Path $output $names[$name]
            $backup.Devices.AddDevice($path, [Microsoft.SqlServer.Management.Smo.DeviceType]::File)
            $backup.SqlBackup($server)
            $verify = New-Object Microsoft.SqlServer.Management.Smo.Restore
            $verify.Devices.AddDevice($path, [Microsoft.SqlServer.Management.Smo.DeviceType]::File)
            if (-not $verify.SqlVerify($server)) { throw 'Seed backup verification failed.' }
            $result += @{database=$name;file=$names[$name];template_tables=$templates.Count;
                template_rows=$rowsCopied;templates=$templateCounts;non_template_rows=0;schema_repairs=$repairs;
                sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()}
            Write-Host "Verified fresh schema/template-only seed: $name"
        } finally {
            if ($null -ne $readerConnection) { $readerConnection.Dispose() }
            if ($null -ne $connection) { $connection.Dispose() }
            if ($created) { $server.KillDatabase($temporary) }
        }
    }
    @{version=1;fresh_schema_only=$true;databases=$result} | ConvertTo-Json -Depth 6 |
        Set-Content -LiteralPath (Join-Path $output 'seeds.json') -Encoding UTF8
} finally { $server.ConnectionContext.Disconnect() }
