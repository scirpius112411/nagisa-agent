# Windows 本机测试用（只开网页，不连 Telegram）。在仓库目录的 PowerShell 里运行：
#
#   .\local.ps1 setup ao             新建本地实例 ao（会问模板、模型、API Key、密码）
#   .\local.ps1 start ao             启动（开一个窗口跑网页；实例里有 worker_config.json 就再开一个窗口跑语音）
#   .\local.ps1 stop ao              关掉这个实例占用的端口
#   .\local.ps1 list                 列出本地实例
#
# 实例放在 .\local\<名字>\（.env、prompts、assets、data），已在 .gitignore 里，不会被提交。
# 如果提示「禁止运行脚本」：先执行  Set-ExecutionPolicy -Scope Process Bypass
param([Parameter(Position = 0)][string]$Cmd = "help", [Parameter(Position = 1)][string]$Name = "")
$ErrorActionPreference = "Stop"
$Repo = $PSScriptRoot
$Root = Join-Path $Repo "local"
$Py = Join-Path $Repo ".venv\Scripts\python.exe"

function Say($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Need-Name { if (-not $Name) { throw "请给出实例名，例如：.\local.ps1 $Cmd ao" }; $d = Join-Path $Root $Name; if (-not (Test-Path "$d\.env") -and $Cmd -ne "setup") { throw "没有本地实例：$Name" }; $d }
function Env-Get($dir, $key) { (Select-String -Path "$dir\.env" -Pattern "^$key=(.*)$" -Encoding utf8 | Select-Object -First 1).Matches.Groups[1].Value }
function Plain($sec) { [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)) }

$Templates = @{
  nagisa = @("nagisa\prompts", "古河渚", "渚", "丁寧で少し控えめな")
  kyou   = @("characters\kyou", "藤林杏", "杏", "勝ち気で姉御肌な")
  ao     = @("characters\ao", "空門蒼", "蒼", "ツンとして早とちりな")
  kamome = @("characters\kamome", "久島鴎", "鴎", "お嬢様風でいたずらっぽい")
}

