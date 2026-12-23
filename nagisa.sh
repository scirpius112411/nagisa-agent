#!/usr/bin/env bash
# nagisa-agent 交互式安装 / 管理脚本（Debian / Ubuntu，需要 root）
#
#   sudo bash nagisa.sh              打开菜单，每一步自己选、自己填
#   nagisa-agent                     安装后在任意目录打开同一个菜单
#   nagisa-agent <命令> [参数]        不进菜单直接执行（适合写进脚本），见 nagisa-agent help
#
# 菜单里的各项互不依赖顺序：环境装好以后，新建角色、配语音、配反代、开机自启
# 都可以单独做、随时回来改。每一项都会先显示当前值，直接回车表示不改。
set -uo pipefail

CONF=${NAGISA_CONF:-/etc/nagisa-agent.conf}
[[ -f $CONF ]] && source "$CONF"
BASE=${BASE:-/opt/nagisa-agent}
SVC_USER=${SVC_USER:-nagisa}
APP=$BASE/app; VENV=$BASE/venv; INST_ROOT=$BASE/instances; TTS_DIR=$BASE/tts; BK=/var/backups/nagisa-agent
SELF="$(readlink -f "${BASH_SOURCE[0]}")"
SRC_DEFAULT="$(dirname "$SELF")"

# ---------------------------------------------------------------- 小工具
c()    { printf '\033[%sm%s\033[0m' "$1" "$2"; }
say()  { echo "$(c '1;36' '==>') $*"; }
ok()   { echo "$(c '1;32' ' ✓ ') $*"; }
warn() { echo "$(c '1;33' ' ! ') $*" >&2; }
err()  { echo "$(c '1;31' ' ✗ ') $*" >&2; }
die()  { err "$*"; exit 1; }
ask()  { local p="$1" d="${2:-}" v=""; read -r -p "$p${d:+ $(c 2 "[$d]")}: " v || true; echo "${v:-$d}"; }
ask_secret() { local v=""; read -r -s -p "$1: " v || true; echo >&2; echo "$v"; }
yesno() { local d="${2:-y}" v; v=$(ask "$1 (y/n)" "$d"); [[ $v =~ ^[Yy] ]]; }
pause() { read -r -p "$(c 2 '回车返回菜单…')" _ || true; }
need_root() { [[ $EUID -eq 0 ]] || die "需要 root：sudo $0 $*"; }
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1).replace('-', 'x').replace('_', 'y'))"; }
installed() { [[ -x $VENV/bin/python && -f $APP/nagisa/core.py ]]; }
instances() { [[ -d $INST_ROOT ]] && find "$INST_ROOT" -mindepth 1 -maxdepth 1 -type d -exec test -f {}/.env \; -printf '%f\n' 2>/dev/null | sort; }
env_get() { grep -m1 "^$2=" "$INST_ROOT/$1/.env" 2>/dev/null | cut -d= -f2-; }
set_env() {  # set_env 实例 键 值（值里有什么字符都安全）
  KEY=$2 VAL=$3 python3 - "$INST_ROOT/$1/.env" <<'EOF'
import os, sys
p, k, v = sys.argv[1], os.environ["KEY"], os.environ["VAL"]
lines = open(p, encoding="utf-8").read().splitlines()
hit = False
for i, l in enumerate(lines):
    if l.startswith(k + "="):
        lines[i] = f"{k}={v}"; hit = True
if not hit:
    lines.append(f"{k}={v}")
open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
EOF
}
pw_hash() { PW="$1" PYTHONPATH="$APP" "$VENV/bin/python" -c 'import os; from nagisa.webauth import hash_password; print(hash_password(os.environ["PW"]))'; }
svc() { echo "nagisa-agent@$1"; }
state() { systemctl is-active "$(svc "$1")" 2>/dev/null || true; }
enabled() { systemctl is-enabled "$(svc "$1")" 2>/dev/null || true; }

