$ErrorActionPreference = 'Stop'
$encoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $encoding
[Console]::OutputEncoding = $encoding
$connection = $null
$command = $null
$adapter = $null

try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    if ($request.database -notin @('master', 'atum2_db_account', 'atum2_db_1', 'atum2_db_arena')) {
        throw 'Unsupported OpenRivals database.'
    }
    $builder = New-Object System.Data.SqlClient.SqlConnectionStringBuilder
    $builder['Data Source'] = 'lpc:.\OPENRIVALS'
    $builder['Initial Catalog'] = $request.database
    $builder['Integrated Security'] = $true
    $builder['Encrypt'] = $false
    $builder['Connect Timeout'] = 3
    $builder['Application Name'] = 'OpenRivals'
    $connection = New-Object System.Data.SqlClient.SqlConnection($builder.ConnectionString)
    $connection.Open()
    $command = $connection.CreateCommand()
    $command.CommandText = 'SET NOCOUNT ON; ' + $request.sql
    $command.CommandTimeout = 30
    foreach ($parameter in $request.parameters) {
        $type = [System.Enum]::Parse([System.Data.SqlDbType], $parameter.type, $true)
        $sqlParameter = $command.Parameters.Add($parameter.name, $type)
        if ($parameter.size) {
            $sqlParameter.Size = $parameter.size
        }
        if ($null -eq $parameter.value) {
            $sqlParameter.Value = [DBNull]::Value
        } else {
            $sqlParameter.Value = $parameter.value
        }
    }
    $adapter = New-Object System.Data.SqlClient.SqlDataAdapter($command)
    $dataset = New-Object System.Data.DataSet
    [void]$adapter.Fill($dataset)
    $tables = New-Object System.Collections.ArrayList
    foreach ($table in $dataset.Tables) {
        $rows = New-Object System.Collections.ArrayList
        foreach ($row in $table.Rows) {
            $item = [ordered]@{}
            foreach ($column in $table.Columns) {
                $value = $row[$column]
                if ($value -is [DBNull]) { $value = $null }
                if ($value -is [DateTime]) { $value = $value.ToString('o') }
                $item[$column.ColumnName] = $value
            }
            [void]$rows.Add($item)
        }
        [void]$tables.Add(@{ rows = @($rows.ToArray()) })
    }
    @{ tables = @($tables.ToArray()) } | ConvertTo-Json -Depth 12 -Compress
} catch {
    @{ error = $_.Exception.Message } | ConvertTo-Json -Compress
    exit 1
} finally {
    if ($null -ne $adapter) { $adapter.Dispose() }
    if ($null -ne $command) { $command.Dispose() }
    if ($null -ne $connection) { $connection.Dispose() }
}
