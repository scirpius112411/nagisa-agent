#!/usr/bin/env bash
# 一键部署（Debian / Ubuntu，需要 root）：
#   sudo bash deploy.sh            交互式新建一个角色实例
#   sudo bash deploy.sh ao         新建名为 ao 的实例
#
# 布局：
#   /opt/nagisa-agent/app/                 程序（多个实例共用，manage.sh update 会更新它）
#   /opt/nagisa-agent/venv/                Python 环境（共用）
#   /opt/nagisa-agent/instances/<名字>/     每个角色一份：.env、prompts/、assets/、data/
#   systemd：nagisa-agent@<名字>.service
#
# 同一台机器可以跑多个角色，每个实例一个端口、一份数据库，互不影响。
set -euo pipefail

BASE=/opt/nagisa-agent
APP=$BASE/app
VENV=$BASE/venv
INST_ROOT=$BASE/instances
SVC_USER=nagisa
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }
ask()  { local p="$1" d="${2:-}" v=""; read -r -p "$p${d:+ [$d]}: " v || true; echo "${v:-$d}"; }
ask_secret() { local p="$1" v=""; read -r -s -p "$p: " v || true; echo >&2; echo "$v"; }

[[ $EUID -eq 0 ]] || die "请用 root 运行：sudo bash deploy.sh"
[[ -f "$SRC/nagisa/core.py" ]] || die "请在仓库目录里运行（找不到 nagisa/core.py）"
command -v systemctl >/dev/null || die "需要 systemd"

