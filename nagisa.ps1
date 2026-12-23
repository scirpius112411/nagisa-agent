# nagisa-agent Windows 安装 / 管理脚本。双击 nagisa.bat 打开菜单，每一步自己选、自己填。
#
#   nagisa.bat                       菜单
#   nagisa.bat <命令> [角色|all]      直接执行：start stop restart status list logs url backup update install new
#
# 不需要管理员权限，所有东西都在仓库目录里：.venv（程序环境）、local\<角色>\（配置、人设、素材、聊天记录、日志）、
# local\_tts\（语音）、local\_backups\（备份）。local\ 已在 .gitignore 里，不会被提交。
param([Parameter(Position = 0)][string]$Cmd = "menu", [Parameter(Position = 1)][string]$Name = "")
$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch {}
# 别的 Python 软件设的变量会让 pip 误以为依赖已经装过；只在本脚本里清掉，不影响系统
foreach ($v in "PYTHONPATH", "PYTHONHOME", "PIP_TARGET", "PIP_USER") { [Environment]::SetEnvironmentVariable($v, $null) }
$Repo = $PSScriptRoot
$Root = Join-Path $Repo "local"
$Venv = Join-Path $Repo ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$Tts = Join-Path $Root "_tts"
$Bk = Join-Path $Root "_backups"
$Lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "nagisa-agent.lnk"
$Utf8 = New-Object Text.UTF8Encoding $false
$Piped = [Console]::IsInputRedirected

# ---------------------------------------------------------------- 小工具
function Say($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m) { Write-Host " √  $m" -ForegroundColor Green }
function Warn($m) { Write-Host " !  $m" -ForegroundColor Yellow }
function Bad($m) { Write-Host " ×  $m" -ForegroundColor Red }
function Fail($m) { throw "NG:$m" }
function ReadIn {  # 输入被重定向时（自动化）逐行读；读完了就退出，不会死循环
  $v = [Console]::In.ReadLine()
  if ($null -eq $v) { Write-Host ""; exit 0 }
  $v
}
function Ask($p, $d = "") {
  $t = if ("$d" -ne "") { "$p [$d]" } else { $p }
  if ($Piped) { Write-Host "${t}: " -NoNewline; $v = ReadIn; Write-Host $v } else { $v = Read-Host $t }
  if ("$v".Trim() -eq "") { "$d" } else { "$v".Trim() }
}
function AskSecret($p) {
  if ($Piped) { Write-Host "${p}: ******"; return (ReadIn) }
  $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR((Read-Host $p -AsSecureString))
  try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}
function YesNo($p, $d = "y") { (Ask "$p (y/n)" $d) -match '^[Yy]' }
function AskFile($p, $d = "") {
  $f = (Ask $p $d).Trim('"')
  if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Fail "找不到文件：$f" }
  (Resolve-Path -LiteralPath $f).ProviderPath
}
function Native([scriptblock]$_nb, $_nw) {  # 参数名特意起得不常见：代码块里的变量会先在这里找，重名就会调用到自己。外部程序往 stderr 写东西不算错，只看退出码
  $_no = $ErrorActionPreference; $ErrorActionPreference = "Continue"
  try { & $_nb | Out-Host } finally { $ErrorActionPreference = $_no }
  if ($LASTEXITCODE -ne 0) { Fail "$_nw 失败（退出码 $LASTEXITCODE）" }
}
function PyOut([string]$code) {  # 用程序环境跑一小段 Python，返回输出
  $old = $env:PYTHONPATH; $env:PYTHONPATH = $Repo
  try { $r = & $Py -c $code } finally { $env:PYTHONPATH = $old }
  if ($LASTEXITCODE -ne 0) { Fail "Python 执行失败" }
  "$r".Trim()
}
function Rand($n) { PyOut "import secrets; print(secrets.token_urlsafe($n).replace('-', 'x').replace('_', 'y'))" }
function PwHash($pw) {
  $env:PW = $pw
  try { PyOut "import os; from nagisa.webauth import hash_password; print(hash_password(os.environ['PW']))" } finally { Remove-Item Env:PW }
}
function Installed { (Test-Path $Py) -and (Test-Path (Join-Path $Venv "nagisa-ok")) }
function Need-Env { if (-not (Installed)) { Fail "先安装运行环境（菜单 1）" } }
function CharDir($n) { Join-Path $Root $n }
function Instances {
  if (Test-Path $Root) { @(Get-ChildItem $Root -Directory | Where-Object { $_.Name -match '^[a-z0-9]' -and (Test-Path (Join-Path $_.FullName ".env")) } | ForEach-Object { $_.Name }) }
}
function EnvGet($n, $k) {
  foreach ($l in [IO.File]::ReadAllLines((Join-Path (CharDir $n) ".env"), $Utf8)) { if ($l.StartsWith("$k=")) { return $l.Substring($k.Length + 1) } }
  ""
}
function EnvSet($n, $k, $v) {
  $f = Join-Path (CharDir $n) ".env"; $hit = $false
  $out = foreach ($l in [IO.File]::ReadAllLines($f, $Utf8)) { if ($l.StartsWith("$k=")) { if (-not $hit) { "$k=$v" }; $hit = $true } else { $l } }
  if (-not $hit) { $out = @($out) + "$k=$v" }
  [IO.File]::WriteAllLines($f, [string[]]@($out), $Utf8)
}
function Protect($f) {  # 只让当前用户和系统读：里面有 API Key
  $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
  $null = & icacls.exe $f /inheritance:r /grant:r "*${me}:F" "*S-1-5-18:F" /q
}
function SaveJson($o, $f) { [IO.File]::WriteAllText($f, ($o | ConvertTo-Json -Depth 8), $Utf8) }
function LoadJson($f) { [IO.File]::ReadAllText($f, $Utf8) | ConvertFrom-Json }
function PickOne {
  $l = @(Instances); if (-not $l.Count) { Fail "还没有角色，先新建一个（菜单 2）" }
  if ($l.Count -eq 1) { return $l[0] }
  for ($i = 0; $i -lt $l.Count; $i++) { Write-Host "  $($i + 1)) $($l[$i])  $(EnvGet $l[$i] CHAR_NAME)" }
  $c = Ask "选择角色" "1"
  if ($c -notmatch '^\d+$' -or [int]$c -lt 1 -or [int]$c -gt $l.Count) { Fail "没有这个选项" }
  $l[[int]$c - 1]
}
function Targets($n) {
  if ($n -eq "all" -or $n -eq "") { return @(Instances) }
  if (@(Instances) -notcontains $n) { Fail "没有这个角色：$n" }
  @($n)
}

