[CmdletBinding()]
param(
    [string]$Proxy = $env:HTTPS_PROXY
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$envPath = Join-Path $repo ".conda"
$python = Join-Path $envPath "python.exe"

# Keep conda's package cache and notices inside the project; the default
# user-level cache is outside the writable workspace on this machine.
$env:CONDA_PKGS_DIRS = Join-Path $repo ".conda-pkgs"
$env:CONDA_NUMBER_CHANNEL_NOTICES = "0"
$env:TEMP = Join-Path $repo ".tmp"
$env:TMP = $env:TEMP
$env:PIP_NO_CACHE_DIR = "1"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null

if ($Proxy) {
    $env:HTTP_PROXY = $Proxy
    $env:HTTPS_PROXY = $Proxy
}

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    Write-Host "Creating project-local conda environment at $envPath"
    conda create -p $envPath python=3.12 numpy=1.26 pandas=2.2 pyarrow=14.0.2 pytest --yes
}
else {
    Write-Host "Reusing existing environment at $envPath"
}

Write-Host "Installing dq-agent in editable mode without resolving dependencies"
& $python -m pip install -e $repo --no-deps --no-build-isolation

Write-Host "Verifying imports"
& $python -c "import numpy, pandas, pyarrow; print('numpy', numpy.__version__); print('pandas', pandas.__version__); print('pyarrow', pyarrow.__version__)"

Write-Host ""
Write-Host "Development shell:"
Write-Host "  & `"$python`" -m pytest -q"
Write-Host "  & `"$python`" -m dq_core.cli --help"
Write-Host ""
Write-Host "This environment is for development only; it is not relocatable."
Write-Host "Use the PyInstaller onedir build for distribution."
