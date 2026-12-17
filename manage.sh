#!/usr/bin/env bash
# 管理脚本。deploy.sh 安装后可以直接用命令 nagisa-agent：
#
#   nagisa-agent list                       所有实例、状态、端口
#   nagisa-agent status|start|stop|restart <实例|all>
#   nagisa-agent logs <实例> [-f]            最近日志（-f 持续跟踪）
#   nagisa-agent url <实例>                  网页入口地址
#   nagisa-agent password <实例>             重设网页密码（所有已登录设备会掉线）
#   nagisa-agent worker <实例>               生成语音 worker 的配置片段
#   nagisa-agent backup <实例|all>           备份数据库 + 配置到 /var/backups/nagisa-agent/
#   nagisa-agent update [仓库目录]            拉取新代码、更新依赖、重启全部实例（会先备份程序）
#   nagisa-agent admin <实例> <命令…>         运行 python -m nagisa.admin（list / exclude / daily …）
#   nagisa-agent remove <实例>               停用并移走实例（数据移到备份目录，不直接删除）
set -euo pipefail

BASE=/opt/nagisa-agent
APP=$BASE/app
VENV=$BASE/venv
INST_ROOT=$BASE/instances
BK=/var/backups/nagisa-agent
SVC_USER=nagisa

die() { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }
say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
root() { [[ $EUID -eq 0 ]] || die "这个命令需要 root：sudo nagisa-agent $*"; }
instances() { [[ -d $INST_ROOT ]] && find "$INST_ROOT" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort; }
need() { [[ -n ${1:-} ]] || die "请给出实例名（nagisa-agent list 查看）"; [[ -f $INST_ROOT/$1/.env ]] || die "没有实例：$1"; }
env_get() { grep -m1 "^$2=" "$INST_ROOT/$1/.env" | cut -d= -f2-; }
targets() { if [[ ${1:-} == all ]]; then instances; else need "${1:-}"; echo "$1"; fi; }
pyrun() {  # 以服务用户身份、在实例环境里跑 python
  local n=$1; shift
  sudo -u "$SVC_USER" env NAGISA_HOME="$INST_ROOT/$n" PYTHONPATH="$APP" NAGISA_WEBONLY=1 "$VENV/bin/python" "$@"
}
set_env() {  # set_env 实例 键 值
  local f=$INST_ROOT/$1/.env
  if grep -q "^$2=" "$f"; then
    KEY=$2 VAL=$3 python3 - "$f" <<'EOF'
import os, sys
p = sys.argv[1]; k, v = os.environ["KEY"], os.environ["VAL"]
lines = open(p, encoding="utf-8").read().splitlines()
open(p, "w", encoding="utf-8").write("\n".join(f"{k}={v}" if l.startswith(k + "=") else l for l in lines) + "\n")
EOF
  else printf '%s=%s\n' "$2" "$3" >> "$f"; fi
}