switch ($Cmd) {
  "setup" {
    if (-not $Name) { $Name = Read-Host "实例名（英文小写，比如 ao）" }
    if ($Name -notmatch '^[a-z0-9][a-z0-9_-]{0,30}$') { throw "实例名只能用小写字母、数字、- 和 _" }
    $d = Join-Path $Root $Name
    if (Test-Path "$d\.env") { throw "实例 $Name 已存在。改配置请编辑 $d\.env" }
    if (-not (Test-Path $Py)) {
      Say "创建 Python 环境 .venv"
      $sys = (Get-Command python -ErrorAction SilentlyContinue)
      if (-not $sys) { throw "找不到 python。先安装 Python 3.10+（python.org，勾选 Add to PATH）" }
      & python -m venv (Join-Path $Repo ".venv")
    }
    Say "安装依赖"
    & $Py -m pip install -q --upgrade pip | Out-Null
    & $Py -m pip install -q -r (Join-Path $Repo "requirements.txt")

    $tpl = Read-Host "角色模板（$($Templates.Keys -join ' / ')）[$(if ($Templates.ContainsKey($Name)) { $Name } else { 'nagisa' })]"
    if (-not $tpl) { $tpl = if ($Templates.ContainsKey($Name)) { $Name } else { "nagisa" } }
    if (-not $Templates.ContainsKey($tpl)) { throw "没有模板 $tpl" }
    $t = $Templates[$tpl]
    $prov = Read-Host "大模型：1) DeepSeek  2) 其他 OpenAI 兼容接口（Gemini 等） [1]"
    if ($prov -eq "2") {
      $provider = "openai"
      $baseUrl = Read-Host "接口地址 [https://generativelanguage.googleapis.com/v1beta/openai]"; if (-not $baseUrl) { $baseUrl = "https://generativelanguage.googleapis.com/v1beta/openai" }
      $model = Read-Host "模型名 [gemini-3.5-flash-lite]"; if (-not $model) { $model = "gemini-3.5-flash-lite" }
    } else { $provider = "deepseek"; $baseUrl = ""; $model = Read-Host "模型名 [deepseek-flash]"; if (-not $model) { $model = "deepseek-flash" } }
    $key = Plain (Read-Host "API Key（输入时不显示）" -AsSecureString)
    if (-not $key) { throw "API Key 不能为空" }
    do {
      $pw = Plain (Read-Host "网页登录密码（至少 12 位）" -AsSecureString)
      $ok = $pw.Length -ge 12 -and ((Plain (Read-Host "再输入一次" -AsSecureString)) -eq $pw)
      if (-not $ok) { Write-Host "太短或两次不一致，重来" -ForegroundColor Yellow }
    } until ($ok)
    $port = 8780; while (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) { $port++ }
    foreach ($o in Get-ChildItem $Root -Directory -ErrorAction SilentlyContinue) { if ((Env-Get $o.FullName "WEB_PORT") -eq "$port") { $port++ } }

    New-Item -ItemType Directory "$d\data", "$d\assets" -Force | Out-Null
    Copy-Item (Join-Path $Repo $t[0]) "$d\prompts" -Recurse
    $env:PYTHONPATH = $Repo; $env:PW = $pw
    $hash = & $Py -c "import os; from nagisa.webauth import hash_password; print(hash_password(os.environ['PW']))"
    Remove-Item Env:PW; $pw = $null
    $gen = { param($n) & $Py -c "import secrets; print(secrets.token_urlsafe($n).replace('-', 'x').replace('_', 'y'))" }
    $secret = & $gen 18
    $lines = @(
      "# $($t[1]) —— 本地测试实例，由 local.ps1 生成",
      "LLM_PROVIDER=$provider", "LLM_BASE_URL=$baseUrl", "LLM_MODEL=$model", "LLM_AUX_MODEL=", "LLM_API_KEY=$key",
      "TIMEZONE=$((Get-TimeZone).Id -replace '^Taipei Standard Time$','Asia/Taipei' -replace '^Tokyo Standard Time$','Asia/Tokyo' -replace '^China Standard Time$','Asia/Shanghai')",
      "DATA_DIR=$d\data", "PROMPTS_DIR=$d\prompts",
      "CHAR_ID=$Name", "CHAR_NAME=$($t[1])", "CHAR_SHORT=$($t[2])", "CHAR_TONE=$($t[3])",
      "WEB_ENABLED=on", "WEB_HOST=0.0.0.0", "WEB_PORT=$port", "WEB_CHAT_ID=1",
      "WEB_ASSETS_DIR=$d\assets", "WEB_COOKIE_SECURE=off",
      "WEB_SECRET_PATH=$secret", "WEB_PASSWORD_HASH=$hash", "WEB_SESSION_SECRET=$(& $gen 32)",
      "TTS_WORKER_TOKEN=$(& $gen 24)", "TTS_CHAR=$Name", "TTS_VERSION=$Name-v1"
    )
    [IO.File]::WriteAllLines("$d\.env", $lines, (New-Object Text.UTF8Encoding $false))
    $key = $null
    Say "已创建 $d"
    Write-Host "时区如果不对，改 $d\.env 里的 TIMEZONE（例如 Asia/Tokyo）。"
    Write-Host "启动：.\local.ps1 start $Name"
  }
  "start" {
    $d = Need-Name
    $env:PYTHONPATH = $Repo
    $port = Env-Get $d "WEB_PORT"; $secret = Env-Get $d "WEB_SECRET_PATH"
    Start-Process cmd.exe -ArgumentList "/k", "title $Name-web && set NAGISA_HOME=$d&& set PYTHONPATH=$Repo&& `"$Py`" -E -m nagisa.webonly" -WorkingDirectory $d
    $wc = Join-Path $d "worker_config.json"
    if (Test-Path $wc) {
      $sbv = (Get-Content $wc -Raw | ConvertFrom-Json).python
      if (-not $sbv) { Write-Host "worker_config.json 里加一项 `"python`": `"<SBV2 环境的 python.exe>`" 才能自动启动语音" -ForegroundColor Yellow }
      else { Start-Process cmd.exe -ArgumentList "/k", "title $Name-tts && set PYTHONPATH=&& `"$sbv`" -E `"$Repo\tts_worker.py`" `"$wc`"" -WorkingDirectory $d }
    }
    Say "打开：http://127.0.0.1:$port/$secret/"
    $ip = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.PrefixOrigin -in "Dhcp", "Manual" -and $_.IPAddress -notlike "169.*" } | Select-Object -First 1).IPAddress
    if ($ip) { Write-Host "同一 Wi-Fi 的手机 / 平板：http://${ip}:$port/$secret/" }
  }
  "stop" {
    $d = Need-Name
    $port = [int](Env-Get $d "WEB_PORT")
    $p = (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).OwningProcess
    if ($p) { Stop-Process -Id $p -Force; Say "已停止 $Name（端口 $port）" } else { Say "$Name 没在运行" }
  }
  "list" {
    foreach ($o in Get-ChildItem $Root -Directory -ErrorAction SilentlyContinue) {
      $port = Env-Get $o.FullName "WEB_PORT"
      $on = [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
      "{0,-12} {1,-6} {2,-8} {3}" -f $o.Name, $port, $(if ($on) { "运行中" } else { "未运行" }), (Env-Get $o.FullName "CHAR_NAME")
    }
  }
  default { Get-Content $PSCommandPath -Encoding utf8 | Select-Object -Skip 1 -First 9 | ForEach-Object { $_ -replace '^# ?', '' } }
}
