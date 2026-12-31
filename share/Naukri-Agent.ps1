# Naukri Agent - host launcher for Windows (PowerShell 5.1 or newer). macOS / Linux use naukri-agent.sh.
#
#   naukri-agent            start everything (first run also installs what is missing) and open the dashboard
#   naukri-agent stop       stop all runs, close the agent's Chromium, then stop the container (your data stays)
#   naukri-agent update     pull the newest version, keep all data, start again
#   naukri-agent status     what is running, and what to do if something is not
#   naukri-agent uninstall  stop and remove it (asks before deleting your data)
#   options: -Yes (answer yes to questions)   -NoOpen (do not open the dashboard)
#
# Makes sure Docker or Podman works, makes sure an open-source Chromium (blue icon, never Google Chrome) is available, starts that Chromium
# on YOUR screen with a private debugging port (127.0.0.1 only), starts the backend + dashboard container, waits until both answer and
# opens the dashboard already signed in. A container cannot open windows on your desktop, which is why Chromium runs here.
#
# No param() block on purpose: this file is also run as   docker run --rm <image> host-launcher-ps1 | Out-String | iex

$ErrorActionPreference = 'Stop'
$DefaultImage = 'docker.io/sadanchandra99/naukri-agent:latest'   # replaced with the real image name when the image prints this file (this must stay the ONLY occurrence)
if ($DefaultImage -like '__DEFAULT_*') { $DefaultImage = 'naukri-agent:latest' }
$Image = if ($env:NAUKRI_IMAGE) { $env:NAUKRI_IMAGE } else { $DefaultImage }
$HomeDir = if ($env:NAUKRI_HOME) { $env:NAUKRI_HOME } else { Join-Path $env:USERPROFILE '.naukri-agent' }
$Container = if ($env:NAUKRI_CONTAINER) { $env:NAUKRI_CONTAINER } else { 'naukri-agent' }
$DataVolume = if ($env:NAUKRI_DATA_VOLUME) { $env:NAUKRI_DATA_VOLUME } else { 'naukri-agent-data' }
$ConfigVolume = if ($env:NAUKRI_CONFIG_VOLUME) { $env:NAUKRI_CONFIG_VOLUME } else { 'naukri-agent-config' }
$ProfileDir = Join-Path $HomeDir 'chromium-profile'
$StateFile = Join-Path $HomeDir 'state.json'
$DefaultDashPort = 8742
$DefaultCdpPort = 9222

# The pinned open-source Chromium build (official Chromium snapshot bucket, ~Chromium 159 stable). One place to update.
$ChromiumUrl = 'https://commondatastorage.googleapis.com/chromium-browser-snapshots/Win_x64/1739871/chrome-win.zip'
$ChromiumSha256 = '1f64ba54679753406996d4f67de232fe9eb0f9ded142a172ed66791cdb37895e'
$ChromiumPin = 'Win_x64/1739871'

$Yes = $false; $NoOpen = $false; $Command = 'start'
foreach ($a in $args) {
    switch -regex ("$a") {
        '^(start|stop|update|status|uninstall)$' { $Command = "$a" }
        '^-(y|yes)$' { $Yes = $true }
        '^-(noopen|no-open)$' { $NoOpen = $true }
        '^(-h|--help|help|-help)$' { Get-Content $PSCommandPath -TotalCount 11 | ForEach-Object { $_ -replace '^# ?', '' }; return }
        default { throw "unknown option '$a' (try: naukri-agent help)" }
    }
}

function Say($m) { Write-Host $m }
function Fail($m) { throw $m }
# Run a program (docker/podman) without PowerShell 5.1 turning anything it writes to stderr into a terminating error: with
# $ErrorActionPreference='Stop', a harmless engine warning (e.g. "WARNING: No blkio throttle.read_bps_device support in windows")
# would abort the launcher. Real failures are still caught through $LASTEXITCODE.
function Native {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $args[0] @($args | Select-Object -Skip 1) } finally { $ErrorActionPreference = $old }
}
function Ask-Yes($q) {
    if ($Yes) { return $true }
    if ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
        $r = Read-Host "$q [y/N]"
        return ($r -match '^(y|yes)$')
    }
    return $false
}
function Have($n) { return [bool](Get-Command $n -ErrorAction SilentlyContinue) }

