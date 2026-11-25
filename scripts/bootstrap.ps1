# Verify the local toolchain and install the three Python tools in editable mode.
# It does not install system tools: it reports what is missing and where to get it (see ADR-0003).
# Usage: powershell -File scripts/bootstrap.ps1 [-NoInstall]
param([switch]$NoInstall)

Set-Location (Join-Path $PSScriptRoot "..")
$script:missing = 0

function Check($name, $exe, $arguments, $purpose) {
    $cmd = Get-Command $exe -ErrorAction SilentlyContinue
    if ($null -eq $cmd) {
        "  MISSING  {0,-10} needed for: {1}" -f $name, $purpose
        $script:missing++
        return
    }
    $out = (& $exe $arguments.Split(" ") 2>&1 | Select-Object -First 1)
    "  ok       {0,-10} {1}" -f $name, $out
}

"Required to reproduce the published numbers (README, steps 1-3 and 5):"
Check "git" "git" "--version" "cloning and replay"
Check "python" "python" "--version" "cipro, shardkit, tia (3.12 or newer)"

"Required to collect new data or run the local studies:"
Check "gh" "gh" "--version" "cipro fetch, scripts/replay.py (run 'gh auth login' yourself)"
Check "java" "java" "-version" "orders-api, fault study (Temurin 21)"
Check "node" "node" "--version" "web app, fault study (Node 20 or newer)"
Check "docker" "docker" "--version" "Testcontainers, image builds"

"Required only for Phase 5 (ephemeral runners):"
Check "k3d" "k3d" "version" "local Kubernetes cluster"
Check "kubectl" "kubectl" "version --client" "cluster access"
Check "helm" "helm" "version --short" "Actions Runner Controller install"

if (-not $NoInstall) {
    "Installing cipro, shardkit and tia (editable):"
    python -m pip install -q -e tools/cipro -e tools/shardkit -e tools/tia
    if ($LASTEXITCODE -eq 0) { "  ok" }
}

"$($script:missing) tool(s) missing."
