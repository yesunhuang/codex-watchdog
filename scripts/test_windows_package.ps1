[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$PackageDirectory,

    [Parameter(Mandatory = $true)]
    [string]$ExpectedVersion,

    [Parameter(Mandatory = $true)]
    [string]$PreviousPackageDirectory,

    [Parameter(Mandatory = $true)]
    [string]$PreviousVersion
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$package = [IO.Path]::GetFullPath($PackageDirectory)
$executable = Join-Path $package "codex-watchdog.exe"
$previousExecutable = Join-Path ([IO.Path]::GetFullPath($PreviousPackageDirectory)) "codex-watchdog.exe"
if (-not (Test-Path -LiteralPath $previousExecutable -PathType Leaf)) {
    throw "The immediately previous public executable is required for upgrade acceptance."
}
$launcher = Join-Path $package "watchdog.ps1"
$icon = Join-Path $package "images\codex-watchdog.ico"
$platformGuide = Join-Path $package "docs\PLATFORM_SUPPORT.md"
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Packaged executable is missing: $executable"
}
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "Packaged launcher is missing: $launcher"
}
if (-not (Test-Path -LiteralPath $icon -PathType Leaf)) {
    throw "Packaged approved icon is missing: $icon"
}
if (-not (Test-Path -LiteralPath $platformGuide -PathType Leaf)) {
    throw "Packaged platform support guide is missing: $platformGuide"
}
$receiptGuide = Join-Path $package "docs\NOTIFICATION_RECEIPTS.md"
if (-not (Test-Path -LiteralPath $receiptGuide -PathType Leaf)) {
    throw "Packaged notification receipt rollback guide is missing."
}
$receiptGuideText = Get-Content -LiteralPath $receiptGuide -Raw -Encoding UTF8
foreach ($receiptGuidePhrase in @("notification-receipts-export", "--runtime", "sent", "uncertain")) {
    if (-not $receiptGuideText.Contains($receiptGuidePhrase)) {
        throw "Packaged notification receipt rollback guide is incomplete."
    }
}