function Get-State { if (Test-Path $StateFile) { try { return Get-Content $StateFile -Raw | ConvertFrom-Json } catch { } }; return [pscustomobject]@{} }
function Set-State($key, $value) {
    New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
    $s = Get-State
    if ($s.PSObject.Properties[$key]) { $s.$key = $value } else { $s | Add-Member -NotePropertyName $key -NotePropertyValue $value }
    $s | ConvertTo-Json | Set-Content -Path $StateFile -Encoding UTF8
}
function State-Get($key) { $s = Get-State; if ($s.PSObject.Properties[$key]) { return $s.$key }; return $null }

function Port-Busy($p) { return [bool](Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) }
function Free-Port($first) {
    $p = [int]$first
    while (Port-Busy $p) { $p++; if ($p -ge $first + 50) { Fail "no free port found near $first" } }
    return $p
}

# ---------------------------------------------------------------- container engine (Docker or Podman)
$script:Engine = $null
function Engine-Works($e) { if (-not (Have $e)) { return $false }; Native $e info *> $null; return ($LASTEXITCODE -eq 0) }
function Ensure-Engine {
    if ($env:NAUKRI_ENGINE) {
        if (-not (Engine-Works $env:NAUKRI_ENGINE)) { Fail "the container engine '$($env:NAUKRI_ENGINE)' is not installed or not running" }
        $script:Engine = $env:NAUKRI_ENGINE; return
    }
    foreach ($e in 'docker', 'podman') { if (Engine-Works $e) { $script:Engine = $e; return } }
    if (Have 'docker') {
        $dd = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
        if (Test-Path $dd) {
            Say 'Starting Docker Desktop (this can take a minute)...'
            Start-Process $dd
            for ($i = 0; $i -lt 45; $i++) { if (Engine-Works 'docker') { $script:Engine = 'docker'; return }; Start-Sleep 2 }
        }
    }
    if (Have 'podman') {
        $has = (Native podman machine list --format '{{.Name}}' 2>$null)
        if (-not $has) {
            if (Ask-Yes 'Podman needs a one-time setup (downloads about 1 GB). Do it now?') { Native podman machine init } else { Fail 'Podman is not set up: run  podman machine init' }
        }
        Say 'Starting Podman...'
        Native podman machine start *> $null
        if (Engine-Works 'podman') { $script:Engine = 'podman'; return }
    }
    if (-not (Have 'docker') -and -not (Have 'podman')) {
        if ((Have 'winget') -and (Ask-Yes 'Neither Docker nor Podman is installed. Install Podman (free) with winget now?')) {
            winget install -e --id RedHat.Podman
            Fail 'Podman was installed. Close this window, open a NEW PowerShell and run the same command again (Windows needs that to find it).'
        }
        Fail "You need Docker or Podman first (one-time install), then run this again.`n  winget install -e --id RedHat.Podman        (free)`n  or Docker Desktop: https://www.docker.com/products/docker-desktop/`n  Note: Docker Desktop can need a paid licence at companies; Podman is free."
    }
    Fail 'Docker/Podman is installed but not running. Start it (Docker Desktop app, or: podman machine start) and run this again.'
}