cmd=${1:-help}; shift || true
case $cmd in
  list|ls)
    printf '%-12s %-9s %-6s %-9s %s\n' 实例 状态 端口 模式 角色
    for n in $(instances); do
      printf '%-12s %-9s %-6s %-9s %s\n' "$n" "$(systemctl is-active "nagisa-agent@$n" 2>/dev/null || true)" \
        "$(env_get "$n" WEB_PORT)" "$(cat "$INST_ROOT/$n/mode" 2>/dev/null)" "$(env_get "$n" CHAR_NAME)"
    done ;;

  status) for n in $(targets "${1:-all}"); do systemctl status "nagisa-agent@$n" --no-pager -n 5 || true; echo; done ;;
  start|stop|restart)
    root "$cmd"
    for n in $(targets "${1:-}"); do systemctl "$cmd" "nagisa-agent@$n"; say "$cmd $n：$(systemctl is-active "nagisa-agent@$n" || true)"; done ;;

  logs)
    need "${1:-}"
    if [[ ${2:-} == -f ]]; then journalctl -u "nagisa-agent@$1" -f -n 50
    else journalctl -u "nagisa-agent@$1" -n 80 --no-pager; fi ;;

  url)
    need "${1:-}"
    echo "本机：http://127.0.0.1:$(env_get "$1" WEB_PORT)/$(env_get "$1" WEB_SECRET_PATH)/"
    echo "反代后：https://<你的域名>/$(env_get "$1" WEB_SECRET_PATH)/" ;;

  password|passwd)
    root "$cmd"; need "${1:-}"
    read -r -s -p "新密码（至少 12 位）: " PW; echo
    [[ ${#PW} -ge 12 ]] || die "太短了"
    read -r -s -p "再输入一次: " PW2; echo
    [[ $PW == "$PW2" ]] || die "两次不一致"
    H=$(PW="$PW" PYTHONPATH="$APP" "$VENV/bin/python" -c 'import os; from nagisa.webauth import hash_password; print(hash_password(os.environ["PW"]))')
    S=$("$VENV/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')
    unset PW PW2
    set_env "$1" WEB_PASSWORD_HASH "$H"
    set_env "$1" WEB_SESSION_SECRET "$S"
    systemctl restart "nagisa-agent@$1"
    say "密码已更新，所有设备需要重新登录" ;;

  worker)
    root "$cmd"; need "${1:-}"
    cat <<EOF
把下面这段并进语音 worker 的 worker_config.json 的 "servers" 列表（模型路径按你的电脑填）：

  {"name": "$1", "server": "https://<你的域名>/$(env_get "$1" WEB_SECRET_PATH)", "token": "$(env_get "$1" TTS_WORKER_TOKEN)"}

并在 "models" 里加一个键 "$(env_get "$1" TTS_CHAR)"。这个 token 等同于密码，不要外传。
EOF
    ;;

  backup)
    root "$cmd"; mkdir -p "$BK"; chmod 700 "$BK"
    for n in $(targets "${1:-all}"); do
      d=$INST_ROOT/$n; ts=$(date +%Y%m%d-%H%M%S); tmp=$(mktemp -d)
      if [[ -f $d/data/nagisa.db ]]; then   # SQLite 在线备份，服务不用停
        "$VENV/bin/python" -c 'import sqlite3, sys; s = sqlite3.connect(sys.argv[1]); d = sqlite3.connect(sys.argv[2]); s.backup(d); d.close()' \
          "$d/data/nagisa.db" "$tmp/nagisa.db"
      fi
      cp "$d/.env" "$d/mode" "$tmp/" 2>/dev/null || true
      cp -r "$d/prompts" "$tmp/" 2>/dev/null || true
      tar -czf "$BK/$n-$ts.tar.gz" -C "$tmp" .; rm -rf "$tmp"; chmod 600 "$BK/$n-$ts.tar.gz"
      say "$n → $BK/$n-$ts.tar.gz"
    done ;;

  update)
    root "$cmd"
    SRC=${1:-$(cat "$BASE/source" 2>/dev/null || true)}
    [[ -n $SRC && -f $SRC/nagisa/core.py ]] || die "请给出仓库目录：sudo nagisa-agent update /path/to/nagisa-agent"
    echo "$SRC" > "$BASE/source"
    if [[ -d $SRC/.git ]]; then say "git pull"; git -C "$SRC" pull --ff-only; fi
    ts=$(date +%Y%m%d-%H%M%S); mkdir -p "$BK"
    tar -czf "$BK/app-$ts.tar.gz" -C "$BASE" app; say "旧程序已备份：$BK/app-$ts.tar.gz"
    rsync -a --delete --exclude '__pycache__' "$SRC/nagisa" "$SRC/characters" "$SRC/requirements.txt" "$SRC/tts_worker.py" "$APP/"
    install -m 755 "$SRC/manage.sh" "$BASE/manage.sh"
    "$VENV/bin/pip" install -q -r "$APP/requirements.txt"
    "$VENV/bin/python" -m compileall -q "$APP/nagisa" >/dev/null || die "新代码编译失败，旧程序在 $BK/app-$ts.tar.gz"
    for n in $(instances); do systemctl restart "nagisa-agent@$n" && say "restart $n：$(systemctl is-active "nagisa-agent@$n" || true)"; done
    echo "注意：角色 prompt 是各实例自己的副本（instances/<名字>/prompts），update 不会覆盖它们。" ;;

  admin)
    need "${1:-}"; n=$1; shift
    (cd "$INST_ROOT/$n" && pyrun "$n" -m nagisa.admin "$@") ;;

  remove)
    root "$cmd"; need "${1:-}"
    read -r -p "停用并移走实例 $1？数据会移到 $BK，不会直接删除。输入实例名确认: " c
    [[ $c == "$1" ]] || die "已取消"
    systemctl disable --now "nagisa-agent@$1" || true
    mkdir -p "$BK"; mv "$INST_ROOT/$1" "$BK/removed-$1-$(date +%Y%m%d-%H%M%S)"
    say "已移走。确认不要了再手动删除 $BK 里的目录" ;;

  help|-h|--help|*) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