# ---------------------------------------------------------------- 进程：在后台运行，输出写进日志，进程号记在 run.pid
function GetProc($dir, $mark) {  # 进程号可能被别的程序复用，所以还要核对命令行
  $f = Join-Path $dir "run.pid"
  if (-not (Test-Path $f)) { return $null }
  $id = "$(Get-Content $f -TotalCount 1)".Trim(); if ($id -notmatch '^\d+$') { return $null }
  $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
  if ($p -and $p.CommandLine -and $p.CommandLine.Contains($mark) -and $p.CommandLine.Contains($dir)) { $p } else { $null }
}
function Launch($dir, $exe, $arguments, $vars, $mark) {
  $log = Join-Path $dir "run.log"
  if (Test-Path $log) { Move-Item $log (Join-Path $dir "run.old.log") -Force }
  $save = @{}
  $vars["PYTHONUTF8"] = "1"; $vars["PYTHONUNBUFFERED"] = "1"; $vars["PYTHONHOME"] = $null
  foreach ($k in $vars.Keys) { $save[$k] = [Environment]::GetEnvironmentVariable($k); [Environment]::SetEnvironmentVariable($k, $vars[$k]) }
  try {
    # 经过 cmd 转一道，才能把输出和报错写进同一个日志
    $p = Start-Process cmd.exe -ArgumentList "/d /s /c `"`"$exe`" $arguments >> `"$log`" 2>&1`"" -WorkingDirectory $dir -WindowStyle Hidden -PassThru
  } finally { foreach ($k in $save.Keys) { [Environment]::SetEnvironmentVariable($k, $save[$k]) } }
  [IO.File]::WriteAllText((Join-Path $dir "run.pid"), "$($p.Id)")
}
function Kill-Tree($p, $dir) {
  $null = cmd.exe /c "taskkill /PID $($p.ProcessId) /T /F 2>&1"
  for ($i = 0; $i -lt 20 -and (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 200 }
  Remove-Item (Join-Path $dir "run.pid") -ErrorAction SilentlyContinue
}
function CharProc($n) { GetProc (CharDir $n) "-m nagisa" }
function PortBusy($port) { [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) }
function LocalUrl($n) { "http://127.0.0.1:$(EnvGet $n WEB_PORT)/$(EnvGet $n WEB_SECRET_PATH)/" }

function Start-Char($n) {
  Need-Env
  if (CharProc $n) { Ok "$n 已经在运行"; return }
  $d = CharDir $n; $port = [int](EnvGet $n WEB_PORT)
  if (PortBusy $port) { Bad "$n：端口 $port 被别的程序占用，用菜单 3 换一个"; return }
  $mod = if (EnvGet $n TG_TOKEN) { "nagisa" } else { "nagisa.webonly" }
  Launch $d $Py "-m $mod" @{ NAGISA_HOME = $d; PYTHONPATH = $Repo; NAGISA_WEBONLY = $null } "-m nagisa"
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if (PortBusy $port) { Ok "$n 已启动：$(LocalUrl $n)"; return }
    if (-not (CharProc $n)) { break }
  }
  if (CharProc $n) { Warn "$n 还在启动（Telegram 连接慢时会这样），稍后用「查看状态」确认"; return }
  $all = if (Test-Path "$d\run.log") { [IO.File]::ReadAllText("$d\run.log", $Utf8) } else { "" }
  if ($all.Contains("TelegramUnauthorizedError")) { Bad "$n 启动失败：Telegram bot token 不对或已失效，用菜单 3 → 6 重新填"; return }
  if ($all.Contains("TelegramNetworkError")) { Bad "$n 启动失败：连不上 Telegram。需要代理的话，在 .env 里加一行 TG_PROXY=http://127.0.0.1:端口"; return }
  Bad "$n 启动失败，日志最后几行："; Get-Content (Join-Path $d "run.log") -Tail 8 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "    $_" }
}
function Stop-Char($n) {
  $p = CharProc $n
  if ($p) { Kill-Tree $p (CharDir $n); Ok "$n 已停止" } else { Write-Host "    $n 没在运行" }
}
function TtsProc { GetProc $Tts "tts_worker.py" }
function HasTts { Test-Path (Join-Path $Tts "worker_config.json") }
function Start-Tts {
  if (-not (HasTts)) { return }
  if (TtsProc) { Ok "语音已经在运行"; return }
  $c = LoadJson (Join-Path $Tts "worker_config.json")
  if (-not @($c.servers).Count) { return }
  if (-not (Test-Path $c.python)) { Bad "找不到语音环境：$($c.python)，用菜单 4 重新设置"; return }
  Launch $Tts $c.python "`"$(Join-Path $Repo 'tts_worker.py')`" `"$(Join-Path $Tts 'worker_config.json')`"" @{ PYTHONPATH = $null; NAGISA_HOME = $null } "tts_worker.py"
  Start-Sleep 2
  if (TtsProc) { Ok "语音已启动，加载模型要几十秒，第一次还要下载约 1.3GB" } else { Bad "语音启动失败，日志：$Tts\run.log"; Get-Content "$Tts\run.log" -Tail 6 -Encoding UTF8 | ForEach-Object { Write-Host "    $_" } }
}
function Stop-Tts { $p = TtsProc; if ($p) { Kill-Tree $p $Tts; Ok "语音已停止" } }

function Ctl($act, $n) {
  $t = @(Targets $n); if (-not $t.Count) { Fail "还没有角色" }
  $all = ($n -eq "all" -or $n -eq "")
  if ($act -ne "start") { foreach ($x in $t) { Stop-Char $x }; if ($all) { Stop-Tts } }
  if ($act -ne "stop") { foreach ($x in $t) { Start-Char $x }; Start-Tts }
}
function CtlMenu($act) {
  $l = @(Instances); if (-not $l.Count) { Fail "还没有角色" }
  for ($i = 0; $i -lt $l.Count; $i++) { Write-Host "  $($i + 1)) $($l[$i])" }
  if (HasTts) { Write-Host "  v) 只操作语音" }
  Write-Host "  a) 全部"
  $c = Ask "选择" "a"
  if ($c -eq "a") { Ctl $act "all" }
  elseif ($c -eq "v") { if ($act -ne "start") { Stop-Tts }; if ($act -ne "stop") { Start-Tts } }
  elseif ($c -match '^\d+$' -and [int]$c -ge 1 -and [int]$c -le $l.Count) { Ctl $act $l[[int]$c - 1] }
  else { Fail "没有这个选项" }
}