pick_instance() {  # 选一个实例，名字输出到 stdout
  local list=() i=1 n
  mapfile -t list < <(instances)
  ((${#list[@]})) || { err "还没有角色实例，先新建一个"; return 1; }
  if ((${#list[@]} == 1)); then echo "${list[0]}"; return 0; fi
  for n in "${list[@]}"; do printf '  %d) %-12s %s\n' $i "$n" "$(env_get "$n" CHAR_NAME)" >&2; i=$((i + 1)); done
  n=$(ask "选择实例（序号或名字）" "1")
  [[ $n =~ ^[0-9]+$ ]] && n=${list[$((n - 1))]:-}
  [[ -n $n && -f $INST_ROOT/$n/.env ]] || { err "没有这个实例"; return 1; }
  echo "$n"
}

valid_path_seg() { [[ $1 =~ ^[A-Za-z0-9_-]{8,64}$ ]]; }

# ---------------------------------------------------------------- 1. 运行环境
install_env() {
  need_root
  local src; src=$(ask "仓库目录（含 nagisa/ 的那个目录）" "${SOURCE:-$SRC_DEFAULT}")
  [[ -f $src/nagisa/core.py ]] || { err "$src 里找不到 nagisa/core.py"; return 1; }
  local base; base=$(ask "安装目录" "$BASE")
  BASE=$base; APP=$BASE/app; VENV=$BASE/venv; INST_ROOT=$BASE/instances; TTS_DIR=$BASE/tts

  local need=()
  command -v python3 >/dev/null || need+=(python3)
  python3 -c 'import venv, ensurepip' 2>/dev/null || need+=(python3-venv)
  command -v rsync >/dev/null || need+=(rsync)
  command -v curl >/dev/null || need+=(curl)
  if ((${#need[@]})); then
    say "安装系统依赖：${need[*]}"
    apt-get update -qq && apt-get install -y -qq "${need[@]}" >/dev/null || { err "apt 安装失败"; return 1; }
  fi
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { err "需要 Python 3.10 以上"; return 1; }

  id "$SVC_USER" >/dev/null 2>&1 || { useradd --system --home "$BASE" --shell /usr/sbin/nologin "$SVC_USER"; ok "创建系统用户 $SVC_USER"; }
  mkdir -p "$APP" "$INST_ROOT" "$TTS_DIR"
  rsync -a --delete --exclude '__pycache__' "$src/nagisa" "$src/characters" "$src/requirements.txt" "$src/tts_worker.py" "$APP/"
  install -m 755 "$src/nagisa.sh" "$BASE/nagisa.sh"
  ln -sf "$BASE/nagisa.sh" /usr/local/bin/nagisa-agent
  printf 'BASE=%q\nSVC_USER=%q\nSOURCE=%q\n' "$BASE" "$SVC_USER" "$src" > "$CONF"
  ok "程序已同步到 $APP"

  [[ -x $VENV/bin/python ]] || { say "创建 Python 环境"; python3 -m venv "$VENV" || return 1; }
  say "安装 Python 依赖（第一次要一两分钟）"
  "$VENV/bin/pip" install -q --upgrade pip >/dev/null
  "$VENV/bin/pip" install -q -r "$APP/requirements.txt" || { err "依赖安装失败"; return 1; }

  cat > "$BASE/run.sh" <<EOF
#!/bin/sh
# systemd 调用：按实例目录里的 mode 决定只跑网页还是 Telegram + 网页
I=$INST_ROOT/\$1
MODE=\$(cat "\$I/mode" 2>/dev/null || echo web)
export NAGISA_HOME="\$I" PYTHONPATH=$APP PYTHONDONTWRITEBYTECODE=1
cd "\$I" || exit 1
if [ "\$MODE" = "telegram" ]; then exec $VENV/bin/python -m nagisa
else exec $VENV/bin/python -m nagisa.webonly; fi
EOF
  chmod 755 "$BASE/run.sh"
  cat > /etc/systemd/system/nagisa-agent@.service <<EOF
[Unit]
Description=nagisa-agent companion (%i)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC_USER
Group=$SVC_USER
ExecStart=$BASE/run.sh %i
Restart=on-failure
RestartSec=5
MemoryMax=220M
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=$INST_ROOT/%i/data

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  ok "运行环境就绪。之后在任意目录输入 nagisa-agent 打开这个菜单"
}

# ---------------------------------------------------------------- 2. 新建角色
declare -A T_DIR=( [nagisa]="nagisa/prompts" [kyou]="characters/kyou" [ao]="characters/ao" [kamome]="characters/kamome" )
declare -A T_NAME=( [nagisa]="古河渚" [kyou]="藤林杏" [ao]="空門蒼" [kamome]="久島鴎" )
declare -A T_SHORT=( [nagisa]="渚" [kyou]="杏" [ao]="蒼" [kamome]="鴎" )
declare -A T_TONE=( [nagisa]="丁寧で少し控えめな" [kyou]="勝ち気で姉御肌な" [ao]="ツンとして早とちりな" [kamome]="お嬢様風でいたずらっぽい" )

PROMPT_FILES=(persona_v2_1.md canon_v2_1.md relationship_v2_1.md agency_v2_1.md facts.md summarize_v2_1.md)
resolve_prompts() {  # 模板名或目录 → 实际目录
  local t=$1
  if [[ -n ${T_DIR[$t]:-} ]]; then echo "$APP/${T_DIR[$t]}"; return 0; fi
  t=${t%/}
  [[ -d $t ]] || { err "没有这个模板，也不是目录：$t"; return 1; }
  [[ -f $t/persona_v2_1.md ]] || { err "$t 里没有 persona_v2_1.md"; return 1; }
  local f miss=()
  for f in "${PROMPT_FILES[@]}"; do [[ -f $t/$f ]] || miss+=("$f"); done
  ((${#miss[@]})) && warn "缺少 ${miss[*]}，会用渚的模板补上（建议之后按你的角色改）"
  echo "$t"
}
install_prompts() {  # 复制人格目录到实例里，缺的文件用渚的模板补
  local src=$1 dst=$2 f
  mkdir -p "$dst"; cp -r "$src"/. "$dst"/
  for f in "${PROMPT_FILES[@]}"; do [[ -f $dst/$f ]] || cp "$APP/nagisa/prompts/$f" "$dst/$f"; done
}

ask_llm() {  # 交互填写大模型，结果放进全局变量 L_*
  echo "  1) DeepSeek"
  echo "  2) Gemini（OpenAI 兼容接口）"
  echo "  3) 其他 OpenAI 兼容接口（OpenRouter、本地模型……）"
  local p; p=$(ask "大模型服务商" "1")
  case $p in
    2) L_PROVIDER=openai; L_BASE="https://generativelanguage.googleapis.com/v1beta/openai"; L_MODEL=$(ask "模型名" "gemini-3.5-flash-lite") ;;
    3) L_PROVIDER=openai; L_BASE=$(ask "接口地址（到 /v1 为止）" ""); L_MODEL=$(ask "模型名" "") ;;
    *) L_PROVIDER=deepseek; L_BASE=""; L_MODEL=$(ask "模型名" "deepseek-flash") ;;
  esac
  L_KEY=$(ask_secret "API Key（输入时不显示）")
  [[ -n $L_KEY && -n $L_MODEL ]] || { err "模型名和 API Key 都不能为空"; return 1; }
}

ask_password() {
  local pw pw2 t
  for t in 1 2 3; do
    pw=$(ask_secret "网页登录密码（至少 12 位）")
    if [[ ${#pw} -lt 12 ]]; then warn "太短了"; continue; fi
    pw2=$(ask_secret "再输入一次")
    [[ $pw == "$pw2" ]] && { echo "$pw"; return 0; }
    warn "两次不一致"
  done
  return 1
}

ask_secret_path() {
  local cur="${1:-}" p
  echo "  安全入口 = 网址里的一段路径，只有知道它的人才能看到登录页。" >&2
  p=$(ask "安全入口（8–64 位字母数字 - _；回车随机生成）" "${cur:-随机}")
  [[ $p == 随机 ]] && p=$(rand 18)
  valid_path_seg "$p" || { err "格式不对：只能用字母、数字、- 和 _，8–64 位"; return 1; }
  echo "$p"
}

free_port() {
  local p=8780
  while ss -ltn 2>/dev/null | grep -q ":$p " || grep -qs "^WEB_PORT=$p$" "$INST_ROOT"/*/.env; do p=$((p + 1)); done
  echo $p
}

new_instance() {
  need_root; installed || { err "先在菜单里装好运行环境（1）"; return 1; }
  local name tpl cname cshort ctone mode tg="" allowed="" tz port host sp pw
  name=$(ask "实例名（英文小写，如 nagisa / ao）" "")
  [[ $name =~ ^[a-z0-9][a-z0-9_-]{0,30}$ ]] || { err "实例名只能用小写字母、数字、- 和 _"; return 1; }
  [[ -f $INST_ROOT/$name/.env ]] && { err "实例 $name 已存在，用「修改角色配置」改它"; return 1; }

  echo; echo "$(c 1 人格文件)：用仓库自带的模板（${!T_DIR[*]}），或者填你自己的人格文件目录（绝对路径）。"
  echo "  目录里至少要有 persona_v2_1.md；canon / relationship / agency / facts / summarize 缺的会用渚的模板补上。"
  tpl=$(ask "模板名或人格文件目录" "$([[ -n ${T_DIR[$name]:-} ]] && echo "$name" || echo nagisa)")
  local pdir
  pdir=$(resolve_prompts "$tpl") || return 1
  cname=$(ask "角色全名" "${T_NAME[$tpl]:-}")
  cshort=$(ask "角色简称（对话框里显示）" "${T_SHORT[$tpl]:-${cname:0:1}}")
  ctone=$(ask "口吻（日语形容，翻译时用）" "${T_TONE[$tpl]:-自然な}")

  echo; echo "$(c 1 聊天渠道)：网页一定会开；Telegram 和 QQ 可以都接、接一个或都不接，记忆共用。"
  if yesno "接 Telegram 机器人" n; then
    mode=telegram
    tg=$(ask_secret "Telegram bot token（@BotFather 给的）")
    [[ $tg =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || { err "token 格式不对"; return 1; }
    allowed=$(ask "允许聊天的 Telegram 用户 ID（@userinfobot 可查）")
    [[ $allowed =~ ^[0-9]+$ ]] || { err "用户 ID 应该是一串数字"; return 1; }
  else mode=web; fi
  local want_qq=0
  yesno "接 QQ（NapCat 挂一个小号当作角色本人，能主动找你）" n && want_qq=1
  echo; echo "$(c 1 主对话用的模型)"; ask_llm || return 1
  local m_p=$L_PROVIDER m_b=$L_BASE m_m=$L_MODEL m_k=$L_KEY aux_p="" aux_b="" aux_m="" aux_k=""
  if yesno "翻译 / 表情 / 情绪评分这些辅助调用，要单独用一个（更便宜的）服务商吗" n; then
    echo "$(c 1 辅助调用用的模型)"; ask_llm || return 1
    aux_p=$L_PROVIDER aux_b=$L_BASE aux_m=$L_MODEL aux_k=$L_KEY
  fi
  L_PROVIDER=$m_p L_BASE=$m_b L_MODEL=$m_m L_KEY=$m_k

  echo
  tz=$(ask "时区（角色按这个时间作息）" "$(timedatectl show -p Timezone --value 2>/dev/null || echo Asia/Taipei)")
  port=$(ask "网页端口" "$(free_port)")
  echo "  监听地址：127.0.0.1 = 只能本机访问（配合 nginx 反代，推荐）；0.0.0.0 = 直接对外开放"
  host=$(ask "监听地址" "127.0.0.1")
  sp=$(ask_secret_path) || return 1
  pw=$(ask_password) || { err "密码设置失败"; return 1; }

  local I=$INST_ROOT/$name
  mkdir -p "$I/data" "$I/assets"
  install_prompts "$pdir" "$I/prompts"
  echo "$mode" > "$I/mode"
  (umask 077; cat > "$I/.env" <<EOF
# $cname —— nagisa-agent 生成于 $(date '+%F %T')。可直接编辑，改完 nagisa-agent restart $name
TG_TOKEN=$tg
ALLOWED_USERS=$allowed
LLM_PROVIDER=$L_PROVIDER
LLM_BASE_URL=$L_BASE
LLM_MODEL=$L_MODEL
LLM_API_KEY=$L_KEY
LLM_AUX_PROVIDER=$aux_p
LLM_AUX_BASE_URL=$aux_b
LLM_AUX_MODEL=$aux_m
LLM_AUX_API_KEY=$aux_k
TIMEZONE=$tz
DATA_DIR=$I/data
PROMPTS_DIR=$I/prompts
CHAR_ID=$name
CHAR_NAME=$cname
CHAR_SHORT=$cshort
CHAR_TONE=$ctone
PROACTIVE_ENABLED=$([[ $mode == telegram ]] && echo on || echo off)
WEB_ENABLED=on
WEB_HOST=$host
WEB_PORT=$port
WEB_CHAT_ID=${allowed:-1}
WEB_ASSETS_DIR=$I/assets
WEB_COOKIE_SECURE=off
WEB_SECRET_PATH=$sp
WEB_PASSWORD_HASH=$(pw_hash "$pw")
WEB_SESSION_SECRET=$(rand 32)
TTS_WORKER_TOKEN=$(rand 24)
TTS_CHAR=$name
TTS_VERSION=$name-v1
EOF
  )
  unset pw L_KEY m_k aux_k tg
  chown -R "$SVC_USER:$SVC_USER" "$I"; chmod 600 "$I/.env"
  ok "实例 $name 已创建：$I"
  echo "  立绘 / 背景放进 $I/assets/（格式见 ASSETS.md），没有也能聊。"

  ((want_qq)) && { echo; qq_setup "$name"; chown "$SVC_USER:$SVC_USER" "$I/.env"; chmod 600 "$I/.env"; }
  if yesno "开机自动启动" y; then systemctl enable "$(svc "$name")" >/dev/null 2>&1 && ok "已设为开机自启"; fi
  if yesno "现在启动" y; then
    systemctl start "$(svc "$name")"; sleep 3
    [[ $(state "$name") == active ]] && ok "已启动" || warn "启动失败，看日志：nagisa-agent logs $name"
  fi
  echo "  本机地址：http://127.0.0.1:$port/$sp/"
  [[ $host == 127.0.0.1 ]] && echo "  要从外网访问，到菜单「配置 nginx 反代」。"
}

# ---------------------------------------------------------------- 3. 修改配置
napcat_local() {  # 在本机用 Docker 装 NapCat，并直接写好连回本实例的配置
  local n=$1 acct dir=/opt/napcat
  local mem_mb; mem_mb=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
  ((mem_mb < 1800)) && warn "这台机器只有 ${mem_mb}MB 内存，NapCat 加角色可能不够用"
  if ! command -v docker >/dev/null; then
    yesno "没有 Docker，现在安装（apt 的 docker.io）" y || return 1
    apt-get update -qq && apt-get install -y -qq docker.io >/dev/null && systemctl enable --now docker >/dev/null 2>&1 || { err "Docker 安装失败"; return 1; }
  fi
  acct=$(ask "小号 QQ 号（给角色用的那个）" "")
  [[ $acct =~ ^[0-9]{5,12}$ ]] || { err "QQ 号格式不对"; return 1; }
  mkdir -p "$dir/config" "$dir/qq"
  local f=$dir/config/onebot11_$acct.json
  [[ -f $f ]] && cp "$f" "$f.bak-$(date +%Y%m%d-%H%M%S)"
  URL="ws://127.0.0.1:$(env_get "$n" WEB_PORT)/$(env_get "$n" WEB_SECRET_PATH)/onebot" TOK="$(env_get "$n" QQ_ONEBOT_TOKEN)" \
  python3 - "$f" <<'EOF'
import json, os, sys
p = sys.argv[1]
c = json.load(open(p)) if os.path.exists(p) else {}
net = c.setdefault("network", {})
for k in ("httpServers", "httpSseServers", "httpClients", "websocketServers", "plugins"):
    net.setdefault(k, [])
cl = [x for x in net.get("websocketClients", []) if x.get("name") != "nagisa-agent"]
cl.append({"enable": True, "name": "nagisa-agent", "url": os.environ["URL"], "messagePostFormat": "array",
           "reportSelfMessage": False, "reconnectInterval": 5000, "token": os.environ["TOK"],
           "debug": False, "heartInterval": 30000})
net["websocketClients"] = cl
c.setdefault("musicSignUrl", ""); c.setdefault("enableLocalFile2Url", False); c.setdefault("parseMultMsg", False)
json.dump(c, open(p, "w"), ensure_ascii=False, indent=2)
EOF
  chmod 600 "$f"
  if docker ps -a --format '{{.Names}}' | grep -qx napcat; then
    yesno "已经有一个叫 napcat 的容器，重启它让新配置生效" y && docker restart napcat >/dev/null
  else
    say "拉取并启动 NapCat（第一次要下载几百 MB）"
    docker run -d --init --name napcat --restart=always --network host -e ACCOUNT="$acct" -e NAPCAT_QUICK_ACCOUNT="$acct" \
      -e NAPCAT_UID="$(id -u "$SVC_USER" 2>/dev/null || echo 0)" -e NAPCAT_GID="$(id -g "$SVC_USER" 2>/dev/null || echo 0)" \
      -v "$dir/config:/app/napcat/config" -v "$dir/qq:/app/.config/QQ" mlikiowa/napcat-docker:latest >/dev/null \
      || { err "NapCat 启动失败"; return 1; }
  fi
  ok "NapCat 已启动（容器名 napcat，用的是 host 网络，直接连本机 127.0.0.1）"
  echo "  现在用小号的手机 QQ 扫码登录：docker logs -f napcat（二维码在日志里，扫完 Ctrl+C）"
  echo "  WebUI 也在本机 6099 端口：ssh -L 6099:127.0.0.1:6099 后浏览器打开 http://127.0.0.1:6099/webui"
  warn "如果这台机器的 6099 端口对外开放，请在防火墙里挡掉，或者在 WebUI 里改成只监听 127.0.0.1"
}

qq_setup() {  # QQ 私聊：NapCat（OneBot v11）用反向 WebSocket 连到本实例
  local n=$1 users tok dom
  echo "  QQ 接入用 NapCat：它登录一个 QQ 号当作角色本人，再连到这里。能主动发消息，看起来就像真人好友。"
  echo "  $(c 33 注意)：个人号挂协议端不符合腾讯用户协议，可能被风控或封号，请用不重要的小号。"
  echo "  NapCat 本身要 300–500MB 内存，小内存机器建议装在另一台上，它会主动连过来，不需要开端口。"
  users=$(ask "允许和她聊天的 QQ 号（你自己的大号；多个用逗号；留空 = 关闭 QQ）" "$(env_get "$n" QQ_ALLOWED_USERS)")
  if [[ -z $users ]]; then set_env "$n" QQ_ONEBOT_TOKEN ""; set_env "$n" QQ_ALLOWED_USERS ""; ok "已关闭 QQ"; return 0; fi
  [[ $users =~ ^[0-9]+(,[0-9]+)*$ ]] || { err "QQ 号格式不对"; return 1; }
  set_env "$n" QQ_ALLOWED_USERS "$users"
  tok=$(env_get "$n" QQ_ONEBOT_TOKEN); [[ -n $tok ]] || { tok=$(rand 24); set_env "$n" QQ_ONEBOT_TOKEN "$tok"; }
  echo "  主动消息发到哪边：both = 两边都发；auto = 只发你最近说话的那边；qq；telegram"
  set_env "$n" PROACTIVE_CHANNEL "$(ask "主动消息" "$(env_get "$n" PROACTIVE_CHANNEL | sed 's/^$/both/')")"
  if yesno "每轮回复后再发一条语音（需要语音 worker 在线）" n; then set_env "$n" QQ_VOICE on; else set_env "$n" QQ_VOICE off; fi
  echo
  echo "  NapCat 装在哪：1) 就装在这台机器（Docker，脚本自动配好连接）  2) 装在别的机器（显示步骤）"
  if [[ $(ask "选择" "2") == 1 ]]; then
    napcat_local "$n" || return 1
  else
    local dom url; dom=$(cat "$INST_ROOT/$n/nginx_domain" 2>/dev/null)
    if [[ -n $dom ]]; then url="wss://$dom/$(env_get "$n" WEB_SECRET_PATH)/onebot"
    else url="ws://<这台机器的地址>:$(env_get "$n" WEB_PORT)/$(env_get "$n" WEB_SECRET_PATH)/onebot"; fi
    cat <<EOF

  ── 在装 NapCat 的机器上 ──────────────────────────────────
  1) 用这个脚本的菜单 2 → 接 QQ → 选 1 装在本机（推荐），或手动：
     docker run -d --init --name napcat --restart=always \\
       -e ACCOUNT=<小号QQ号> -e NAPCAT_QUICK_ACCOUNT=<小号QQ号> \\
       -e NAPCAT_UID=1000 -e NAPCAT_GID=1000 \\
       -p 127.0.0.1:6099:6099 -v /opt/napcat/config:/app/napcat/config \\
       -v /opt/napcat/qq:/app/.config/QQ mlikiowa/napcat-docker:latest
  2) 扫码登录：docker logs napcat 里有二维码
  3) WebUI（ssh -L 6099:127.0.0.1:6099 后打开 http://127.0.0.1:6099/webui）
     →「网络配置」→ 新建「WebSocket 客户端」：
       URL：   $url
       Token： $(env_get "$n" QQ_ONEBOT_TOKEN)
       消息格式：array　　上报自身消息：关
  4) 用你的大号加小号为好友，然后私聊它。
  ───────────────────────────────────────────────────────
EOF
    [[ -z $dom ]] && warn "还没配 nginx 反代：建议先做菜单 5，用 wss:// 走 HTTPS"
  fi
  [[ $(cat "$INST_ROOT/$n/mode" 2>/dev/null) == telegram ]] || warn "这个角色没接 Telegram：QQ 能正常聊天，但主动消息要接了 Telegram 并在那边发 /proactive on 才会有"
  ok "QQ 配置已保存，重启后生效"
}

edit_instance() {
  need_root; local n; n=$(pick_instance) || return 1
  while :; do
    echo
    echo "$(c 1 "修改 $n（$(env_get "$n" CHAR_NAME)）")  状态：$(state "$n")  自启：$(enabled "$n")"
    echo "  1) 大模型（当前 $(env_get "$n" LLM_PROVIDER) / $(env_get "$n" LLM_MODEL)）"
    echo "  2) 安全入口（当前 /$(env_get "$n" WEB_SECRET_PATH)/）"
    echo "  3) 网页密码"
    echo "  4) 端口 / 监听地址（当前 $(env_get "$n" WEB_HOST):$(env_get "$n" WEB_PORT)）"
    echo "  5) 运行方式（当前 $(cat "$INST_ROOT/$n/mode")）"
    echo "  6) 角色名 / 口吻 / 时区"
    echo "  7) 所有设备强制下线"
    echo "  8) 用编辑器直接改 .env"
    echo "  9) QQ 私聊（NapCat，当前 $([[ -n $(env_get "$n" QQ_ONEBOT_TOKEN) ]] && echo 已开启 || echo 未开启)）"
    echo " 10) 换人格文件目录（当前目录会先备份）"
    echo "  0) 返回（改过的项会自动重启实例）"
    local ch changed=0 relink=0; ch=$(ask "选择" "0")
    case $ch in
      1) ask_llm && { set_env "$n" LLM_PROVIDER "$L_PROVIDER"; set_env "$n" LLM_BASE_URL "$L_BASE"; set_env "$n" LLM_MODEL "$L_MODEL"; set_env "$n" LLM_API_KEY "$L_KEY"; unset L_KEY; changed=1; } ;;
      2) local sp; sp=$(ask_secret_path "$(env_get "$n" WEB_SECRET_PATH)") && { set_env "$n" WEB_SECRET_PATH "$sp"; changed=1; relink=1
           warn "入口改了：装在别的电脑上的语音 worker，配置里的地址也要改"; } ;;
      3) local pw; pw=$(ask_password) && { set_env "$n" WEB_PASSWORD_HASH "$(pw_hash "$pw")"; set_env "$n" WEB_SESSION_SECRET "$(rand 32)"; unset pw; changed=1; ok "密码已改，所有设备需要重新登录"; } ;;
      4) set_env "$n" WEB_PORT "$(ask "端口" "$(env_get "$n" WEB_PORT)")"; set_env "$n" WEB_HOST "$(ask "监听地址" "$(env_get "$n" WEB_HOST)")"; changed=1; relink=1 ;;
      5) if [[ $(ask "1) 只开网页  2) Telegram + 网页" "1") == 2 ]]; then
           [[ -n $(env_get "$n" TG_TOKEN) ]] || set_env "$n" TG_TOKEN "$(ask_secret "Telegram bot token")"
           [[ -n $(env_get "$n" ALLOWED_USERS) ]] || set_env "$n" ALLOWED_USERS "$(ask "允许聊天的 Telegram 用户 ID")"
           echo telegram > "$INST_ROOT/$n/mode"
         else echo web > "$INST_ROOT/$n/mode"; fi; changed=1 ;;
      6) set_env "$n" CHAR_NAME "$(ask "角色全名" "$(env_get "$n" CHAR_NAME)")"
         set_env "$n" CHAR_SHORT "$(ask "简称" "$(env_get "$n" CHAR_SHORT)")"
         set_env "$n" CHAR_TONE "$(ask "口吻" "$(env_get "$n" CHAR_TONE)")"
         set_env "$n" TIMEZONE "$(ask "时区" "$(env_get "$n" TIMEZONE)")"; changed=1 ;;
      7) set_env "$n" WEB_SESSION_SECRET "$(rand 32)"; changed=1; ok "已生效（重启后）" ;;
      8) ${EDITOR:-$(command -v nano || echo vi)} "$INST_ROOT/$n/.env"; changed=1 ;;
      9) qq_setup "$n" && changed=1 ;;
      10) local pd; pd=$(resolve_prompts "$(ask "模板名或人格文件目录" "")") && {
            local bk="$INST_ROOT/$n/prompts.bak-$(date +%Y%m%d-%H%M%S)"; mv "$INST_ROOT/$n/prompts" "$bk"
            install_prompts "$pd" "$INST_ROOT/$n/prompts"; chown -R "$SVC_USER:$SVC_USER" "$INST_ROOT/$n/prompts"
            ok "已换成 $pd（旧的在 $bk）"; changed=1; } ;;
      *) break ;;
    esac
    chown "$SVC_USER:$SVC_USER" "$INST_ROOT/$n/.env" "$INST_ROOT/$n/mode"; chmod 600 "$INST_ROOT/$n/.env"
    if ((changed)) && [[ $(state "$n") == active ]]; then systemctl restart "$(svc "$n")" && ok "已重启 $n"; fi
    ((relink)) && refresh_links "$n"
  done
}

# ---------------------------------------------------------------- 4. 语音
tts_models() { cat "$TTS_DIR/models.json" 2>/dev/null || echo '{}'; }

write_worker_config() {  # 根据本机实例和已登记的模型生成 worker_config.json
  local threads; threads=$(python3 -c "import json;print(json.load(open('$TTS_DIR/worker_config.json')).get('threads',0))" 2>/dev/null || echo 0)
  BASE="$BASE" INST_ROOT="$INST_ROOT" THREADS="$threads" python3 - "$TTS_DIR" <<'EOF'
import json, os, sys
from pathlib import Path
tts = Path(sys.argv[1]); root = Path(os.environ["INST_ROOT"])
models = json.loads((tts / "models.json").read_text()) if (tts / "models.json").exists() else {}
servers = []
for d in sorted(root.iterdir()):
    env = d / ".env"
    if not env.is_file():
        continue
    kv = dict(l.split("=", 1) for l in env.read_text(encoding="utf-8").splitlines() if "=" in l and not l.startswith("#"))
    if kv.get("TTS_CHAR") in models:
        servers.append({"name": d.name, "server": f"http://127.0.0.1:{kv['WEB_PORT']}/{kv['WEB_SECRET_PATH']}",
                        "token": kv["TTS_WORKER_TOKEN"]})
cfg = {"servers": servers, "device": "cpu", "threads": int(os.environ.get("THREADS") or 0),
       "params": {"noise": 0.4, "noise_w": 0.6, "sdp_ratio": 0.2}, "models": models}
p = tts / "worker_config.json"
p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2)); os.chmod(p, 0o600)
print(len(servers))
EOF
}

voice_menu() {
  need_root; installed || { err "先装好运行环境（1）"; return 1; }
  echo
  echo "语音用 Style-Bert-VITS2。worker 可以装在这台服务器上（需要约 3GB 内存、4GB 磁盘，CPU 合成较慢），"
  echo "也可以装在家里的电脑上：worker 会主动连服务器领任务，不需要公网 IP。"
  echo "  1) 在这台服务器上装 worker / 给某个角色登记声音模型"
  echo "  2) worker 装在别的电脑：显示它需要的配置"
  echo "  3) worker 开机自启 开/关（当前 $(systemctl is-enabled nagisa-tts 2>/dev/null || echo 未安装)）"
  echo "  4) 查看 worker 日志"
  echo "  0) 返回"
  case $(ask "选择" "0") in
    1) voice_local ;;
    2) local n; n=$(pick_instance) || return 1
       echo; echo "在那台电脑的 worker_config.json 的 \"servers\" 里加一项（域名换成你反代后的地址）："
       echo "  {\"name\": \"$n\", \"server\": \"https://<你的域名>/$(env_get "$n" WEB_SECRET_PATH)\", \"token\": \"$(env_get "$n" TTS_WORKER_TOKEN)\"}"
       echo "并在 \"models\" 里加键 \"$(env_get "$n" TTS_CHAR)\"，指向模型文件。token 等同于密码，别外传。" ;;
    3) if [[ $(systemctl is-enabled nagisa-tts 2>/dev/null) == enabled ]]; then systemctl disable nagisa-tts >/dev/null 2>&1 && ok "已关闭自启"
       else systemctl enable nagisa-tts >/dev/null 2>&1 && ok "已开启自启"; fi ;;
    4) journalctl -u nagisa-tts -n 60 --no-pager ;;
  esac
}

voice_local() {
  local SB=$TTS_DIR/sbv2
  if [[ ! -x $SB/bin/python ]] || ! "$SB/bin/python" -c 'import style_bert_vits2' 2>/dev/null; then
    yesno "这台机器还没有 SBV2 环境，现在安装（下载约 1GB，首次合成还会下载约 1.3GB 的 BERT）" y || return 0
    python3 -m venv "$SB" || return 1
    say "安装 torch（CPU 版）和 style-bert-vits2，需要几分钟"
    "$SB/bin/pip" install -q --upgrade pip >/dev/null
    "$SB/bin/pip" install -q "torch<2.16" --index-url https://download.pytorch.org/whl/cpu || { err "torch 安装失败"; return 1; }
    "$SB/bin/pip" install -q "style-bert-vits2==2.5.0" "torch<2.16" soundfile "transformers<5" "numpy<2" || { err "style-bert-vits2 安装失败"; return 1; }
    ok "SBV2 环境就绪"
  fi
  local n; n=$(pick_instance) || return 1
  local ch; ch=$(env_get "$n" TTS_CHAR)
  echo; echo "给 $n 登记声音模型（三个文件，都在 SBV2 训练输出的目录里）："
  local m cf sv
  m=$(ask "模型文件 .safetensors 的完整路径" "")
  [[ -f $m ]] || { err "找不到：$m"; return 1; }
  local d; d=$(dirname "$m")
  cf=$(ask "config.json" "$d/config.json"); [[ -f $cf ]] || { err "找不到：$cf"; return 1; }
  sv=$(ask "style_vectors.npy" "$d/style_vectors.npy"); [[ -f $sv ]] || { err "找不到：$sv"; return 1; }
  python3 - "$cf" <<'EOF' || warn "读不出 config.json 里的风格列表（不影响使用）"
import json, sys
s = json.load(open(sys.argv[1])).get("data", {}).get("style2id", {})
print("  这个模型的语气风格：", " / ".join(s) or "（只有 Neutral）")
EOF
  CH="$ch" M="$m" CF="$cf" SV="$sv" python3 - "$TTS_DIR/models.json" <<'EOF'
import json, os, sys
p = sys.argv[1]
d = json.load(open(p)) if os.path.exists(p) else {}
d[os.environ["CH"]] = {"model": os.environ["M"], "config": os.environ["CF"], "style_vectors": os.environ["SV"]}
json.dump(d, open(p, "w"), ensure_ascii=False, indent=2)
EOF
  local th; th=$(ask "合成用几个 CPU 线程（0 = 全部）" "0")
  write_worker_config >/dev/null
  python3 -c "import json;p='$TTS_DIR/worker_config.json';c=json.load(open(p));c['threads']=int('$th' or 0);json.dump(c,open(p,'w'),ensure_ascii=False,indent=2)"
  chown -R "$SVC_USER:$SVC_USER" "$TTS_DIR"
  # 模型文件要让服务用户读得到
  sudo -u "$SVC_USER" test -r "$m" || warn "服务用户 $SVC_USER 读不了 $m，请把模型放到它能读的位置（比如 $TTS_DIR/models/）"
  cat > /etc/systemd/system/nagisa-tts.service <<EOF
[Unit]
Description=nagisa-agent TTS worker (Style-Bert-VITS2)
After=network-online.target

[Service]
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$TTS_DIR
Environment=HF_HOME=$TTS_DIR/hf
ExecStart=$SB/bin/python -E $APP/tts_worker.py $TTS_DIR/worker_config.json
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  yesno "worker 开机自启" y && systemctl enable nagisa-tts >/dev/null 2>&1
  systemctl restart nagisa-tts
  ok "worker 已启动。第一次要下载 BERT 并加载模型，一两分钟后网页上的语音按钮才会亮"
  echo "  看进度：nagisa-agent（菜单 4 → 4）或 journalctl -u nagisa-tts -f"
}

# ---------------------------------------------------------------- 5. nginx
nginx_snippet() {  # 同一域名下所有实例的 location 写进一个片段；server 块只 include 它，certbot 改 server 块也不会被覆盖
  local dom=$1 snip=/etc/nginx/snippets/nagisa-agent-$1.conf x; mkdir -p /etc/nginx/snippets
  {
    echo "# 由 nagisa-agent 生成，会被覆盖；域名 $dom"
    for x in $(instances); do
      [[ $(cat "$INST_ROOT/$x/nginx_domain" 2>/dev/null) == "$dom" ]] || continue
      cat <<EOF
location /$(env_get "$x" WEB_SECRET_PATH)/ {
    proxy_pass http://127.0.0.1:$(env_get "$x" WEB_PORT);
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    client_max_body_size 12m;
    proxy_read_timeout 120s;
    proxy_buffering off;
}
location = /$(env_get "$x" WEB_SECRET_PATH)/onebot {
    proxy_pass http://127.0.0.1:$(env_get "$x" WEB_PORT);
    proxy_http_version 1.1;
    proxy_set_header Upgrade \$http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host \$host;
    proxy_read_timeout 3600s;
}
EOF
    done
  } > "$snip"
}

refresh_links() {  # 入口或端口变了：重新生成 nginx 片段和本机语音配置
  local n=$1 dom
  dom=$(cat "$INST_ROOT/$n/nginx_domain" 2>/dev/null)
  if [[ -n $dom ]] && command -v nginx >/dev/null; then
    nginx_snippet "$dom" && nginx -t 2>/dev/null && systemctl reload nginx && ok "nginx 已同步"
  fi
  if [[ -f $TTS_DIR/models.json ]]; then
    write_worker_config >/dev/null && chown "$SVC_USER:$SVC_USER" "$TTS_DIR/worker_config.json"
    [[ $(systemctl is-active nagisa-tts 2>/dev/null) == active ]] && systemctl restart nagisa-tts && ok "本机语音 worker 已同步"
  fi
}

nginx_menu() {
  need_root
  local n; n=$(pick_instance) || return 1
  local sp port; sp=$(env_get "$n" WEB_SECRET_PATH); port=$(env_get "$n" WEB_PORT)
  if ! command -v nginx >/dev/null; then
    yesno "没有检测到 nginx，现在安装" y || return 0
    apt-get update -qq && apt-get install -y -qq nginx >/dev/null || { err "安装失败"; return 1; }
  fi
  local dom; dom=$(ask "域名（例如 chat.example.com）" "$(cat "$INST_ROOT/$n/nginx_domain" 2>/dev/null)")
  [[ $dom =~ ^[A-Za-z0-9.-]+$ ]] || { err "域名格式不对"; return 1; }
  echo "$dom" > "$INST_ROOT/$n/nginx_domain"

  local snip=/etc/nginx/snippets/nagisa-agent-$dom.conf
  nginx_snippet "$dom"
  ok "已写入 $snip"

  local site=/etc/nginx/conf.d/nagisa-agent-$dom.conf
  echo
  echo "  1) 新建一个站点（这个域名还没在 nginx 里配置过）"
  echo "  2) 加进已有站点（你自己在已有的 server 块里加一行 include）"
  if [[ $(ask "选择" "$([[ -f $site ]] && echo 1 || echo 1)") == 2 ]]; then
    echo; echo "在 $dom 的 server { } 里加上这一行，然后 nginx -t && systemctl reload nginx："
    echo "    include $snip;"
  elif [[ ! -f $site ]]; then
    mkdir -p /etc/nginx/conf.d
    cat > "$site" <<EOF
# 由 nagisa-agent 创建。certbot 申请证书后会改这个文件，之后脚本不会再覆盖它
server {
    listen 80;
    listen [::]:80;
    server_name $dom;
    location / { return 404; }
    include $snip;
}
EOF
    ok "已创建站点 $site"
  fi
  if nginx -t 2>/dev/null; then systemctl reload nginx && ok "nginx 已重载"; else err "nginx 配置检查没通过："; nginx -t; return 1; fi

  echo
  echo "HTTPS：前面套了 Cloudflare 橙云的话，Cloudflare 已经提供 HTTPS，这里可以不申请证书。"
  if yesno "用 Let's Encrypt（certbot）给 $dom 申请证书" n; then
    command -v certbot >/dev/null || apt-get install -y -qq certbot python3-certbot-nginx >/dev/null
    certbot --nginx -d "$dom" --redirect || warn "证书申请失败：确认域名已解析到本机、80 端口能从外网访问"
  fi
  if yesno "访问时用的是 https 吗（决定登录 cookie 是否只走加密连接）" y; then set_env "$n" WEB_COOKIE_SECURE on; else set_env "$n" WEB_COOKIE_SECURE off; fi
  set_env "$n" WEB_PUBLIC_URL "$( [[ $(env_get "$n" WEB_COOKIE_SECURE) == on ]] && echo https || echo http )://$dom"
  [[ $(state "$n") == active ]] && systemctl restart "$(svc "$n")"
  echo; echo "  访问地址：$( [[ $(env_get "$n" WEB_COOKIE_SECURE) == on ]] && echo https || echo http )://$dom/$sp/"
}

# ---------------------------------------------------------------- 6. 运行与维护
autostart_menu() {
  need_root; local n; n=$(pick_instance) || return 1
  if [[ $(enabled "$n") == enabled ]]; then
    yesno "$n 现在会开机自启，要关掉吗" n && systemctl disable "$(svc "$n")" >/dev/null 2>&1 && ok "已关闭"
  else
    yesno "$n 现在不会开机自启，要打开吗" y && systemctl enable "$(svc "$n")" >/dev/null 2>&1 && ok "已打开"
  fi
}

list_instances() {
  local n
  printf '%-12s %-9s %-9s %-6s %-9s %s\n' 实例 状态 自启 端口 方式 角色
  for n in $(instances); do
    printf '%-12s %-9s %-9s %-6s %-9s %s\n' "$n" "$(state "$n")" "$(enabled "$n")" "$(env_get "$n" WEB_PORT)" \
      "$(cat "$INST_ROOT/$n/mode" 2>/dev/null)" "$(env_get "$n" CHAR_NAME)"
  done
  [[ -f /etc/systemd/system/nagisa-tts.service ]] && echo "语音 worker：$(systemctl is-active nagisa-tts 2>/dev/null)"
}

show_status() {  # 每个角色的网站 / 语音 / Telegram / QQ 实际状态（问正在运行的程序，和 Telegram 的 /status 同一份检查）
  local n rc=0 r pre=()
  (($#)) || { err "还没有任何角色"; return 1; }
  [[ -r $INST_ROOT/$1/.env ]] || { err "读不到配置，请用 sudo"; return 1; }
  [[ $EUID -eq 0 ]] && pre=(sudo -u "$SVC_USER")
  for n in "$@"; do
    echo "$(c 1 "$n")  $(env_get "$n" CHAR_NAME)"
    if [[ $(state "$n") != active ]]; then echo "  🔴 主程序没有运行（$(state "$n")），启动：nagisa-agent start $n"; rc=1
    else
      (cd "$INST_ROOT/$n" && "${pre[@]}" env NAGISA_HOME="$INST_ROOT/$n" PYTHONPATH="$APP" PYTHONDONTWRITEBYTECODE=1 \
        "$VENV/bin/python" -m nagisa.status) | sed 's/^/  /'
      r=${PIPESTATUS[0]}; ((r)) && rc=1
    fi
  done
  [[ -f /etc/systemd/system/nagisa-tts.service ]] && echo "本机语音 worker 服务：$(systemctl is-active nagisa-tts 2>/dev/null)"
  command -v docker >/dev/null && r=$(docker inspect -f '{{.State.Status}}' napcat 2>/dev/null) && echo "本机 NapCat 容器：$r"
  return $rc
}

backup_instance() {
  need_root; mkdir -p "$BK"; chmod 700 "$BK"
  local n d ts tmp
  for n in "$@"; do
    d=$INST_ROOT/$n; ts=$(date +%Y%m%d-%H%M%S); tmp=$(mktemp -d)
    [[ -f $d/data/nagisa.db ]] && "$VENV/bin/python" -c 'import sqlite3, sys; s = sqlite3.connect(sys.argv[1]); t = sqlite3.connect(sys.argv[2]); s.backup(t); t.close()' "$d/data/nagisa.db" "$tmp/nagisa.db"
    cp "$d/.env" "$d/mode" "$tmp/" 2>/dev/null; cp -r "$d/prompts" "$tmp/" 2>/dev/null
    tar -czf "$BK/$n-$ts.tar.gz" -C "$tmp" .; rm -rf "$tmp"; chmod 600 "$BK/$n-$ts.tar.gz"
    ok "$n → $BK/$n-$ts.tar.gz"
  done
}

update_app() {
  need_root; local src=${1:-${SOURCE:-}}
  [[ -n $src && -f $src/nagisa/core.py ]] || src=$(ask "仓库目录" "$SRC_DEFAULT")
  [[ -f $src/nagisa/core.py ]] || { err "找不到 $src/nagisa/core.py"; return 1; }
  if [[ -d $src/.git ]]; then say "git pull"; git -C "$src" pull --ff-only || { err "git pull 失败"; return 1; }; fi
  mkdir -p "$BK"; local ts; ts=$(date +%Y%m%d-%H%M%S)
  tar -czf "$BK/app-$ts.tar.gz" -C "$BASE" app && ok "旧程序已备份：$BK/app-$ts.tar.gz"
  rsync -a --delete --exclude '__pycache__' "$src/nagisa" "$src/characters" "$src/requirements.txt" "$src/tts_worker.py" "$APP/"
  install -m 755 "$src/nagisa.sh" "$BASE/nagisa.sh"
  "$VENV/bin/pip" install -q -r "$APP/requirements.txt"
  "$VENV/bin/python" -m compileall -q "$APP/nagisa" >/dev/null || { err "新代码编译失败，旧程序在 $BK/app-$ts.tar.gz"; return 1; }
  local n; for n in $(instances); do [[ $(state "$n") == active ]] && systemctl restart "$(svc "$n")" && ok "重启 $n"; done
  [[ $(systemctl is-active nagisa-tts 2>/dev/null) == active ]] && systemctl restart nagisa-tts && ok "重启语音 worker"
  echo "  角色 prompt 是各实例自己的副本（instances/<名字>/prompts），更新不会覆盖。"
}

remove_instance() {
  need_root; local n; n=$(pick_instance) || return 1
  local c; c=$(ask "停用并移走 $n？数据会移到 $BK，不直接删除。输入实例名确认" "")
  [[ $c == "$n" ]] || { warn "已取消"; return 0; }
  systemctl disable --now "$(svc "$n")" >/dev/null 2>&1
  mkdir -p "$BK"; mv "$INST_ROOT/$n" "$BK/removed-$n-$(date +%Y%m%d-%H%M%S)"
  ok "已移走。nginx 片段和语音配置里的这一项，到对应菜单重新生成一次即可清掉"
}

ops_menu() {
  local n
  echo "  4) 看日志  5) 实时日志  6) 网页地址  7) 后台命令（nagisa.admin）  0) 返回"
  local ch; ch=$(ask "选择" "0"); [[ $ch == 0 ]] && return 0
  n=$(pick_instance) || return 1
  case $ch in
    1) need_root; systemctl start "$(svc "$n")"; sleep 2; echo "$n：$(state "$n")" ;;
    2) need_root; systemctl stop "$(svc "$n")"; echo "$n：$(state "$n")" ;;
    3) need_root; systemctl restart "$(svc "$n")"; sleep 2; echo "$n：$(state "$n")" ;;
    4) journalctl -u "$(svc "$n")" -n 80 --no-pager ;;
    5) echo "Ctrl+C 退出"; journalctl -u "$(svc "$n")" -f -n 30 ;;
    6) echo "本机：http://127.0.0.1:$(env_get "$n" WEB_PORT)/$(env_get "$n" WEB_SECRET_PATH)/"
       [[ -f $INST_ROOT/$n/nginx_domain ]] && echo "外网：https://$(cat "$INST_ROOT/$n/nginx_domain")/$(env_get "$n" WEB_SECRET_PATH)/" ;;
    7) local a; a=$(ask "命令（list / backup / exclude 41-44 / daily 3 …）" "list")
       (cd "$INST_ROOT/$n" && sudo -u "$SVC_USER" env NAGISA_HOME="$INST_ROOT/$n" PYTHONPATH="$APP" NAGISA_WEBONLY=1 "$VENV/bin/python" -m nagisa.admin $a) ;;
  esac
}

# ---------------------------------------------------------------- 菜单
ctl() {  # 启动 / 停止 / 重启：选一个角色或全部，语音 worker 和 NapCat 一起列出来
  need_root; local act=$1 list=() i=1 x
  mapfile -t list < <(instances)
  [[ -f /etc/systemd/system/nagisa-tts.service ]] && list+=("[语音 worker]")
  command -v docker >/dev/null && docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx napcat && list+=("[NapCat]")
  ((${#list[@]})) || { err "还没有任何角色"; return 1; }
  for x in "${list[@]}"; do printf '  %d) %s\n' $i "$x"; i=$((i + 1)); done
  echo "  a) 全部"
  local ch; ch=$(ask "选择" "a")
  local pick=()
  if [[ $ch == a ]]; then pick=("${list[@]}"); else pick=("${list[$((ch - 1))]:-}"); fi
  for x in "${pick[@]}"; do
    case $x in
      "") err "没有这个选项" ;;
      "[语音 worker]") systemctl "$act" nagisa-tts; echo "  语音 worker：$(systemctl is-active nagisa-tts 2>/dev/null)" ;;
      "[NapCat]") docker "$act" napcat >/dev/null && echo "  NapCat：$(docker inspect -f '{{.State.Status}}' napcat 2>/dev/null)" ;;
      *) systemctl "$act" "$(svc "$x")"; sleep 1; echo "  $x：$(state "$x")" ;;
    esac
  done
}

uninstall_all() {
  need_root
  echo "$(c 1 完全卸载)：停止并删除所有角色服务、语音 worker、程序和 Python 环境。"
  echo "  聊天记录、配置、人格文件会先整体备份到 $BK，不会直接删除。"
  local c; c=$(ask "确认请输入 UNINSTALL" "")
  [[ $c == UNINSTALL ]] || { warn "已取消"; return 0; }
  local x
  for x in $(instances); do systemctl disable --now "$(svc "$x")" >/dev/null 2>&1; done
  systemctl disable --now nagisa-tts >/dev/null 2>&1
  mkdir -p "$BK"; chmod 700 "$BK"
  local ts; ts=$(date +%Y%m%d-%H%M%S)
  if [[ -d $INST_ROOT ]]; then tar -czf "$BK/all-instances-$ts.tar.gz" -C "$BASE" instances && chmod 600 "$BK/all-instances-$ts.tar.gz" && ok "数据已备份：$BK/all-instances-$ts.tar.gz"; fi
  rm -f /etc/systemd/system/nagisa-agent@.service /etc/systemd/system/nagisa-tts.service /usr/local/bin/nagisa-agent
  systemctl daemon-reload
  if ls /etc/nginx/snippets/nagisa-agent-*.conf >/dev/null 2>&1 && yesno "删除 nginx 里由本脚本生成的配置" y; then
    rm -f /etc/nginx/snippets/nagisa-agent-*.conf /etc/nginx/conf.d/nagisa-agent-*.conf
    nginx -t 2>/dev/null && systemctl reload nginx && ok "nginx 配置已删除"
  fi
  if command -v docker >/dev/null && docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx napcat; then
    yesno "同时删除 NapCat 容器（登录状态在 /opt/napcat，保留）" n && docker rm -f napcat >/dev/null && ok "NapCat 容器已删除"
  fi
  rm -rf "$BASE"; rm -f "$CONF"
  ok "已卸载。系统用户 $SVC_USER 保留（userdel $SVC_USER 可删除）"
  exit 0
}

menu() {
  while :; do
    clear 2>/dev/null || true
    echo "$(c '1;35' '  nagisa-agent')  $(c 2 "安装目录 $BASE")"
    if installed; then echo "  运行环境：$(c 32 已安装)"; else echo "  运行环境：$(c 33 未安装)"; fi
    if installed && [[ -n $(instances) ]]; then echo; list_instances | sed 's/^/  /'; fi
    echo
    echo "  $(c 1 部署)"
    echo "   1) 安装 / 重装运行环境"
    echo "   2) 新建角色（人格文件目录、Telegram、QQ、模型、安全入口……）"
    echo "   3) 修改角色配置"
    echo "   4) 语音（Style-Bert-VITS2 worker、声音模型路径）"
    echo "   5) nginx 反代 / HTTPS"
    echo "  $(c 1 运行)"
    echo "   6) 启动      7) 停止      8) 重启"
    echo "   9) 日志 / 网页地址 / 后台命令"
    echo "  10) 开机自启 开/关        15) 查看状态（网站、语音、Telegram、QQ）"
    echo "  $(c 1 维护)"
    echo "  11) 备份    12) 更新程序    13) 移除一个角色    14) 完全卸载"
    echo "   0) 退出"
    echo
    case $(ask "选择" "0") in
      1) install_env; pause ;;
      2) new_instance; pause ;;
      3) edit_instance ;;
      4) voice_menu; pause ;;
      5) nginx_menu; pause ;;
      6) ctl start; pause ;;
      7) ctl stop; pause ;;
      8) ctl restart; pause ;;
      9) ops_menu; pause ;;
      10) autostart_menu; pause ;;
      11) local n; n=$(pick_instance) && backup_instance "$n"; pause ;;
      12) update_app; pause ;;
      13) remove_instance; pause ;;
      14) uninstall_all; pause ;;
      15) show_status $(instances); pause ;;
      0|q|"") exit 0 ;;
    esac
  done
}

# ---------------------------------------------------------------- 命令行模式
target() { if [[ ${1:-} == all ]]; then instances; else [[ -f $INST_ROOT/${1:-}/.env ]] || die "没有实例：${1:-}（nagisa-agent list）"; echo "$1"; fi; }
case ${1:-menu} in
  menu) menu ;;
  list|ls) list_instances ;;
  start|stop|restart) need_root; for x in $(target "${2:-}"); do systemctl "$1" "$(svc "$x")"; echo "$x：$(state "$x")"; done ;;
  status) t=$(target "${2:-all}") || exit 1; show_status $t ;;
  logs) target "${2:-}" >/dev/null; [[ ${3:-} == -f ]] && journalctl -u "$(svc "$2")" -f -n 50 || journalctl -u "$(svc "$2")" -n 80 --no-pager ;;
  backup) backup_instance $(target "${2:-all}") ;;
  update) update_app "${2:-}" ;;
  install) install_env ;;
  new) new_instance ;;
  uninstall) uninstall_all ;;
  help|-h|--help)
    sed -n '2,9p' "$SELF" | sed 's/^# \{0,1\}//'
    echo "命令：menu | list | start|stop|restart <实例|all> | status [实例] | logs <实例> [-f] | backup [实例|all] | update [仓库目录] | install | new | uninstall" ;;
  *) die "未知命令 $1（nagisa-agent help）" ;;
esac