foreach ($guideCheck in @(
    @{ Name = "antigravity-headless.md"; Phrases = @("agy-headless-init", "native tools and permissions", "separate official Antigravity CLI") },
    @{ Name = "antigravity-parity.md"; Phrases = @("agy-headless-enroll", "native permissions", "same original UUID") },
    @{ Name = "antigravity-canonical.md"; Phrases = @("agy-workspace-enable-text", "agy-workspace-launch", "agy-workspace-qualify-existing") },
    @{ Name = "antigravity-existing-native-schema.md"; Phrases = @("native_settings_owned", "--activate-control", "native permission ownership") },
    @{ Name = "antigravity-existing-first-binding.md"; Phrases = @("agy-workspace-bind-existing", "native settings", "no WatchDog binding") },
    @{ Name = "antigravity-join-turn-budget.md"; Phrases = @("turn_budget", "timeout_seconds", "stdout_bytes") },
    @{ Name = "NOTIFICATION_RETENTION.md"; Phrases = @("notification-retention-prepare", "--runtime", "--projection", "--quiescence", "caller_native_receipt_not_independent_census") },
    @{ Name = "SESSION_ACTIVITY.md"; Phrases = @("72 hours", "last four", "exact Codex session", "one Hello") }
)) {
    $guidePath = Join-Path $package ("docs\" + $guideCheck.Name)
    if (-not (Test-Path -LiteralPath $guidePath -PathType Leaf)) { throw "Packaged guide is missing: $($guideCheck.Name)" }
    $guideText = Get-Content -LiteralPath $guidePath -Raw -Encoding UTF8
    foreach ($phrase in $guideCheck.Phrases) {
        if (-not $guideText.Contains($phrase)) { throw "Packaged guide is incomplete: $($guideCheck.Name)" }
    }
}

$testRoot = Join-Path ([IO.Path]::GetTempPath()) ("codex-watchdog-package-test-" + [guid]::NewGuid().ToString("N"))
$savedEnvironment = @{}
$environmentNames = @(
    "PATH",
    "PYTHONHOME",
    "PYTHONPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "CODEX_HOME",
    "CODEX_WATCHDOG_SLACK_WEBHOOK_URL",
    "CODEX_WATCHDOG_SLACK_BOT_TOKEN",
    "CODEX_WATCHDOG_SLACK_APP_TOKEN",
    "CODEX_WATCHDOG_SLACK_CHANNEL_ID",
    "CODEX_WATCHDOG_SLACK_ALLOWED_USER_IDS",
    "CODEX_WATCHDOG_SMTP_AUTH",
    "CODEX_WATCHDOG_OUTLOOK_CLIENT_ID",
    "CODEX_WATCHDOG_SMTP_HOST",
    "CODEX_WATCHDOG_SMTP_PORT",
    "CODEX_WATCHDOG_SMTP_SECURITY",
    "CODEX_WATCHDOG_SMTP_USERNAME",
    "CODEX_WATCHDOG_SMTP_FROM",
    "CODEX_WATCHDOG_SMTP_TO",
    "CODEX_WATCHDOG_NOTIFICATION_TIMEOUT_SECONDS",
    "CODEX_WATCHDOG_SMTP_PASSWORD",
    "CODEX_WATCHDOG_PACKAGE_TEST_ONCE"
)
foreach ($name in $environmentNames) {
    $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
New-Item -ItemType Directory -Path $testRoot -Force | Out-Null
try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:LOCALAPPDATA = Join-Path $testRoot "LocalAppData"
    $env:APPDATA = Join-Path $testRoot "AppData"
    $env:CODEX_HOME = Join-Path $testRoot "codex-home"
    foreach ($name in $environmentNames | Where-Object { $_ -notin @("PATH", "LOCALAPPDATA", "APPDATA", "CODEX_HOME") }) {
        [Environment]::SetEnvironmentVariable($name, $null, "Process")
    }
    if ($null -ne (Get-Command python -ErrorAction SilentlyContinue)) {
        throw "The no-Python smoke environment still resolves python."
    }

    $versionOutput = (& $executable --version | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $versionOutput -ne "codex-watchdog $ExpectedVersion") {
        throw "Packaged --version failed: $versionOutput"
    }
    & $executable --help | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged --help failed."
    }
    $observerStatus = & $executable antigravity-observer-status | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $observerStatus.status -ne 'capabilities' -or
        $observerStatus.capabilities.executable_reply_ticket -ne $false -or
        $observerStatus.capabilities.parked_wake -ne $false) {
        throw 'Frozen observer status did not report its bounded capability.'
    }
    if (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'CodexWatchdog/launcher-profile.json')) {
        throw 'Read-only observer status created a first-run launcher profile.'
    }
    $runtime = Join-Path $testRoot "runtime"
    $discoveryOutput = & $executable --runtime $runtime --codex-home $env:CODEX_HOME workspace-discover
    if ($LASTEXITCODE -notin @(0, 1)) {
        throw "Packaged workspace discovery failed to produce a supported result."
    }
    $discovery = $discoveryOutput | ConvertFrom-Json
    if ($discovery.status -notin @("ok", "partial", "blocked", "error")) {
        throw "Unexpected packaged discovery status: $($discovery.status)"
    }
    if ($null -eq $discovery.windows -or $null -eq $discovery.issues) {
        throw "Packaged discovery did not return the expected structured result."
    }
    $doctorOutput = & $executable `
        --runtime $runtime `
        --codex-home $env:CODEX_HOME `
        doctor `
        --vscode-user-data (Join-Path $testRoot "missing-vscode-user") `
        --export
    if ($LASTEXITCODE -notin @(0, 1)) {
        throw "Packaged doctor failed to produce a supported diagnostic result."
    }
    $doctor = $doctorOutput | ConvertFrom-Json
    if (
        $doctor.schema_version -ne 1 -or
        $doctor.status -notin @("PASS", "PARTIAL", "FAIL") -or
        $null -eq $doctor.platform.name -or
        @($doctor.checks).Count -lt 10
    ) {
        throw "Packaged doctor did not return the expected bounded schema."
    }
    $doctorText = $doctorOutput | Out-String
    if (
        $doctorText.IndexOf($testRoot, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
        $doctorText -match 'thread_id|session_id|workspace_id|username|webhook|token'
    ) {
        throw "Packaged doctor exposed a private path, identifier, or secret field."
    }
    $onceOutput = & $executable --runtime $runtime --codex-home $env:CODEX_HOME run --once --manual-only
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged one-cycle startup failed."
    }
    $once = $onceOutput | ConvertFrom-Json
    if ($once.status -ne "completed" -or $once.workspace_count -ne 0) {
        throw "Unexpected packaged one-cycle result."
    }
    $hooksOutput = & $executable --runtime $runtime --codex-home $env:CODEX_HOME install-user-hooks
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged hook rendering failed."
    }
    $hooks = $hooksOutput | ConvertFrom-Json
    $hookCommand = [string]$hooks.hooks.Stop[0].hooks[0].commandWindows
    $hookTimeout = [int]$hooks.hooks.Stop[0].hooks[0].timeout
    if (
        -not $hookCommand.StartsWith($executable, [StringComparison]::OrdinalIgnoreCase) -or
        $hookCommand -match 'python|codex_watchdog_hook\.py|--test-mode' -or
        $hookCommand -notmatch '--grace-seconds 30 --poll-seconds 0\.1' -or
        $hookTimeout -ne 60
    ) {
        throw "Packaged hook does not use the production 30-second executable contract."
    }
    $hookInstallOutput = & $executable --runtime $runtime --codex-home $env:CODEX_HOME install-user-hooks --install
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged hook installation failed."
    }
    $hookInstall = $hookInstallOutput | ConvertFrom-Json
    if ($hookInstall.status -ne "installed") {
        throw "Unexpected packaged hook installation status: $($hookInstall.status)"
    }
    $powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $dryRunOutput = & $powershell -NoProfile -File $launcher -DryRun -NoDuo -Runtime $runtime
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged PowerShell dry run failed."
    }
    $dryRun = $dryRunOutput | ConvertFrom-Json
    if ($dryRun.runner -ne "packaged_executable") {
        throw "Packaged launcher did not select codex-watchdog.exe."
    }
    $previousRuntime = Join-Path $testRoot "previous-v$PreviousVersion-runtime"
    New-Item -ItemType Directory -Path $previousRuntime -Force | Out-Null
    $env:CODEX_HOME = Join-Path $testRoot "previous-codex-home"
    New-Item -ItemType Directory -Path $env:CODEX_HOME -Force | Out-Null
    $savedConfigRoot = Join-Path $env:LOCALAPPDATA "CodexWatchdog"
    New-Item -ItemType Directory -Path $savedConfigRoot -Force | Out-Null
    $profilePath = Join-Path $savedConfigRoot "launcher-profile.json"
    if (Test-Path -LiteralPath $profilePath) { throw "Upgrade fixture must begin without a launcher profile." }
    $oldVersionOutput = (& $previousExecutable --version | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $oldVersionOutput -ne "codex-watchdog $PreviousVersion") {
        throw "Previous release executable version mismatch."
    }
    $oldHooks = & $previousExecutable --runtime $previousRuntime --codex-home $env:CODEX_HOME install-user-hooks --install
    if ($LASTEXITCODE -ne 0 -or ($oldHooks | ConvertFrom-Json).status -ne "installed") {
        throw "Previous release could not create its own production hook configuration."
    }
    Set-Content -LiteralPath (Join-Path $env:CODEX_HOME "config.toml") -Value "# Retain unrelated user settings" -Encoding UTF8
    Set-Content -LiteralPath (Join-Path $previousRuntime "retained-journal.json") -Value '{"schema_version":1,"retained":"previous user state"}' -Encoding UTF8
    $testWebhook = "https://hooks.slack.com/services/T00000000/B00000000/package-test-secret"
    $testBotToken = "xoxb-package-test-secret"
    $testAppToken = "xapp-package-test-secret"
    [pscredential]::new(
        "slack-webhook",
        (ConvertTo-SecureString $testWebhook -AsPlainText -Force)
    ) | Export-Clixml -LiteralPath (Join-Path $savedConfigRoot "slack-webhook.clixml")
    [pscredential]::new(
        "slack-bot-token",
        (ConvertTo-SecureString $testBotToken -AsPlainText -Force)
    ) | Export-Clixml -LiteralPath (Join-Path $savedConfigRoot "slack-bot-token.clixml")
    [pscredential]::new(
        "slack-app-token",
        (ConvertTo-SecureString $testAppToken -AsPlainText -Force)
    ) | Export-Clixml -LiteralPath (Join-Path $savedConfigRoot "slack-app-token.clixml")
    [pscustomobject][ordered]@{
        schema_version = 1
        channel_id = "C12345678"
        allowed_user_ids = @("U12345678")
    } | ConvertTo-Json | Set-Content `
        -LiteralPath (Join-Path $savedConfigRoot "slack-relay.json") -Encoding UTF8
    $testPlink = Join-Path $testRoot "plink.exe"
    Set-Content -LiteralPath $testPlink -Value "placeholder" -Encoding ASCII
    [pscustomobject][ordered]@{
        schema_version = 1
        target = "package-test@example.invalid"
        plink_path = $testPlink
    } | ConvertTo-Json | Set-Content `
        -LiteralPath (Join-Path $savedConfigRoot "duo-fallback.json") -Encoding UTF8
    $env:CODEX_WATCHDOG_SMTP_AUTH = "outlook_oauth2"
    $env:CODEX_WATCHDOG_OUTLOOK_CLIENT_ID = "00000000-0000-4000-8000-000000000000"
    $env:CODEX_WATCHDOG_SMTP_HOST = "smtp-mail.outlook.com"
    $env:CODEX_WATCHDOG_SMTP_PORT = "587"
    $env:CODEX_WATCHDOG_SMTP_SECURITY = "starttls"
    $env:CODEX_WATCHDOG_SMTP_USERNAME = "package-test@example.invalid"
    $env:CODEX_WATCHDOG_SMTP_FROM = "package-test@example.invalid"
    $env:CODEX_WATCHDOG_SMTP_TO = "package-test@example.invalid"
    $env:CODEX_WATCHDOG_NOTIFICATION_TIMEOUT_SECONDS = "15"
    $env:CODEX_WATCHDOG_PACKAGE_TEST_ONCE = "1"
    $oldStartupOutput = & $previousExecutable
    if ($LASTEXITCODE -ne 0) { throw "Previous release one-click startup failed." }
    $oldProfile = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
    if ($oldProfile.created_by_version -ne $PreviousVersion) {
        throw "The upgrade profile was not created by the actual previous release."
    }
    $oldProfile | Add-Member -NotePropertyName future_nonconflicting_key -NotePropertyValue ([pscustomobject]@{ preserve = $true })
    $oldProfile | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $profilePath -Encoding UTF8
    $profileBefore = Get-Content -LiteralPath $profilePath -Raw
    $protectedPaths = @(
        $profilePath,
        (Join-Path $env:CODEX_HOME "hooks.json"),
        (Join-Path $env:CODEX_HOME "config.toml"),
        (Join-Path $previousRuntime "retained-journal.json")
    ) + @(Get-ChildItem -LiteralPath $savedConfigRoot -File | Select-Object -ExpandProperty FullName)
    $protectedHashes = @{}
    foreach ($protectedPath in $protectedPaths) {
        $protectedHashes[$protectedPath] = (Get-FileHash -LiteralPath $protectedPath -Algorithm SHA256).Hash
    }
    $oneClickOutput = & $executable
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged no-argument one-click startup failed."
    }
    $messagingCheck = (& $executable setup-messaging --check | Out-String) | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $messagingCheck.state -ne "CONFIGURED") {
        throw "Previous public profile was not recognized as configured by onboarding detection."
    }
    $autoSetupText = (& $executable setup-messaging --auto | Out-String)
    if ($LASTEXITCODE -ne 0 -or $autoSetupText -notmatch "Messaging is configured" -or
        (Test-Path -LiteralPath (Join-Path $savedConfigRoot "messaging-setup.json"))) {
        throw "Upgrade must reuse existing messaging without onboarding or a new marker."
    }
    if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf)) {
        throw "One-click startup removed the previous release launcher profile."
    }
    $profile = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
    if (
        $profile.schema_version -ne 1 -or
        [IO.Path]::GetFullPath([string]$profile.runtime_path) -ne [IO.Path]::GetFullPath($previousRuntime)
    ) {
        throw "One-click upgrade did not preserve the previous release runtime."
    }
    if ((Get-Content -LiteralPath $profilePath -Raw) -cne $profileBefore) {
        throw "One-click upgrade rewrote the compatible previous release profile."
    }
    foreach ($protectedPath in $protectedHashes.Keys) {
        if ((Get-FileHash -LiteralPath $protectedPath -Algorithm SHA256).Hash -ne $protectedHashes[$protectedPath]) {
            throw "Upgrade changed protected profile, provider, hook, settings, or journal bytes."
        }
    }
    $oneClickText = $oneClickOutput | Out-String
    if ($oneClickText -notmatch "runner\s*:\s*packaged_executable") {
        throw "One-click startup did not use the packaged executable bootstrap."
    }
    foreach ($expected in @(
        "slack\s*:\s*encrypted_store",
        "slack_reply\s*:\s*encrypted_store",
        "smtp_configured\s*:\s*True",
        "duo_fallback\s*:\s*saved_config"
    )) {
        if ($oneClickText -notmatch $expected) {
            throw "One-click upgrade did not reuse expected saved configuration: $expected"
        }
    }
    foreach ($secret in @($testWebhook, $testBotToken, $testAppToken)) {
        if (($oneClickText + ($oldStartupOutput | Out-String)).IndexOf($secret, [StringComparison]::Ordinal) -ge 0) {
            throw "One-click upgrade exposed a saved Slack secret."
        }
    }
    # Fresh polling setup has only a bot credential. The packaged desktop
    # launcher must reuse it without demanding an obsolete Socket Mode token.
    $pollLocal = Join-Path $testRoot "poll-profile"
    $pollConfig = Join-Path $pollLocal "CodexWatchdog"
    New-Item -ItemType Directory -Path $pollConfig -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $savedConfigRoot "slack-bot-token.clixml") -Destination $pollConfig
    @{ schema_version = 1; channel_id = "C12345678"; allowed_user_ids = @("U12345678"); reply_mode = "poll" } |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $pollConfig "slack-relay.json") -Encoding UTF8
    $env:LOCALAPPDATA = $pollLocal
    $pollOutput = & $powershell -NoProfile -File $launcher -DryRun -NoDuo -Runtime $runtime
    if ($LASTEXITCODE -ne 0) {
        throw "Fresh polling profile failed in the packaged desktop launcher."
    }
    $pollSummary = $pollOutput | ConvertFrom-Json
    if ($pollSummary.status -ne "ready" -or $pollSummary.slack_reply -ne "encrypted_store") {
        throw "Fresh polling profile failed in the packaged desktop launcher."
    }
    $env:LOCALAPPDATA = Split-Path -Parent $savedConfigRoot
    [pscustomobject][ordered]@{
        status = "passed"
        version = $ExpectedVersion
        previous_version = $PreviousVersion
        python_resolvable = $false
        help = "passed"
        antigravity_status_read_only = "passed"
        discovery_status = $discovery.status
        doctor_status = $doctor.status
        one_cycle_workspace_count = $once.workspace_count
        packaged_hook_install = $hookInstall.status
        launcher_runner = $dryRun.runner
        one_click_upgrade_runtime_reused = $true
        upgrade_profile_source = "previous_public_executable"
        protected_files_unchanged = $true
        one_click_saved_configuration = "reused_without_secret_output"
        messaging_onboarding = "suppressed_for_actual_previous_public_profile"
        fresh_polling_launcher = "ready_without_app_token"
    } | ConvertTo-Json -Compress
} finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], "Process")
    }
    $testFull = [IO.Path]::GetFullPath($testRoot)
    $tempFull = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    if (
        $testFull.StartsWith($tempFull, [StringComparison]::OrdinalIgnoreCase) -and
        (Split-Path -Leaf $testFull).StartsWith("codex-watchdog-package-test-", [StringComparison]::Ordinal)
    ) {
        Remove-Item -LiteralPath $testFull -Recurse -Force -ErrorAction SilentlyContinue
    }
}