# ---------------------------------------------------------------- 1. 运行环境
function Find-Python {  # 跳过应用商店的占位程序，只要 3.10 以上
  $c = @()
  foreach ($v in "3.12", "3.13", "3.11", "3.10") { $c += , @("py", "-$v") }
  $c += , @("python"); $c += , @("python3")
  $old = $ErrorActionPreference; $ErrorActionPreference = "SilentlyContinue"
  try {
    foreach ($x in $c) {
      if (-not (Get-Command $x[0] -CommandType Application -ErrorAction SilentlyContinue)) { continue }
      $rest = @($x | Select-Object -Skip 1)
      $r = & $x[0] @rest -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null
      if ($LASTEXITCODE -eq 0 -and $r -and (Test-Path "$r")) { return "$r" }
    }
  } finally { $ErrorActionPreference = $old }
  $null
}
function Install-Env {
  $p = Find-Python
  if (-not $p) {
    Warn "没有找到 Python 3.10 以上版本"
    if (-not (Get-Command winget -CommandType Application -ErrorAction SilentlyContinue)) { Fail "请到 https://www.python.org/downloads/ 安装 Python（勾选 Add to PATH），再回来选 1" }
    if (-not (YesNo "用 winget 安装 Python 3.12" "y")) { return }
    Native { winget install -e --id Python.Python.3.12 --scope user } "安装 Python"
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    $p = Find-Python; if (-not $p) { Fail "Python 装好了但还找不到，请关掉这个窗口重新打开" }
  }
  $p = (Ask "使用的 Python" $p).Trim('"')
  if (-not (Test-Path $p)) { Fail "找不到：$p" }
  $run = @(Instances | Where-Object { CharProc $_ })
  if ($run.Count) { Warn "正在运行：$($run -join '、')，安装时会先停下"; foreach ($x in $run) { Stop-Char $x } }
  if ((Test-Path $Py) -and (YesNo "已经有运行环境，删掉重建吗（n = 只更新依赖）" "n")) { Remove-Item $Venv -Recurse -Force }
  if (-not (Test-Path $Py)) { Say "创建运行环境"; Native { & $p -m venv $Venv } "创建环境" }
  Say "安装依赖（第一次要一两分钟）"
  Native { & $Py -m pip install -q --disable-pip-version-check -r (Join-Path $Repo "requirements.txt") } "安装依赖"
  [IO.File]::WriteAllText((Join-Path $Venv "nagisa-ok"), "")
  New-Item -ItemType Directory $Root -Force | Out-Null
  Ok "运行环境就绪"
  foreach ($x in $run) { Start-Char $x }
}