# ---------------------------------------------------------------- the launcher installs itself (when started from the image: ... | Out-String | iex)
function Self-Install {
    if ($PSCommandPath -and (Test-Path $PSCommandPath)) { return $false }
    New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
    Say "Installing the launcher into $HomeDir ..."
    Native $script:Engine image inspect $Image *> $null
    if ($LASTEXITCODE -ne 0) { Native $script:Engine pull $Image | Out-Null; if ($LASTEXITCODE -ne 0) { Fail "could not download $Image (check your internet connection, and that the image is public)" } }
    $text = (Native $script:Engine run --rm $Image host-launcher-ps1) -join "`n"
    if (-not $text) { Fail 'could not copy the launcher out of the image' }
    $ps1 = Join-Path $HomeDir 'naukri-agent.ps1'
    [IO.File]::WriteAllText($ps1, $text, (New-Object Text.UTF8Encoding $true))
    $cmd = "@powershell -NoProfile -ExecutionPolicy Bypass -File `"$ps1`" %*"
    Set-Content -Path (Join-Path $HomeDir 'naukri-agent.cmd') -Value $cmd -Encoding ASCII
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (-not ($userPath -split ';' | Where-Object { $_ -eq $HomeDir })) { [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $HomeDir), 'User') }
    $desktop = [Environment]::GetFolderPath('Desktop')
    if ($desktop -and (Test-Path $desktop)) { Set-Content -Path (Join-Path $desktop 'Naukri Agent.cmd') -Value "@`"$HomeDir\naukri-agent.cmd`" start" -Encoding ASCII }
    & powershell -NoProfile -ExecutionPolicy Bypass -File $ps1 $Command $(if ($Yes) { '-Yes' }) $(if ($NoOpen) { '-NoOpen' })
    return $true
}

