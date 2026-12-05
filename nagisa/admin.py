"""运维命令行。所有会改数据的命令都会先自动备份数据库。

用法（在服务器上，以 nagisa 用户身份）：
  cd /opt/nagisa && sudo -u nagisa venv/bin/python -m nagisa.admin <命令>

  backup                       立即备份数据库到 data/backups/
  list [起始#] [条数]           列出消息（含编号、日期、是否已压缩/已排除）
  exclude 起始#-结束# [...]     把测试消息标记为排除：不进上下文、不进摘要、不算关系天数
  include 起始#-结束# [...]     取消排除
  daily [天数]                  查看最近几天记录的日常事件（含来源）
  web-setup                    生成网页的安全入口、会话密钥和密码哈希（交互输入密码），输出要加到 .env 的几行
  resummarize                  清空摘要，让所有未排除消息重新整理（bot 下次收到消息时分批进行）
                               用于：排除了已经被压进旧摘要的测试消息之后

不需要停 bot：SQLite WAL 模式下可以同时读写。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .memory import Memory


def _ranges(args: list[str]) -> list[tuple[int, int]]:
    out = []
    for a in args:
        a = a.lstrip("#")
        for d in "—–－〜~ー":
            a = a.replace(d, "-")
        if "-" in a:
            x, y = a.split("-", 1)
            out.append((int(x.lstrip("#")), int(y.lstrip("#"))))
        else:
            out.append((int(a), int(a)))
    return out


def web_setup() -> int:
    import getpass
    import secrets

    from .webauth import hash_password
    pw = getpass.getpass("设置网页密码（至少 12 位）：")
    if len(pw) < 12:
        print("太短了，至少 12 位。")
        return 1
    if getpass.getpass("再输入一次：") != pw:
        print("两次不一致。")
        return 1
    path = secrets.token_urlsafe(18).replace("-", "x").replace("_", "y")
    print("\n把下面几行加到 /opt/nagisa/.env（WEB_CHAT_ID 默认取 ALLOWED_USERS 里的第一个）：\n")
    print("WEB_ENABLED=on")
    print(f"WEB_SECRET_PATH={path}")
    print(f"WEB_PASSWORD_HASH={hash_password(pw)}")
    print(f"WEB_SESSION_SECRET={secrets.token_urlsafe(32)}")
    print("WEB_ASSETS_DIR=/opt/nagisa/assets")
    print(f"\n网页地址：https://<你的子域名>/{path}/   （这个路径就是安全入口，别外传）")
    print("改 WEB_SESSION_SECRET 可以让所有已登录设备立即失效。")
    return 0


def main(argv: list[str]) -> int:
    if argv and argv[0] == "web-setup":
        return web_setup()
    root = Path(os.environ.get("NAGISA_HOME", Path(__file__).resolve().parent.parent))
    data = Path(os.environ.get("DATA_DIR", root / "data"))
    tz = ZoneInfo(os.environ.get("TIMEZONE", "Asia/Taipei"))
    db_path = data / "nagisa.db"
    if not db_path.is_file():
        print(f"找不到数据库：{db_path}")
        return 1
    mem = Memory(db_path)
    chats = mem.chats()
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if len(chats) != 1:
        print(f"数据库里有 {len(chats)} 个聊天，本工具目前只处理单用户：{chats}")
        return 1
    chat = chats[0]
    cmd, args = argv[0], argv[1:]

    def backup() -> Path:
        d = data / "backups"
        d.mkdir(exist_ok=True)
        dest = d / f"nagisa-{datetime.now(tz):%Y%m%d-%H%M%S-%f}-{cmd}.db"
        mem.backup(dest)
        print(f"已备份：{dest}")
        return dest

    if cmd == "backup":
        backup()
    elif cmd == "list":
        start = int(args[0].lstrip("#")) if args else 0
        limit = int(args[1]) if len(args) > 1 else 50
        for mid, role, content, ts, summ, ex in mem.list_messages(chat, start, limit):
            flag = ("排除" if ex else "") + ("已压缩" if summ else "")
            who = "你" if role == "user" else "渚"
            text = content.replace("\n", " / ")
            print(f"#{mid:<4} {datetime.fromtimestamp(ts, tz):%m-%d %H:%M} {flag:<6} {who}：{text[:70]}")
    elif cmd in ("exclude", "include"):
        if not args:
            print("请给出编号范围，例如：exclude 41-44 64-69")
            return 1
        backup()
        total = 0
        for a, b in _ranges(args):
            total += mem.set_excluded(chat, a, b, cmd == "exclude")
        print(f"{'排除' if cmd == 'exclude' else '恢复'}了 {total} 条消息。")
        print("如果这些消息已经被压进摘要（list 里显示「已压缩」），再运行 resummarize。")
    elif cmd == "daily":
        n = int(args[0]) if args else 3
        today = datetime.now(tz).date()
        days = [(today - timedelta(days=i)).isoformat() for i in range(n)][::-1]
        for day, kind, text, source, msg_id in mem.daily_events_full(chat, days):
            print(f"{day} [{source}{' #' + str(msg_id) if msg_id else ''}] {text}")
    elif cmd == "resummarize":
        backup()
        n = mem.unsummarize_all(chat)
        print(f"摘要已清空，{n} 条未排除消息将在之后的对话中分批重新整理。")
        print("长期事实（/memory 里的编号条目）未改动，如有测试内容请用 /forget 删除。")
    else:
        print(f"未知命令：{cmd}\n")
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
