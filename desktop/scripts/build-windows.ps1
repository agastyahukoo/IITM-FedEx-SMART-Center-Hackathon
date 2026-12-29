param([switch]$InstallBrowser)
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Join-Path $PSScriptRoot "../..")

function Invoke-Step([string]$Name, [scriptblock]$Action) {
    Write-Output "== $Name"
    $global:LASTEXITCODE = 0
    & $Action
    if ($LASTEXITCODE -ne 0) { throw "$Name failed with exit code $LASTEXITCODE" }
}

Invoke-Step "Install the review page" { npm ci --prefix ui }
Invoke-Step "Install the viewer" { npm ci --prefix desktop }
if ($InstallBrowser) {
    Invoke-Step "Install the test browser" { npm exec --prefix desktop -- playwright install chromium }
}
Invoke-Step "Verify the case library" { npm run verify:cases --prefix desktop }
Invoke-Step "Test the viewer" { npm run test --prefix desktop }
Push-Location desktop/src-tauri
try {
    Invoke-Step "Check Rust formatting" { cargo fmt --check }
    Invoke-Step "Lint the Rust code" { cargo clippy --locked --all-targets -- -D warnings }
    Invoke-Step "Test the Rust code" { cargo test --locked }
}
finally { Pop-Location }
Invoke-Step "Build the installer" { npm run build:windows --prefix desktop }
Invoke-Step "Collect the release files" { node desktop/scripts/collect-release.mjs }