# ---------------------------------------------------------------- Chromium
function Find-Chromium {
    if ($env:NAUKRI_CHROMIUM -and (Test-Path $env:NAUKRI_CHROMIUM)) { return $env:NAUKRI_CHROMIUM }
    foreach ($c in @((Join-Path $HomeDir 'chromium\chrome-win\chrome.exe'), (Join-Path $env:LOCALAPPDATA 'Chromium\Application\chrome.exe'), (Join-Path $env:ProgramFiles 'Chromium\Application\chrome.exe'))) {
        if (Test-Path $c) { return $c }
    }
    return $null
}
function Download-Chromium {
    Say 'Downloading Chromium (about 380 MB, one time)...'
    New-Item -ItemType Directory -Force -Path (Join-Path $HomeDir 'tmp') | Out-Null
    $zip = Join-Path $HomeDir 'tmp\chromium.zip'
    $ProgressPreference = 'SilentlyContinue'
    try { Invoke-WebRequest -Uri $ChromiumUrl -OutFile $zip -UseBasicParsing -TimeoutSec 1800 } catch { Remove-Item $zip -Force -ErrorAction SilentlyContinue; Fail 'the Chromium download failed (check your internet connection)' }
    $got = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower()
    if ($got -ne $ChromiumSha256) {
        Remove-Item $zip -Force
        Fail "the downloaded Chromium does not match its checksum, so it was deleted and NOT used.`n  expected $ChromiumSha256`n  got      $got"
    }
    $new = Join-Path $HomeDir 'chromium.new'
    Remove-Item $new -Recurse -Force -ErrorAction SilentlyContinue
    Expand-Archive -Path $zip -DestinationPath $new -Force
    Remove-Item (Join-Path $HomeDir 'chromium') -Recurse -Force -ErrorAction SilentlyContinue
    Move-Item $new (Join-Path $HomeDir 'chromium')
    Remove-Item $zip -Force
    Set-Content -Path (Join-Path $HomeDir 'chromium\.pin') -Value $ChromiumPin
}
function Ensure-Chromium {
    $pinFile = Join-Path $HomeDir 'chromium\.pin'
    if ((Test-Path $pinFile) -and ((Get-Content $pinFile -Raw).Trim() -ne $ChromiumPin) -and -not $env:NAUKRI_CHROMIUM) {
        Say 'A newer Chromium is pinned: replacing the downloaded one.'; Remove-Item (Join-Path $HomeDir 'chromium') -Recurse -Force
    }
    $script:Chromium = Find-Chromium
    if (-not $script:Chromium) { Download-Chromium; $script:Chromium = Find-Chromium; if (-not $script:Chromium) { Fail 'Chromium could not be set up' } }
}
function Cdp-Up($port) { try { Invoke-WebRequest -Uri "http://127.0.0.1:$port/json/version" -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true } catch { return $false } }
function Chromium-Procs {
    Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine -like "*user-data-dir=$ProfileDir*" }
}
function Start-Chromium {
    $port = State-Get 'cdp_port'
    if ($port -and (Cdp-Up $port) -and (Chromium-Procs)) { Say "Chromium is already running (port $port)."; $script:CdpPort = $port; return }
    $script:CdpPort = Free-Port $DefaultCdpPort; Set-State 'cdp_port' $script:CdpPort
    New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null
    Say 'Starting Chromium...'
    Start-Process -FilePath $script:Chromium -ArgumentList @("--remote-debugging-port=$($script:CdpPort)", '--enable-automation', "--user-data-dir=$ProfileDir", '--no-first-run', '--no-default-browser-check')
    for ($i = 0; $i -lt 60; $i++) { if (Cdp-Up $script:CdpPort) { return }; Start-Sleep 2 }
    Fail "Chromium did not answer on port $($script:CdpPort). Close any Chromium windows of the agent and run this again."
}
function Stop-Chromium {
    $procs = @(Chromium-Procs); if ($procs.Count -eq 0) { return }
    Say "Closing the agent's Chromium..."
    foreach ($p in $procs) { if ($p.CommandLine -notmatch '--type=') { (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue).CloseMainWindow() | Out-Null } }
    for ($i = 0; $i -lt 10 -and @(Chromium-Procs).Count -gt 0; $i++) { Start-Sleep 1 }
    foreach ($p in @(Chromium-Procs)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
}

# ---------------------------------------------------------------- container
function Container-Running { $r = (Native $script:Engine inspect -f '{{.State.Running}}' $Container 2>$null); return ($r -eq 'true') }
function Container-Exists { Native $script:Engine inspect $Container *> $null; return ($LASTEXITCODE -eq 0) }
function Dash-Up($port) { try { Invoke-WebRequest -Uri "http://127.0.0.1:$port/api/v1/health" -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true } catch { return $false } }
function Read-Token { try { return ((Native $script:Engine exec $Container cat /data/api_token 2>$null) -join '').Trim() } catch { return '' } }

function Start-Container {
    $port = State-Get 'dash_port'
    if ((Container-Running) -and $port -and (Dash-Up $port)) { Say 'The agent is already running.'; $script:DashPort = $port; return }
    if (Container-Exists) { Native $script:Engine rm -f $Container *> $null }
    $first = if ($env:NAUKRI_DASHBOARD_PORT) { $env:NAUKRI_DASHBOARD_PORT } elseif ($port) { $port } else { $DefaultDashPort }
    $script:DashPort = Free-Port $first; Set-State 'dash_port' $script:DashPort
    Native $script:Engine image inspect $Image *> $null
    if ($LASTEXITCODE -ne 0) { Say 'Downloading the agent (one time)...'; Native $script:Engine pull $Image | Out-Null; if ($LASTEXITCODE -ne 0) { Fail "could not download $Image" } }
    # A ".env" filled in next to this script (the share folder) is kept in the launcher's own folder, so the Desktop icon uses it too.
    $envFile = Join-Path $HomeDir '.env'
    if ($PSScriptRoot -and ($PSScriptRoot -ne $HomeDir) -and (Test-Path (Join-Path $PSScriptRoot '.env'))) { Copy-Item (Join-Path $PSScriptRoot '.env') $envFile -Force }
    $envArgs = @(); if (Test-Path $envFile) { $envArgs = @('-v', "${envFile}:/app/share/.env:ro") }   # read-only inside the container
    Say 'Starting the agent...'
    Native $script:Engine run -d --name $Container --restart unless-stopped --stop-timeout 60 @envArgs `
        -p "127.0.0.1:$($script:DashPort):8000" --add-host host.docker.internal:host-gateway `
        -e "DASHBOARD_HOST_PORT=$($script:DashPort)" -e "NA_BROWSER__REMOTE_URL=http://host.docker.internal:$($script:CdpPort)" `
        -v "${ConfigVolume}:/app/config" -v "${DataVolume}:/data" $Image | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail 'the agent container could not be started' }
    for ($i = 0; $i -lt 60; $i++) { if (Dash-Up $script:DashPort) { return }; Start-Sleep 2 }
    Fail "The agent did not come up. See what it says with:  $($script:Engine) logs $Container"
}
function Open-Dashboard {
    $tok = Read-Token; $url = "http://localhost:$($script:DashPort)/"; if ($tok) { $url += "#token=$tok" }
    Say ''; Say "  Ready.  Dashboard: $url"; Say '  Stop it any time with:  naukri-agent stop'
    if (-not $NoOpen) { Start-Process $url }
}

# ---------------------------------------------------------------- commands
function Cmd-Start {
    Ensure-Engine
    if (Self-Install) { return }
    Ensure-Chromium
    Start-Chromium
    Start-Container
    Open-Dashboard
}
function Cmd-Stop {
    Ensure-Engine
    if (Container-Running) {
        $port = State-Get 'dash_port'; $tok = Read-Token
        if ($port -and $tok) {
            Say 'Stopping all runs (each closes its own browser windows)...'
            try { Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$port/api/v1/system/quiesce" -Headers @{ Authorization = "Bearer $tok" } -TimeoutSec 70 | Out-Null }
            catch { Write-Warning 'could not ask the agent to stop its runs; stopping anyway' }
        }
    }
    Stop-Chromium
    if (Container-Exists) { Say 'Stopping the agent...'; Native $script:Engine stop -t 60 $Container *> $null; Native $script:Engine rm -f $Container *> $null }
    Say 'Stopped. Your data is kept. Start again with:  naukri-agent'
}
function Cmd-Update {
    Ensure-Engine
    Say 'Getting the newest version...'
    Native $script:Engine pull $Image | Out-Null; if ($LASTEXITCODE -ne 0) { Fail "could not download $Image" }
    $text = (Native $script:Engine run --rm $Image host-launcher-ps1 2>$null) -join "`n"
    if ($text) { [IO.File]::WriteAllText((Join-Path $HomeDir 'naukri-agent.ps1'), $text, (New-Object Text.UTF8Encoding $true)) }
    if (Container-Exists) { Cmd-Stop }
    Cmd-Start
}
function Cmd-Status {
    Ensure-Engine
    $d = State-Get 'dash_port'; $c = State-Get 'cdp_port'
    if ((Container-Running) -and $d -and (Dash-Up $d)) { Say "Agent:     running   http://localhost:$d/" }
    elseif (Container-Running) { Say "Agent:     starting or unhealthy -> $($script:Engine) logs $Container" }
    else { Say 'Agent:     not running -> naukri-agent' }
    if ($c -and (Cdp-Up $c) -and (Chromium-Procs)) { Say "Chromium:  running   (port $c)" } else { Say 'Chromium:  not running -> naukri-agent' }
    Say "Engine:    $($script:Engine)"
}
function Cmd-Uninstall {
    Ensure-Engine
    if (-not (Ask-Yes 'Stop the agent and remove it from this computer?')) { Fail 'nothing was removed' }
    Cmd-Stop
    if (Ask-Yes 'Also DELETE your data (users, CVs, logins, history)? This cannot be undone.') {
        Native $script:Engine volume rm -f $DataVolume $ConfigVolume *> $null; Say 'Your data was deleted.'
    } else { Say "Your data was kept (volumes $DataVolume and $ConfigVolume)." }
    Native $script:Engine rmi $Image *> $null
    $desktop = [Environment]::GetFolderPath('Desktop'); if ($desktop) { Remove-Item (Join-Path $desktop 'Naukri Agent.cmd') -Force -ErrorAction SilentlyContinue }
    foreach ($n in 'chromium', 'chromium-profile', 'tmp', 'state.json', 'naukri-agent.ps1', 'naukri-agent.cmd') { Remove-Item (Join-Path $HomeDir $n) -Recurse -Force -ErrorAction SilentlyContinue }
    Say 'Removed.'
}

New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
try {
    switch ($Command) {
        'start' { Cmd-Start }
        'stop' { Cmd-Stop }
        'update' { Cmd-Update }
        'status' { Cmd-Status }
        'uninstall' { Cmd-Uninstall }
    }
} catch {
    Write-Host ''
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    if ($PSCommandPath) { exit 1 }
}