# ---------------------------------------------------------------- 2. 新建角色
$Templates = [ordered]@{
  nagisa = @("nagisa\prompts", "古河渚", "渚", "丁寧で少し控えめな")
  kyou   = @("characters\kyou", "藤林杏", "杏", "勝ち気で姉御肌な")
  ao     = @("characters\ao", "空門蒼", "蒼", "ツンとして早とちりな")
  kamome = @("characters\kamome", "久島鴎", "鴎", "お嬢様風でいたずらっぽい")
}
$PromptFiles = "persona_v2_1.md", "canon_v2_1.md", "relationship_v2_1.md", "agency_v2_1.md", "facts.md", "summarize_v2_1.md"
function Resolve-Prompts($t) {
  if ($Templates.Contains($t)) { return (Join-Path $Repo $Templates[$t][0]) }
  $t = $t.Trim('"').TrimEnd('\')
  if (-not (Test-Path -LiteralPath $t -PathType Container)) { Fail "没有这个模板，也不是目录：$t" }
  if (-not (Test-Path -LiteralPath (Join-Path $t "persona_v2_1.md"))) { Fail "$t 里没有 persona_v2_1.md" }
  $miss = @($PromptFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $t $_)) })
  if ($miss.Count) { Warn "缺少 $($miss -join '、')，会用渚的模板补上（建议之后按你的角色改）" }
  (Resolve-Path -LiteralPath $t).ProviderPath
}
function Copy-Prompts($src, $dst) {
  New-Item -ItemType Directory $dst -Force | Out-Null
  Get-ChildItem -LiteralPath $src | Copy-Item -Destination $dst -Recurse -Force
  foreach ($f in $PromptFiles) { if (-not (Test-Path (Join-Path $dst $f))) { Copy-Item (Join-Path $Repo "nagisa\prompts\$f") $dst } }
}
function Ask-Llm {
  Write-Host "  1) DeepSeek   2) Gemini   3) 其他 OpenAI 兼容接口（OpenRouter、本地模型……）"
  $r = @{ p = "openai"; b = ""; m = ""; k = "" }
  switch (Ask "大模型服务商" "1") {
    "2" { $r.b = "https://generativelanguage.googleapis.com/v1beta/openai"; $r.m = Ask "模型名" "gemini-3.5-flash-lite" }
    "3" { $r.b = Ask "接口地址（到 /v1 为止）"; $r.m = Ask "模型名" }
    default { $r.p = "deepseek"; $r.m = Ask "模型名" "deepseek-flash" }
  }
  $r.k = AskSecret "API Key（输入时不显示）"
  if (-not $r.m -or -not $r.k) { Fail "模型名和 API Key 都不能为空（本地模型没有 Key 就随便填几个字符）" }
  $r
}
function Ask-Password {
  for ($i = 0; $i -lt 3; $i++) {
    $a = AskSecret "网页登录密码（至少 12 位）"
    if ($a.Length -lt 12) { Warn "太短了"; continue }
    if ((AskSecret "再输入一次") -ceq $a) { return $a }
    Warn "两次不一致"
  }
  Fail "密码设置失败"
}
function Ask-Path($cur) {
  $p = Ask "安全入口（网址里的一段路径，8–64 位字母数字 - _；回车随机生成）" $(if ($cur) { $cur } else { "随机" })
  if ($p -eq "随机") { return (Rand 18) }
  if ($p -notmatch '^[A-Za-z0-9_-]{8,64}$') { Fail "格式不对：只能用字母、数字、- 和 _，8–64 位" }
  $p
}
function Ask-Port($d) {
  $p = Ask "网页端口" $d
  if ($p -notmatch '^\d+$' -or [int]$p -lt 1024 -or [int]$p -gt 65535) { Fail "端口应该是 1024–65535 之间的数字" }
  $p
}
function Ask-Host($cur) {
  Write-Host "  监听范围：1) 只有这台电脑能打开   2) 同一 Wi-Fi 的手机、平板也能打开（公共 Wi-Fi 下不要选）"
  if ((Ask "选择" $(if ($cur -eq "0.0.0.0") { "2" } else { "1" })) -eq "2") { "0.0.0.0" } else { "127.0.0.1" }
}
function Free-Port {
  $used = @(Instances | ForEach-Object { EnvGet $_ WEB_PORT }); $p = 8780
  while ((PortBusy $p) -or $used -contains "$p") { $p++ }
  $p
}
function TimeZoneName {
  $m = @{ "Taipei Standard Time" = "Asia/Taipei"; "China Standard Time" = "Asia/Shanghai"; "Tokyo Standard Time" = "Asia/Tokyo"; "Singapore Standard Time" = "Asia/Singapore"
    "Korea Standard Time" = "Asia/Seoul"; "GMT Standard Time" = "Europe/London"; "W. Europe Standard Time" = "Europe/Berlin"; "Romance Standard Time" = "Europe/Paris"
    "Eastern Standard Time" = "America/New_York"; "Central Standard Time" = "America/Chicago"; "Pacific Standard Time" = "America/Los_Angeles" }
  $id = (Get-TimeZone).Id; if ($m[$id]) { $m[$id] } else { "" }
}
function Ask-Tz($d) {
  $z = Ask "时区（角色按这个时间作息，例如 Asia/Shanghai）" $d
  if ($z -notmatch '^[A-Za-z0-9_+/-]+$') { Fail "时区格式不对" }
  if ((PyOut "from zoneinfo import ZoneInfo`ntry:`n  ZoneInfo('$z'); print('ok')`nexcept Exception: print('no')") -ne "ok") { Fail "不认识这个时区：$z" }
  $z
}
function Ask-Tg {
  $t = AskSecret "Telegram bot token（@BotFather 给的）"
  if ($t -notmatch '^\d+:[A-Za-z0-9_-]+$') { Fail "token 格式不对" }
  $u = Ask "允许聊天的 Telegram 用户 ID（@userinfobot 可查）"
  if ($u -notmatch '^\d+$') { Fail "用户 ID 应该是一串数字" }
  @{ t = $t; u = $u }
}
function New-Char($n) {
  Need-Env
  if (-not $n) { $n = Ask "角色的英文代号（小写，例如 nagisa / ao）" }
  if ($n -cnotmatch '^[a-z0-9][a-z0-9_-]{0,30}$') { Fail "代号只能用小写字母、数字、- 和 _" }
  $d = CharDir $n
  if (Test-Path (Join-Path $d ".env")) { Fail "$n 已经存在，用菜单 3 修改它" }

  Write-Host "`n人格文件：填自带模板的名字（$($Templates.Keys -join ' / ')），或者你自己的人格文件目录。"
  $tpl = Ask "模板名或人格文件目录" $(if ($Templates.Contains($n)) { $n } else { "nagisa" })
  $src = Resolve-Prompts $tpl
  $t = if ($Templates.Contains($tpl)) { $Templates[$tpl] } else { @("", "", "", "自然な") }
  $cn = Ask "角色全名" $t[1]; if (-not $cn) { Fail "角色名不能为空" }
  $cs = Ask "角色简称（对话框里显示）" $(if ($t[2]) { $t[2] } else { $cn.Substring(0, 1) })
  $ct = Ask "口吻（日语形容，翻译时用）" $t[3]

  Write-Host "`n聊天渠道：网页一定会开；Telegram 和 QQ 可以都接、接一个或都不接，记忆共用。"
  $tg = @{ t = ""; u = "" }
  if (YesNo "接 Telegram 机器人" "n") { $tg = Ask-Tg }
  $qq = YesNo "接 QQ（用 NapCat 登录一个小号当作角色本人）" "n"

  Write-Host "`n主对话用的模型"; $m = Ask-Llm
  $a = @{ p = ""; b = ""; m = ""; k = "" }
  if (YesNo "翻译、表情、情绪评分这些辅助调用，要单独用一个（更便宜的）服务商吗" "n") { $a = Ask-Llm }
  Write-Host ""
  $tz = Ask-Tz (TimeZoneName)
  $port = Ask-Port (Free-Port)
  $wh = Ask-Host ""
  $sp = Ask-Path ""
  $hash = PwHash (Ask-Password)

  New-Item -ItemType Directory "$d\data", "$d\assets" -Force | Out-Null
  Copy-Prompts $src "$d\prompts"
  $f = Join-Path $d ".env"
  [IO.File]::WriteAllText($f, "", $Utf8); Protect $f
  [IO.File]::WriteAllLines($f, [string[]]@(
      "# $cn —— nagisa.ps1 生成。可以直接编辑，改完重启才生效",
      "TG_TOKEN=$($tg.t)", "ALLOWED_USERS=$($tg.u)",
      "LLM_PROVIDER=$($m.p)", "LLM_BASE_URL=$($m.b)", "LLM_MODEL=$($m.m)", "LLM_API_KEY=$($m.k)",
      "LLM_AUX_PROVIDER=$($a.p)", "LLM_AUX_BASE_URL=$($a.b)", "LLM_AUX_MODEL=$($a.m)", "LLM_AUX_API_KEY=$($a.k)",
      "TIMEZONE=$tz", "DATA_DIR=$d\data", "PROMPTS_DIR=$d\prompts",
      "CHAR_ID=$n", "CHAR_NAME=$cn", "CHAR_SHORT=$cs", "CHAR_TONE=$ct",
      "WEB_ENABLED=on", "WEB_HOST=$wh", "WEB_PORT=$port", "WEB_CHAT_ID=$(if ($tg.u) { $tg.u } else { 1 })",
      "WEB_ASSETS_DIR=$d\assets", "WEB_COOKIE_SECURE=off", "WEB_SECRET_PATH=$sp",
      "WEB_PASSWORD_HASH=$hash", "WEB_SESSION_SECRET=$(Rand 32)",
      "TTS_WORKER_TOKEN=$(Rand 24)", "TTS_CHAR=$n", "TTS_VERSION=$n-v1"), $Utf8)
  Ok "$cn 已创建：$d"
  Write-Host "    立绘和背景放进 $d\assets\（格式见 ASSETS.md），没有也能聊。"
  if ($qq) { Write-Host ""; Setup-Qq $n }
  if (YesNo "登录 Windows 时自动启动这个角色" "n") { Set-Auto $n $true }
  if (YesNo "现在启动" "y") { Start-Char $n; if (CharProc $n) { Show-Url $n; if (-not $Piped -and (YesNo "用浏览器打开" "y")) { Start-Process (LocalUrl $n) } } }
}
function Show-Url($n) {
  Write-Host "    这台电脑：$(LocalUrl $n)"
  if ((EnvGet $n WEB_HOST) -eq "0.0.0.0") {
    $r = Get-NetRoute -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1
    $ip = if ($r) { (Get-NetIPAddress -InterfaceIndex $r.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1).IPAddress }
    if ($ip) { Write-Host "    手机、平板：http://${ip}:$(EnvGet $n WEB_PORT)/$(EnvGet $n WEB_SECRET_PATH)/（第一次要在 Windows 防火墙弹窗里点允许）" }
  }
}

