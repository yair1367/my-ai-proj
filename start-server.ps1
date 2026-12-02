<#
.SYNOPSIS
    Starts the document-chat server (API + web app) on this computer.

.EXAMPLE
    .\start-server.ps1                 # http://localhost:8000
    .\start-server.ps1 -Port 9000
    .\start-server.ps1 -Rebuild        # rebuild the web front end first (after changing frontend\src)
    .\start-server.ps1 -Reload         # development: restart automatically when Python files change

.NOTES
    Settings are read from the environment of this window, then from your Windows user environment, then from
    a .env file in this folder (the app reads .env itself):
      GEMINI_API_KEY   the server's Gemini key (required for chat)
      MONGODB_URI      Atlas connection string (required for document search and uploads)
      SECRET_KEY       encrypts saved database passwords (recommended; a local key file is used if absent)
    Accounts are created with:  uv run python -m server.admin create-user person@example.com
#>
param(
    [int]$Port = 8000,
    [string]$BindHost = "127.0.0.1",   # use 0.0.0.0 to reach the app from other computers (put HTTPS in front of it)
    [switch]$Rebuild,
    [switch]$Reload
)

Set-Location $PSScriptRoot             # always run from the project folder, wherever this script is started from

function Fail([string]$message) {
    Write-Host ""
    Write-Host "ERROR: $message" -ForegroundColor Red
    exit 1
}

# ---- tools ----
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Fail "uv is not installed or not on PATH. Install it from https://docs.astral.sh/uv/ and try again."
}

# ---- port ----
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    Fail "Port $Port is already in use (is the server already running?). Close it, or use -Port <another number>."
}

# ---- settings ----
# Copy values from the Windows user environment into this window if they are not set here already.
foreach ($name in "GEMINI_API_KEY", "MONGODB_URI", "SECRET_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD") {
    if (-not [Environment]::GetEnvironmentVariable($name, "Process")) {
        $value = [Environment]::GetEnvironmentVariable($name, "User")
        if ($value) { Set-Item -Path "Env:$name" -Value $value }
    }
}
function Has-Setting([string]$name) {
    if ([Environment]::GetEnvironmentVariable($name, "Process")) { return $true }
    if (Test-Path ".env") { return [bool](Select-String -Path ".env" -Pattern "^\s*$name\s*=\s*\S" -Quiet) }
    return $false
}
if (-not (Test-Path ".env") -and -not (Has-Setting "GEMINI_API_KEY")) {
    Write-Host "Tip: copy .env.example to .env and fill in your keys (.env is git-ignored). On a new machine, copy your real .env here." -ForegroundColor Cyan
}
if (-not (Has-Setting "GEMINI_API_KEY")) {
    Write-Host "WARNING: GEMINI_API_KEY is not set - chat will answer with an error until you set it." -ForegroundColor Yellow
}
if (-not (Has-Setting "MONGODB_URI")) {
    Write-Host "WARNING: MONGODB_URI is not set - document search and file uploads will not work." -ForegroundColor Yellow
}
if (-not (Has-Setting "SECRET_KEY")) {
    Write-Host "Note: SECRET_KEY is not set - a local key file (data\secret.key) is used for saved database passwords." -ForegroundColor DarkGray
}

# ---- Python dependencies (quick when nothing changed) ----
Write-Host "Checking Python dependencies..."
uv sync --quiet
if ($LASTEXITCODE -ne 0) { Fail "uv sync failed. See the message above." }

# ---- web front end ----
if ($Rebuild -or -not (Test-Path "frontend\dist\index.html")) {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        Fail "The web front end needs to be built, but Node.js (npm) is not installed. Install Node.js and try again."
    }
    Write-Host "Building the web front end (this takes a moment)..."
    Push-Location frontend
    if (-not (Test-Path "node_modules")) {
        npm ci
        if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "npm ci failed." }
    }
    npm run build
    $buildExit = $LASTEXITCODE
    Pop-Location
    if ($buildExit -ne 0) { Fail "The front end build failed. See the message above." }
}

# ---- reminder if nobody can sign in yet ----
$firstLine = uv run python -W ignore -m server.admin list-users 2>$null | Select-Object -First 1
if ("$firstLine" -match "^0 user") {
    Write-Host ""
    Write-Host "First start: there are no user accounts yet, so one is created automatically when the server starts." -ForegroundColor Yellow
    if (Has-Setting "ADMIN_EMAIL") {
        Write-Host "It will use ADMIN_EMAIL / ADMIN_PASSWORD from your settings." -ForegroundColor Yellow
    } else {
        Write-Host "It will be admin@localhost with a generated password, printed ONCE in the output below - note it down." -ForegroundColor Yellow
        Write-Host "(To choose your own, set ADMIN_EMAIL and ADMIN_PASSWORD in .env before starting.)" -ForegroundColor Yellow
    }
}

# ---- go ----
$uvicornArgs = @("run", "uvicorn", "server.asgi:app", "--host", $BindHost, "--port", $Port)
if ($Reload) { $uvicornArgs += "--reload" }

Write-Host ""
Write-Host "Starting the server. Open  http://localhost:$Port  in your browser.   Press Ctrl+C to stop." -ForegroundColor Green
Write-Host ""
uv @uvicornArgs
exit $LASTEXITCODE