# ---------------------------------------------------------------- 1. 系统依赖
need=()
command -v python3 >/dev/null || need+=(python3)
python3 -c 'import venv, ensurepip' 2>/dev/null || need+=(python3-venv)
command -v rsync >/dev/null || need+=(rsync)
if ((${#need[@]})); then
  say "安装系统依赖：${need[*]}"
  apt-get update -qq && apt-get install -y -qq "${need[@]}" >/dev/null
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "需要 Python 3.10 以上"

id "$SVC_USER" >/dev/null 2>&1 || { say "创建系统用户 $SVC_USER"; useradd --system --home "$BASE" --shell /usr/sbin/nologin "$SVC_USER"; }
mkdir -p "$APP" "$INST_ROOT"

# ---------------------------------------------------------------- 2. 程序与环境
say "同步程序到 $APP"
rsync -a --delete --exclude '__pycache__' "$SRC/nagisa" "$SRC/characters" "$SRC/requirements.txt" "$SRC/tts_worker.py" "$APP/"
install -m 755 "$SRC/manage.sh" "$BASE/manage.sh"
echo "$SRC" > "$BASE/source"
ln -sf "$BASE/manage.sh" /usr/local/bin/nagisa-agent
if [[ ! -x $VENV/bin/python ]]; then
  say "创建 Python 环境"
  python3 -m venv "$VENV"
fi
say "安装 Python 依赖"
"$VENV/bin/pip" install -q --upgrade pip >/dev/null
"$VENV/bin/pip" install -q -r "$APP/requirements.txt"

cat > "$BASE/run.sh" <<'EOF'
#!/bin/sh
# systemd 调用：按实例目录里的 mode 文件决定只跑网页还是 Telegram + 网页
I=/opt/nagisa-agent/instances/$1
MODE=$(cat "$I/mode" 2>/dev/null || echo web)
export NAGISA_HOME="$I" PYTHONPATH=/opt/nagisa-agent/app PYTHONDONTWRITEBYTECODE=1
cd "$I" || exit 1
if [ "$MODE" = "telegram" ]; then exec /opt/nagisa-agent/venv/bin/python -m nagisa
else exec /opt/nagisa-agent/venv/bin/python -m nagisa.webonly; fi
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

# ---------------------------------------------------------------- 3. 实例配置
echo
NAME="${1:-}"
[[ -n $NAME ]] || NAME=$(ask "实例名（英文小写，比如 nagisa / kyou / ao）" "nagisa")
[[ $NAME =~ ^[a-z0-9][a-z0-9_-]{0,30}$ ]] || die "实例名只能用小写字母、数字、- 和 _"
I=$INST_ROOT/$NAME
if [[ -f $I/.env ]]; then
  warn "实例 $NAME 已存在：只更新了程序。改配置请编辑 $I/.env，然后 nagisa-agent restart $NAME"
  systemctl restart "nagisa-agent@$NAME" || true
  exit 0
fi

# 角色模板：仓库自带几个，名字和口吻是默认值，都可以改
declare -A T_DIR=( [nagisa]="nagisa/prompts" [kyou]="characters/kyou" [ao]="characters/ao" [kamome]="characters/kamome" )
declare -A T_NAME=( [nagisa]="古河渚" [kyou]="藤林杏" [ao]="空門蒼" [kamome]="久島鴎" )
declare -A T_SHORT=( [nagisa]="渚" [kyou]="杏" [ao]="蒼" [kamome]="鴎" )
declare -A T_TONE=( [nagisa]="丁寧で少し控えめな" [kyou]="勝ち気で姉御肌な" [ao]="ツンとして早とちりな" [kamome]="お嬢様風でいたずらっぽい" )
echo "可用的角色模板：${!T_DIR[*]}"
TPL=$(ask "用哪个模板" "$([[ -n ${T_DIR[$NAME]:-} ]] && echo "$NAME" || echo nagisa)")
[[ -n ${T_DIR[$TPL]:-} ]] || die "没有模板 $TPL"
CNAME=$(ask "角色全名" "${T_NAME[$TPL]}")
CSHORT=$(ask "角色简称" "${T_SHORT[$TPL]}")
CTONE=$(ask "口吻（日语形容，用在翻译提示里）" "${T_TONE[$TPL]}")

echo
echo "运行方式：1) 只开网页   2) Telegram bot + 网页"
MODE_N=$(ask "选择" "1")
TG_TOKEN=""; ALLOWED=""
if [[ $MODE_N == 2 ]]; then
  MODE=telegram
  TG_TOKEN=$(ask_secret "Telegram bot token（找 @BotFather 要）")
  ALLOWED=$(ask "允许聊天的 Telegram 用户 ID（只有你自己，找 @userinfobot 查）")
  [[ $ALLOWED =~ ^[0-9]+$ ]] || die "用户 ID 应该是一串数字"
else
  MODE=web
fi

echo
echo "大模型：1) DeepSeek   2) 其他 OpenAI 兼容接口（Gemini / OpenRouter / 本地模型等）"
P_N=$(ask "选择" "1")
if [[ $P_N == 2 ]]; then
  PROVIDER=openai
  BASE_URL=$(ask "接口地址" "https://generativelanguage.googleapis.com/v1beta/openai")
  MODEL=$(ask "模型名" "gemini-3.5-flash-lite")
else
  PROVIDER=deepseek; BASE_URL=""
  MODEL=$(ask "模型名" "deepseek-flash")
fi
API_KEY=$(ask_secret "API Key（输入时不显示）")
[[ -n $API_KEY ]] || die "API Key 不能为空"

TZ_DEF=$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)
TZ_SET=$(ask "时区（角色按这个时间作息）" "$TZ_DEF")

PORT=8780
while ss -ltn 2>/dev/null | grep -q ":$PORT " || grep -qs "^WEB_PORT=$PORT$" "$INST_ROOT"/*/.env; do PORT=$((PORT + 1)); done
PORT=$(ask "网页端口（只监听本机，对外请用 nginx 反代）" "$PORT")

for try in 1 2 3 4; do
  [[ $try -lt 4 ]] || die "密码设置失败"
  PW=$(ask_secret "网页登录密码（至少 12 位）")
  [[ ${#PW} -ge 12 ]] || { warn "太短了"; continue; }
  [[ "$(ask_secret "再输入一次")" == "$PW" ]] && break || warn "两次不一致"
done

# ---------------------------------------------------------------- 4. 写入
say "创建实例 $I"
mkdir -p "$I/data" "$I/assets"
rsync -a "$APP/${T_DIR[$TPL]}/" "$I/prompts/"
echo "$MODE" > "$I/mode"

gen() { "$VENV/bin/python" -c "import secrets; print(secrets.token_urlsafe($1).replace('-', 'x').replace('_', 'y'))"; }
SECRET_PATH=$(gen 18)
PW_HASH=$(PW="$PW" PYTHONPATH="$APP" "$VENV/bin/python" -c 'import os; from nagisa.webauth import hash_password; print(hash_password(os.environ["PW"]))')
unset PW

umask 077
cat > "$I/.env" <<EOF
# $CNAME —— 由 deploy.sh 生成于 $(date '+%F %T')。改完执行：nagisa-agent restart $NAME
TG_TOKEN=$TG_TOKEN
ALLOWED_USERS=$ALLOWED
LLM_PROVIDER=$PROVIDER
LLM_BASE_URL=$BASE_URL
LLM_MODEL=$MODEL
LLM_AUX_MODEL=
LLM_API_KEY=$API_KEY
# 辅助调用（翻译/表情/评分）可以单独用便宜的服务商，例如：
# LLM_AUX_PROVIDER=deepseek
# LLM_AUX_MODEL=deepseek-flash
# LLM_AUX_API_KEY=
TIMEZONE=$TZ_SET
DATA_DIR=$I/data
PROMPTS_DIR=$I/prompts
CHAR_ID=$NAME
CHAR_NAME=$CNAME
CHAR_SHORT=$CSHORT
CHAR_TONE=$CTONE
PROACTIVE_ENABLED=$([[ $MODE == telegram ]] && echo on || echo off)
WEB_ENABLED=on
WEB_HOST=127.0.0.1
WEB_PORT=$PORT
WEB_CHAT_ID=${ALLOWED:-1}
WEB_ASSETS_DIR=$I/assets
WEB_COOKIE_SECURE=on
WEB_SECRET_PATH=$SECRET_PATH
WEB_PASSWORD_HASH=$PW_HASH
WEB_SESSION_SECRET=$(gen 32)
TTS_WORKER_TOKEN=$(gen 24)
TTS_CHAR=$NAME
TTS_VERSION=$NAME-v1
EOF
unset API_KEY TG_TOKEN
chown -R "$SVC_USER:$SVC_USER" "$I"
chmod 600 "$I/.env"

systemctl enable --now "nagisa-agent@$NAME" >/dev/null 2>&1
sleep 3
if systemctl is-active --quiet "nagisa-agent@$NAME"; then
  say "已启动：nagisa-agent@$NAME"
else
  warn "启动失败，看日志：nagisa-agent logs $NAME"
fi

cat <<EOF

────────────────────────────────────────────────
  实例：$NAME（$CNAME）  端口：$PORT  模式：$MODE
  本机地址：http://127.0.0.1:$PORT/$SECRET_PATH/
  这个路径就是网页的入口，别外传。

  对外访问（推荐）：在 nginx 的 server 块里加
    location /$SECRET_PATH/ {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        client_max_body_size 12m;
        proxy_read_timeout 120s;
    }
  没有 HTTPS 的话，把 .env 里的 WEB_COOKIE_SECURE 改成 off。

  立绘 / 背景：放进 $I/assets/（格式见 README）。没有素材也能聊天。
  语音 worker 配置：nagisa-agent worker $NAME
  常用：nagisa-agent list | logs $NAME | restart $NAME | backup $NAME
────────────────────────────────────────────────
EOF