# ---------------------------------------------------------------- QQ（NapCat）
function Setup-Qq($n) {
  Write-Host "  QQ 用 NapCat 登录一个小号，再连到这里。个人号这样用不符合腾讯用户协议，" -ForegroundColor Yellow
  Write-Host "  可能被强制下线、限制功能甚至封号，请只用不重要的小号。" -ForegroundColor Yellow
  $u = Ask "允许和她聊天的 QQ 号（你的大号；多个用逗号；填 off 关闭 QQ）" (EnvGet $n QQ_ALLOWED_USERS)
  if (-not $u -or $u -eq "off") { EnvSet $n QQ_ONEBOT_TOKEN ""; EnvSet $n QQ_ALLOWED_USERS ""; Ok "QQ 已关闭"; return }
  if ($u -notmatch '^\d+(,\d+)*$') { Fail "QQ 号格式不对" }
  EnvSet $n QQ_ALLOWED_USERS $u
  if (-not (EnvGet $n QQ_ONEBOT_TOKEN)) { EnvSet $n QQ_ONEBOT_TOKEN (Rand 24) }
  $pc = EnvGet $n PROACTIVE_CHANNEL; if (-not $pc) { $pc = "both" }
  $pc = Ask "主动消息发到哪边（both 两边 / qq / telegram / auto 你最近说话的那边）" $pc
  if (@("both", "qq", "telegram", "auto") -notcontains $pc) { Fail "只能填 both、qq、telegram 或 auto" }
  EnvSet $n PROACTIVE_CHANNEL $pc
  EnvSet $n QQ_VOICE $(if (YesNo "每轮回复后再发一条语音（要先配好语音）" "n") { "on" } else { "off" })
  $url = "ws://127.0.0.1:$(EnvGet $n WEB_PORT)/$(EnvGet $n WEB_SECRET_PATH)/onebot"; $tok = EnvGet $n QQ_ONEBOT_TOKEN
  Write-Host "`n  NapCat 要自己下载：https://github.com/NapNeko/NapCatQQ/releases（按它的说明启动，用小号扫码登录）"
  Write-Host "  登录后打开它的 WebUI →「网络配置」→ 新建「WebSocket 客户端」："
  Write-Host "    URL     $url"
  Write-Host "    Token   $tok"
  Write-Host "    消息格式 array，启用并保存。然后用大号加小号为好友，发句话试试。"
  if (-not (EnvGet $n TG_TOKEN)) { Warn "没接 Telegram：QQ 能正常聊天，但主动消息要接了 Telegram 并在那边发 /proactive on 才会有" }
  Ok "QQ 配置已保存，重启角色后生效"
}

