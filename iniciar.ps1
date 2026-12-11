# iniciar.ps1 - sobe o redator (API + interface) num processo so.
#
# Uso (PowerShell 5.1, na pasta do projeto):
#   powershell -ExecutionPolicy Bypass -File .\iniciar.ps1
#
# A senha NAO fica neste arquivo. Se o endereco nao for 127.0.0.1, ela e
# lida de $env:REDATOR_SENHA ou pedida aqui, sem eco na tela, e vale so para
# este processo.

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

# Um venv de outro projeto ativo no terminal nao deve interferir.
$env:VIRTUAL_ENV = $null

# --- Endereco -------------------------------------------------------------
# 127.0.0.1 = so esta maquina (sem login). Para a rede interna, use o IP
# desta maquina (ex.: 10.0.0.15) ou 0.0.0.0; ai o login passa a ser exigido.
if (-not $env:REDATOR_API_HOST) { $env:REDATOR_API_HOST = "127.0.0.1" }
if (-not $env:REDATOR_API_PORT) { $env:REDATOR_API_PORT = "8731" }
if (-not $env:REDATOR_USUARIO)  { $env:REDATOR_USUARIO  = "redator" }

# --- Opcionais (padroes entre parenteses) ---------------------------------
# $env:REDATOR_API_DIR        = "D:\redator\jobs"   # (%LOCALAPPDATA%\redator\jobs)
# $env:REDATOR_LOG_DIR        = "D:\redator\logs"   # (%LOCALAPPDATA%\redator\logs)
# $env:REDATOR_MAX_JOBS       = "2"                 # jobs ao mesmo tempo
# $env:REDATOR_OCR_PARALELO   = "2"                 # paginas no OCR ao mesmo tempo, por job (nucleos / MAX_JOBS)
# $env:REDATOR_OCR_TIMEOUT    = "120"               # segundos do Tesseract por pagina
# $env:REDATOR_TIMEOUT_JOB    = "600"               # fixo por job (60 s + 20 s/pagina, teto 3600 s)
# $env:REDATOR_API_TTL        = "1800"              # vida de um job, segundos
# $env:REDATOR_API_MAX_BYTES  = "52428800"          # 50 MB por upload
# $env:REDATOR_PURGA_SEGUNDOS = "300"               # varredura de vencidos

$loopback = @("127.0.0.1", "localhost", "::1") -contains $env:REDATOR_API_HOST
if (-not $loopback -and -not $env:REDATOR_SENHA) {
    $segura = Read-Host -AsSecureString ("Senha de acesso (usuario " + $env:REDATOR_USUARIO + ")")
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($segura)
    try {
        $env:REDATOR_SENHA = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    if (-not $env:REDATOR_SENHA) {
        Write-Host "Senha vazia: fora de 127.0.0.1 a senha e obrigatoria." -ForegroundColor Red
        exit 2
    }
}

if (-not (Test-Path -LiteralPath ".\frontend\dist\index.html")) {
    Write-Warning "frontend\dist nao encontrado: so a API vai subir. Gere com 'npm ci' e 'npm run build' em frontend\."
}

Write-Host ("Subindo o redator em http://" + $env:REDATOR_API_HOST + ":" + $env:REDATOR_API_PORT + "/  (Ctrl+C para parar)")
uv run redator-serve
# Alternativa, se o redator-serve.exe nao funcionar nesta maquina:
#   uv run python -m redator.api
exit $LASTEXITCODE
