$ErrorActionPreference = 'Stop'
$created = 0
$skipped = 0
$failed = 0
$unprocessed = 0
$deviceResults = @()

function Test-DevicePort($DeviceAddress, $DevicePort, $TimeoutSeconds) {
    $client = New-Object System.Net.Sockets.TcpClient
    $waitHandle = $null
    try {
        $pending = $client.BeginConnect($DeviceAddress, $DevicePort, $null, $null)
        $waitHandle = $pending.AsyncWaitHandle
        if (-not $waitHandle.WaitOne($TimeoutSeconds * 1000)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch { return $false }
    finally {
        $client.Close()
        if ($null -ne $waitHandle) { $waitHandle.Close() }
    }
}

try {
    $config = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'ip.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $addresses = @()
    foreach ($value in @($config.ip)) {
        $address = $null
        if (-not [System.Net.IPAddress]::TryParse([string]$value, [ref]$address) -or
            $address.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
            throw ('Invalid Raspberry Pi IPv4 address in ip.json: ' + $value)
        }
        if ($addresses -notcontains $address.ToString()) { $addresses += $address.ToString() }
    }
    if ($addresses.Count -eq 0) { throw 'Set at least one IPv4 address in ip.json.' }
    $port = 8766
    if ($null -ne $config.port) { $port = [int]$config.port }
    if ($port -lt 1 -or $port -gt 65535) { throw 'Invalid port in ip.json.' }
    $connectTimeout = 3
    $uploadTimeout = 15
    if ($null -ne $config.connect_timeout_seconds) { $connectTimeout = [int]$config.connect_timeout_seconds }
    if ($null -ne $config.upload_timeout_seconds) { $uploadTimeout = [int]$config.upload_timeout_seconds }
    if ($connectTimeout -lt 1 -or $connectTimeout -gt 60 -or $uploadTimeout -lt 1 -or $uploadTimeout -gt 300) {
        throw 'Timeouts must be 1-60 seconds (connect) and 1-300 seconds (upload).'
    }
    $files = @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'pcb') -File | Where-Object { $_.Extension -ceq '.json' } | Sort-Object Name)
    if ($files.Count -eq 0) { throw 'No .json files found in the pcb folder.' }
    Write-Host ('Devices: {0} | Files per device: {1}' -f $addresses.Count, $files.Count)
    $deviceNumber = 0
    foreach ($address in $addresses) {
        $deviceNumber++
        $deviceCreated = 0
        $deviceSkipped = 0
        $deviceFailed = 0
        $deviceErrors = @()
        $destinationShown = $false
        $url = 'http://{0}:{1}/api/pcb/import' -f $address, $port
        Write-Host ('Device [{0}/{1}]: {2}' -f $deviceNumber, $addresses.Count, $address)
        if (-not (Test-DevicePort $address $port $connectTimeout)) {
            Write-Host ('[OFFLINE] {0}:{1} - continuing to next device.' -f $address, $port) -ForegroundColor Yellow
            $unprocessed += $files.Count
            $deviceResults += [pscustomobject]@{ip=$address; status='offline'; added=0; skipped=0; failed=0; unprocessed=$files.Count; errors=@('Connection failed or timed out.')}
            continue
        }
        Write-Host ('Target: {0} | JSON files: {1}' -f $url, $files.Count)
        foreach ($file in $files) {
            try {
                if ($file.Length -gt 5MB) { throw 'File exceeds 5 MiB.' }
                $body = @{
                    name = $file.Name
                    content_base64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($file.FullName))
                } | ConvertTo-Json -Compress
                $result = Invoke-RestMethod -Uri $url -Method Post -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec $uploadTimeout -Proxy $null
                if (-not $destinationShown) {
                    if ($result.directory) {
                        Write-Host ('Server PCB directory: ' + $result.directory)
                    } else {
                        Write-Host 'Server PCB directory: unavailable (older server). Uploads use the running GUI project folder, which may differ from the SMB share.'
                    }
                    $destinationShown = $true
                }
                if ($result.status -eq 'created') {
                    $created++; $deviceCreated++
                    Write-Host ('[ADDED] ' + $file.Name) -ForegroundColor Green
                } elseif ($result.status -eq 'skipped') {
                    $skipped++; $deviceSkipped++
                    Write-Host ('[SKIP ] ' + $file.Name)
                } else { throw 'Unexpected server response.' }
            } catch {
                $failed++; $deviceFailed++
                $message = $_.Exception.Message
                if ($_.ErrorDetails.Message) { $message += ' ' + $_.ErrorDetails.Message }
                $deviceErrors += ($file.Name + ': ' + $message)
                Write-Host ('[FAIL ] {0}: {1}' -f $file.Name, $message) -ForegroundColor Red
                if ($_.Exception -is [System.Net.WebException] -and $null -eq $_.Exception.Response) {
                    Write-Host '[DISCONNECTED] Remaining files deferred; continuing to next device.' -ForegroundColor Yellow
                    break
                }
            }
        }
        $remaining = $files.Count - $deviceCreated - $deviceSkipped - $deviceFailed
        $unprocessed += $remaining
        $deviceStatus = if ($deviceFailed -gt 0 -or $remaining -gt 0) { 'incomplete' } else { 'complete' }
        $deviceResults += [pscustomobject]@{ip=$address; status=$deviceStatus; added=$deviceCreated; skipped=$deviceSkipped; failed=$deviceFailed; unprocessed=$remaining; errors=$deviceErrors}
        Write-Host ('Device {0}: Added: {1}, Skipped: {2}, Failed: {3}' -f $address, $deviceCreated, $deviceSkipped, $deviceFailed)
    }
    Write-Host ($deviceResults | Select-Object ip,status,added,skipped,failed,unprocessed | Format-Table -AutoSize | Out-String)
    Write-Host ('Done. Added: {0}, Skipped: {1}, Failed: {2}' -f $created, $skipped, $failed)
    Write-Host ('Unprocessed file/device pairs: {0}' -f $unprocessed)
    $reportPath = Join-Path $PSScriptRoot 'sync-result.json'
    [pscustomobject]@{finished_at=(Get-Date -Format o); files_per_device=$files.Count; devices=$deviceResults} |
        ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding UTF8
    Write-Host ('Report: ' + $reportPath)
    if ($failed -gt 0 -or $unprocessed -gt 0) { exit 1 }
    exit 0
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