# ---------------------------------------------------------------- 3. 修改配置
function Edit-Char {
  $n = PickOne
  while ($true) {
    $d = CharDir $n
    Write-Host "`n修改 $n（$(EnvGet $n CHAR_NAME)）  $(if (CharProc $n) { '运行中' } else { '未运行' })" -ForegroundColor Magenta
    Write-Host "  1) 大模型（$(EnvGet $n LLM_PROVIDER) / $(EnvGet $n LLM_MODEL)）      2) 辅助调用的模型（$(if (EnvGet $n LLM_AUX_MODEL) { EnvGet $n LLM_AUX_MODEL } else { '和主对话相同' })）"
    Write-Host "  3) 安全入口      4) 网页密码      5) 端口 / 监听范围（$(EnvGet $n WEB_HOST):$(EnvGet $n WEB_PORT)）"
    Write-Host "  6) Telegram（$(if (EnvGet $n TG_TOKEN) { '已接' } else { '未接' })）      7) QQ（$(if (EnvGet $n QQ_ONEBOT_TOKEN) { '已接' } else { '未接' })）"
    Write-Host "  8) 角色名 / 口吻 / 时区      9) 换人格文件目录      10) 用记事本改 .env"
    Write-Host "  0) 返回"
    $relink = $false
    try {
      switch (Ask "选择" "0") {
        "1" { $m = Ask-Llm; EnvSet $n LLM_PROVIDER $m.p; EnvSet $n LLM_BASE_URL $m.b; EnvSet $n LLM_MODEL $m.m; EnvSet $n LLM_API_KEY $m.k }
        "2" {
          $m = @{ p = ""; b = ""; m = ""; k = "" }; if (YesNo "单独用一个服务商（n = 和主对话相同）" "y") { $m = Ask-Llm }
          EnvSet $n LLM_AUX_PROVIDER $m.p; EnvSet $n LLM_AUX_BASE_URL $m.b; EnvSet $n LLM_AUX_MODEL $m.m; EnvSet $n LLM_AUX_API_KEY $m.k
        }
        "3" { EnvSet $n WEB_SECRET_PATH (Ask-Path (EnvGet $n WEB_SECRET_PATH)); $relink = $true }
        "4" { EnvSet $n WEB_PASSWORD_HASH (PwHash (Ask-Password)); EnvSet $n WEB_SESSION_SECRET (Rand 32); Ok "密码已改，所有设备要重新登录" }
        "5" { $p = Ask-Port (EnvGet $n WEB_PORT); EnvSet $n WEB_HOST (Ask-Host (EnvGet $n WEB_HOST)); EnvSet $n WEB_PORT $p; $relink = $true }
        "6" {
          if ((EnvGet $n TG_TOKEN) -and -not (YesNo "已经接了 Telegram：y = 换一个 bot，n = 断开" "y")) { EnvSet $n TG_TOKEN "" }
          else {
            $t = Ask-Tg; $old = EnvGet $n WEB_CHAT_ID
            EnvSet $n TG_TOKEN $t.t; EnvSet $n ALLOWED_USERS $t.u
            if ($old -ne $t.u) {
              Warn "网页现在的聊天记录和 Telegram 是分开的。合并到 Telegram 的话，网页会改用新的（空的）记录，旧记录仍在数据库里。"
              if (YesNo "网页和 Telegram 共用记忆" "y") { EnvSet $n WEB_CHAT_ID $t.u }
            }
          }
        }
        "7" { Setup-Qq $n }
        "8" {
          EnvSet $n CHAR_NAME (Ask "角色全名" (EnvGet $n CHAR_NAME)); EnvSet $n CHAR_SHORT (Ask "简称" (EnvGet $n CHAR_SHORT))
          EnvSet $n CHAR_TONE (Ask "口吻" (EnvGet $n CHAR_TONE)); EnvSet $n TIMEZONE (Ask-Tz (EnvGet $n TIMEZONE))
        }
        "9" {
          $s = Resolve-Prompts (Ask "模板名或人格文件目录"); $b = "$d\prompts.bak-$(Get-Date -f yyyyMMdd-HHmmss)"
          Move-Item "$d\prompts" $b; Copy-Prompts $s "$d\prompts"; Ok "已换成 $s（旧的在 $b）"
        }
        "10" { Start-Process notepad.exe "`"$d\.env`"" -Wait; $relink = $true }
        default { return }
      }
      if ($relink -and (HasTts)) { Write-TtsConfig; if (TtsProc) { Stop-Tts; Start-Tts } }
      if (CharProc $n) { Stop-Char $n; Start-Char $n }
      if ($relink) { Show-Url $n; if (EnvGet $n QQ_ONEBOT_TOKEN) { Warn "地址变了：NapCat 里的 URL 也要改成 ws://127.0.0.1:$(EnvGet $n WEB_PORT)/$(EnvGet $n WEB_SECRET_PATH)/onebot" } }
    } catch { ShowErr $_ }
  }
}

# ---------------------------------------------------------------- 4. 语音
function Write-TtsConfig($py = "", $threads = -1, $device = "") {
  $f = Join-Path $Tts "worker_config.json"; $old = if (Test-Path $f) { LoadJson $f } else { $null }
  $mf = Join-Path $Tts "models.json"; $models = if (Test-Path $mf) { LoadJson $mf } else { [pscustomobject]@{} }
  $have = @($models.PSObject.Properties | ForEach-Object { $_.Name })
  $sv = @(Instances | Where-Object { $have -contains (EnvGet $_ TTS_CHAR) } | ForEach-Object {
      [ordered]@{ name = $_; server = "http://127.0.0.1:$(EnvGet $_ WEB_PORT)/$(EnvGet $_ WEB_SECRET_PATH)"; token = (EnvGet $_ TTS_WORKER_TOKEN) } })
  if (-not $py -and $old) { $py = $old.python }
  if ($threads -lt 0) { $threads = if ($old) { $old.threads } else { 0 } }
  if (-not $device) { $device = if ($old) { $old.device } else { "cpu" } }
  if (-not (Test-Path $f)) { [IO.File]::WriteAllText($f, "{}", $Utf8); Protect $f }
  SaveJson ([ordered]@{ python = $py; servers = $sv; device = $device; threads = [int]$threads; params = [ordered]@{ noise = 0.4; noise_w = 0.6; sdp_ratio = 0.2 }; models = $models }) $f
}
function Test-Sbv2($py) {
  if (-not (Test-Path $py)) { return $false }
  $old = $ErrorActionPreference; $ErrorActionPreference = "SilentlyContinue"
  try { $null = & $py -c "import torch, soundfile, transformers; from style_bert_vits2.tts_model import TTSModel" 2>$null; $LASTEXITCODE -eq 0 } finally { $ErrorActionPreference = $old }
}
function Voice-Menu {
  Need-Env
  Write-Host "`n语音用 Style-Bert-VITS2，要用你自己准备的声音模型。需要约 3GB 内存、4GB 磁盘。"
  Write-Host "  1) 设置语音 / 给某个角色登记声音模型      2) 停用某个角色的语音      3) 看语音日志      0) 返回"
  switch (Ask "选择" "0") {
    "1" { Setup-Voice }
    "2" {
      $n = PickOne; $f = Join-Path $Tts "models.json"; if (-not (Test-Path $f)) { Fail "还没有登记过声音模型" }
      $m = LoadJson $f; $m.PSObject.Properties.Remove((EnvGet $n TTS_CHAR)); SaveJson $m $f; Write-TtsConfig
      if (TtsProc) { Stop-Tts; Start-Tts }; Ok "$n 不再使用语音（模型文件没有动）"
    }
    "3" { if (Test-Path "$Tts\run.log") { Get-Content "$Tts\run.log" -Tail 40 -Encoding UTF8 } else { Write-Host "还没有日志" } }
  }
}
function Setup-Voice {
  $n = PickOne; New-Item -ItemType Directory $Tts -Force | Out-Null
  $f = Join-Path $Tts "worker_config.json"; $cur = if (Test-Path $f) { (LoadJson $f).python } else { "" }
  $own = Join-Path $Tts "venv\Scripts\python.exe"; $device = ""
  if (-not $cur -or -not (Test-Sbv2 $cur)) {
    Write-Host "  语音环境：1) 新装一个（下载约 1GB）   2) 用电脑上已有的 Style-Bert-VITS2 环境"
    if ((Ask "选择" "1") -eq "2") {
      $cur = AskFile "那个环境的 python.exe 完整路径"
      Say "检查这个环境"
      if (-not (Test-Sbv2 $cur)) { Fail "这个环境里缺东西，至少要有 torch、soundfile 和 style-bert-vits2" }
    } else {
      $gpu = [bool](Get-Command nvidia-smi -CommandType Application -ErrorAction SilentlyContinue)
      if ($gpu) { $gpu = YesNo "检测到 NVIDIA 显卡，用显卡合成（下载会多 2GB 以上）" "n" }
      if (-not (Test-Path $own)) { $b = Find-Python; if (-not $b) { Fail "找不到 Python" }; Native { & $b -m venv (Join-Path $Tts "venv") } "创建语音环境" }
      Say "安装 PyTorch（几分钟）"      # 2.16 删掉了 SBV2 2.5.0 用到的 torch.jit.script
      $idx = if ($gpu) { "https://download.pytorch.org/whl/cu126" } else { "https://download.pytorch.org/whl/cpu" }
      Native { & $own -m pip install -q --disable-pip-version-check "torch<2.16" --index-url $idx } "安装 PyTorch"
      Say "安装 Style-Bert-VITS2"
      Native { & $own -m pip install -q --disable-pip-version-check "style-bert-vits2==2.5.0" "torch<2.16" soundfile "transformers<5" "numpy<2" } "安装 Style-Bert-VITS2"
      if (-not (Test-Sbv2 $own)) { $ErrorActionPreference = "Continue"; & $own -c "import soundfile; from style_bert_vits2.tts_model import TTSModel" | Out-Host; Fail "装完了但加载不了，请把上面的报错发到 GitHub issue" }
      $cur = $own; $device = if ($gpu) { "cuda" } else { "cpu" }
    }
    Ok "语音环境就绪"
  }
  Write-Host "`n给 $n 登记声音模型（三个文件，都在训练输出的目录里）："
  $m = AskFile "模型文件 .safetensors 的完整路径"; $md = Split-Path $m
  $cf = AskFile "config.json" (Join-Path $md "config.json"); $sv = AskFile "style_vectors.npy" (Join-Path $md "style_vectors.npy")
  $th = Ask "合成用几个 CPU 线程（0 = 全部）" "0"; if ($th -notmatch '^\d+$') { Fail "应该是数字" }
  $mf = Join-Path $Tts "models.json"; $models = if (Test-Path $mf) { LoadJson $mf } else { [pscustomobject]@{} }
  $models | Add-Member -NotePropertyName (EnvGet $n TTS_CHAR) -NotePropertyValue ([pscustomobject]@{ model = $m; config = $cf; style_vectors = $sv }) -Force
  SaveJson $models $mf; Write-TtsConfig $cur ([int]$th) $device
  # 换了模型就换版本号，旧模型合成的缓存不会再被用到
  EnvSet $n TTS_VERSION "$n-$([IO.Path]::GetFileNameWithoutExtension($m) -replace '[^A-Za-z0-9_-]', '')"
  if (CharProc $n) { Stop-Char $n; Start-Char $n }
  Stop-Tts; Start-Tts
}

# ---------------------------------------------------------------- 运行 / 维护
function Show-Status($n) {
  $t = @(Targets $n); if (-not $t.Count) { Fail "还没有角色" }
  $script:rc = 0
  $col = @{ "🟢" = @("●", "Green"); "🟡" = @("●", "Yellow"); "🔴" = @("●", "Red"); "⚪" = @("○", "DarkGray") }  # 旧控制台显示不了彩色圆点
  foreach ($x in $t) {
    Write-Host "$x  $(EnvGet $x CHAR_NAME)" -ForegroundColor Magenta
    if (-not (CharProc $x)) { Write-Host "  ● 没有运行" -ForegroundColor Red; $script:rc = 1; continue }
    $d = CharDir $x; $save = $env:NAGISA_HOME, $env:PYTHONPATH, $env:PYTHONUTF8
    $env:NAGISA_HOME = $d; $env:PYTHONPATH = $Repo; $env:PYTHONUTF8 = "1"
    try { $out = & $Py -m nagisa.status; if ($LASTEXITCODE -ne 0) { $script:rc = 1 } }
    finally { $env:NAGISA_HOME, $env:PYTHONPATH, $env:PYTHONUTF8 = $save }
    foreach ($l in $out) {
      $k = $col.Keys | Where-Object { $l.StartsWith($_) } | Select-Object -First 1
      if ($k) { Write-Host "  $($col[$k][0])$($l.Substring($k.Length))" -ForegroundColor $col[$k][1] } else { Write-Host "  $l" }
    }
  }
  if (HasTts) { Write-Host "语音程序：$(if (TtsProc) { '运行中' } else { '没有运行' })" }
}
function Show-List {
  foreach ($x in @(Instances)) {
    "  {0,-12} {1,-6} {2}  {3}{4}" -f $x, (EnvGet $x WEB_PORT), $(if (CharProc $x) { "运行中" } else { "未运行" }), (EnvGet $x CHAR_NAME), $(if (Test-Path (Join-Path (CharDir $x) "autostart")) { "（自启）" } else { "" }) | Write-Host
  }
}
function Set-Auto($n, $on) {
  $f = Join-Path (CharDir $n) "autostart"
  if ($on) { [IO.File]::WriteAllText($f, "") } else { Remove-Item $f -ErrorAction SilentlyContinue }
  if (@(Instances | Where-Object { Test-Path (Join-Path (CharDir $_) "autostart") }).Count) {
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($Lnk)
    $s.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $s.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`" autostart"
    $s.WorkingDirectory = $Repo; $s.WindowStyle = 7; $s.Save()
  } else { Remove-Item $Lnk -ErrorAction SilentlyContinue }
  Ok "$n：登录 Windows 时$(if ($on) { '会' } else { '不会' })自动启动"
}
function Backup-Char($n) {
  Need-Env; New-Item -ItemType Directory $Bk -Force | Out-Null
  foreach ($x in @(Targets $n)) {
    $d = CharDir $x; $tmp = Join-Path $Bk "tmp-$x"; $z = Join-Path $Bk "$x-$(Get-Date -f yyyyMMdd-HHmmss).zip"
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    New-Item -ItemType Directory $tmp | Out-Null
    if (Test-Path "$d\data\nagisa.db") {
      $env:S = "$d\data\nagisa.db"; $env:T = "$tmp\nagisa.db"
      try { $null = PyOut "import os, sqlite3; s = sqlite3.connect(os.environ['S']); t = sqlite3.connect(os.environ['T']); s.backup(t); t.close(); s.close()" } finally { Remove-Item Env:S, Env:T }
    }
    Copy-Item "$d\.env" "$tmp\env.txt"; Copy-Item "$d\prompts" $tmp -Recurse
    Compress-Archive "$tmp\*" $z; Protect $z; Remove-Item $tmp -Recurse -Force
    Ok "$x → $z"
  }
  Write-Host "    备份里有 API Key 和聊天记录，别发给别人。素材不在备份里。"
}
function Update-App {
  Need-Env
  if (-not (Test-Path (Join-Path $Repo ".git"))) { Fail "这份程序不是用 git clone 下载的。请重新下载 ZIP 覆盖到 $Repo（local 目录会保留），再选 1 更新依赖" }
  if (-not (Get-Command git -CommandType Application -ErrorAction SilentlyContinue)) { Fail "没有安装 git" }
  if (@(Instances).Count) { Backup-Char "all" }
  Native { git -C $Repo pull --ff-only } "git pull"
  Native { & $Py -m pip install -q --disable-pip-version-check -r (Join-Path $Repo "requirements.txt") } "更新依赖"
  foreach ($x in @(Instances)) { if (CharProc $x) { Stop-Char $x; Start-Char $x } }
  if (TtsProc) { Stop-Tts; Start-Tts }
  Ok "已更新。角色的人设是各自的副本，更新不会覆盖"
}
function Remove-Char {
  $n = PickOne
  if ((Ask "移除 $n？数据会移到 local\_removed\，不直接删除。输入 $n 确认") -cne $n) { Warn "已取消"; return }
  Stop-Char $n; Set-Auto $n $false
  $dst = Join-Path $Root "_removed"; New-Item -ItemType Directory $dst -Force | Out-Null
  $dst = Join-Path $dst "$n-$(Get-Date -f yyyyMMdd-HHmmss)"
  Move-Item (CharDir $n) $dst
  if (HasTts) { Write-TtsConfig; if (TtsProc) { Stop-Tts; Start-Tts } }
  Ok "已移到 $dst"
}
function Uninstall-All {
  Write-Host "停止所有角色和语音，取消自启，删除运行环境（.venv 和 local\_tts\venv）。"
  Write-Host "聊天记录、配置、人设、备份都会保留在 $Root。"
  if ((Ask "确认请输入 UNINSTALL") -cne "UNINSTALL") { Warn "已取消"; return }
  foreach ($x in @(Instances)) { Stop-Char $x; Remove-Item (Join-Path (CharDir $x) "autostart") -ErrorAction SilentlyContinue }
  Stop-Tts
  Remove-Item $Lnk -ErrorAction SilentlyContinue
  foreach ($v in $Venv, (Join-Path $Tts "venv"), (Join-Path $env:ProgramData "nagisa-agent")) { if (Test-Path $v) { Remove-Item $v -Recurse -Force } }
  Ok "已卸载。确定不要数据的话，自己删掉 $Repo 整个文件夹就干净了"
}
function Logs-Menu {
  $n = PickOne; $f = Join-Path (CharDir $n) "run.log"
  Write-Host "  1) 最近的日志   2) 实时日志（Ctrl+C 结束）   3) 网页地址   4) 用浏览器打开   5) 打开角色文件夹"
  switch (Ask "选择" "1") {
    "1" { if (Test-Path $f) { Get-Content $f -Tail 40 -Encoding UTF8 } else { Write-Host "还没有日志" } }
    "2" { if (Test-Path $f) { Get-Content $f -Tail 20 -Wait -Encoding UTF8 } }
    "3" { Show-Url $n }
    "4" { Start-Process (LocalUrl $n) }
    "5" { Start-Process explorer.exe "`"$(CharDir $n)`"" }
  }
}
function ShowErr($e) {
  $m = $e.Exception.Message
  if ($m.StartsWith("NG:")) { Bad $m.Substring(3) } else { Bad "$m（nagisa.ps1 第 $($e.InvocationInfo.ScriptLineNumber) 行）" }
}

# ---------------------------------------------------------------- 菜单
function Menu {
  while ($true) {
    if (-not $Piped) { Clear-Host }
    Write-Host "  nagisa-agent" -ForegroundColor Magenta -NoNewline; Write-Host "  $Repo" -ForegroundColor DarkGray
    Write-Host "  运行环境：$(if (Installed) { '已安装' } else { '未安装，先选 1' })"
    if (@(Instances).Count) { Write-Host ""; Show-List }
    Write-Host "`n  部署" -ForegroundColor White
    Write-Host "   1) 安装 / 更新运行环境"
    Write-Host "   2) 新建角色（人格文件目录、Telegram、QQ、模型、安全入口……）"
    Write-Host "   3) 修改角色配置"
    Write-Host "   4) 语音（Style-Bert-VITS2、声音模型路径）"
    Write-Host "  运行" -ForegroundColor White
    Write-Host "   5) 启动      6) 停止      7) 重启      8) 查看状态"
    Write-Host "   9) 日志 / 网页地址        10) 登录 Windows 时自启 开/关"
    Write-Host "  维护" -ForegroundColor White
    Write-Host "  11) 备份     12) 更新程序  13) 移除一个角色     14) 卸载"
    Write-Host "   0) 退出（角色会继续在后台运行）`n"
    $c = Ask "选择" "0"
    if ($c -eq "0" -or $c -eq "q") { return }
    try {
      switch ($c) {
        "1" { Install-Env } "2" { New-Char "" } "3" { Edit-Char } "4" { Voice-Menu }
        "5" { CtlMenu "start" } "6" { CtlMenu "stop" } "7" { CtlMenu "restart" } "8" { Show-Status "all" }
        "9" { Logs-Menu }
        "10" { $n = PickOne; Set-Auto $n (-not (Test-Path (Join-Path (CharDir $n) "autostart"))) }
        "11" { Backup-Char "all" } "12" { Update-App } "13" { Remove-Char } "14" { Uninstall-All }
        default { Bad "没有这个选项" }
      }
    } catch { ShowErr $_ }
    if ($c -ne "3" -and -not $Piped) { $null = Read-Host "`n回车返回菜单" }
  }
}

$rc = 0
try {
  switch ($Cmd) {
    "menu" { Menu }
    "install" { Install-Env }
    "new" { New-Char $Name }
    { $_ -in "start", "stop", "restart" } { Ctl $Cmd $Name }
    "status" { Show-Status $Name }
    "list" { Show-List }
    "url" { foreach ($x in @(Targets $Name)) { Write-Host $x; Show-Url $x } }
    "logs" { if (-not $Name) { Fail "用法：nagisa.bat logs <角色>" }; $null = Targets $Name; Get-Content (Join-Path (CharDir $Name) "run.log") -Tail 60 -Encoding UTF8 }
    "backup" { Backup-Char $Name }
    "update" { Update-App }
    "autostart" { foreach ($x in @(Instances)) { if (Test-Path (Join-Path (CharDir $x) "autostart")) { Start-Char $x } }; Start-Tts }
    default { Get-Content $PSCommandPath -Encoding UTF8 -TotalCount 8 | ForEach-Object { $_ -replace '^# ?', '' } }
  }
} catch { ShowErr $_; $rc = 1 }
exit $rc
