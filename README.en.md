[简体中文](README.md) | **English** | [日本語](README.ja.md)

# nagisa-agent

An AI companion for visual novel characters. The web client looks like a VN: sprites, backgrounds, typewriter text and voice. Telegram and QQ are supported too. Characters have long-term memory, a relationship that develops, moods (they get angry, and slowly calm down), a daily routine and local weather, and they can message you first.

Four character prompts are included as examples: Furukawa Nagisa and Fujibayashi Kyou (CLANNAD), Sorakado Ao and Kushima Kamome (Summer Pockets). To use another character, swap in another set of prompts.

> This is a fan project. It is not affiliated with Key / VisualArt's or any other rights holder.
> The repository contains **only code and self-written character prompts**. It has no sprites, backgrounds, voices, voice models, training data or original game files.
> **The voice models are not public at this time. Releasing them will only be considered once it is certain there is no problem in doing so.**

**Contents**: [Features](#features) · [Before you start](#before-you-start) · [Server setup](#server-setup) · [Telegram](#telegram) · [QQ](#qq) · [Sprites and backgrounds](#sprites-and-backgrounds) · [Voice](#voice) · [Windows setup](#windows-setup) · [Day-to-day management](#day-to-day-management) · [Your own character](#your-own-character) · [Troubleshooting](#troubleshooting) · [Security](#security)

## Features

- **Chat**: DeepSeek or any OpenAI-compatible API (Gemini, OpenRouter, local models and so on). Helper calls such as translation, expressions and mood scoring can use a separate, cheaper provider
- **Memory**: long chats are condensed into summaries and facts. She remembers what was bothering you and asks about it a day or two later
- **Moods**: anger builds up, shows in stages, and fades with time and apologies
- **Web client**: sprites follow the expression, even mid-line and in sync with the voice. Backgrounds follow the time of day. Lines are in Japanese with a Chinese or English translation. You can edit your last message to get a new reply, and export to Markdown
- **Telegram / QQ (optional)**: they share one memory with the web client, and she can message you first
- **Voice (optional)**: Style-Bert-VITS2, run by a separate worker that can live on another computer. One worker can serve several characters

## Before you start

| You need | Notes |
|---|---|
| A server or PC | For a Windows PC, go to [Windows setup](#windows-setup). Server: Debian or Ubuntu with root access and Python 3.10+. 1 core and 1 GB of RAM is enough for chat alone |
| An LLM API key | [DeepSeek](https://platform.deepseek.com/), [Gemini](https://aistudio.google.com/), or another OpenAI-compatible API |
| A domain (recommended) | For access from the internet over HTTPS. Point it at your server first |
| A Telegram bot (optional) | Create one with [@BotFather](https://t.me/BotFather). Get your own user ID from [@userinfobot](https://t.me/userinfobot) |
| A spare QQ account (optional) | It may be restricted, so don't use your main one. NapCat needs another 300–500 MB of RAM |
| A voice model (optional) | Your own Style-Bert-VITS2 model. Running it on the server takes about 3 GB of RAM and 4 GB of disk |

Chat works without art or a voice model, so you can add those later.

## Server setup

The setup script is in Chinese only. The tables below give the original prompts so you can match them.

### 1. Download and open the menu

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/scirpius112411/nagisa-agent.git
cd nagisa-agent
sudo bash nagisa.sh
```

Each menu item stands alone, and you can come back to any of them. The value in square brackets is the current one; press Enter to keep it. `y/n` questions take `y` or `n`.

| No. | On screen | Meaning |
|---|---|---|
| 1 | 安装 / 重装运行环境 | Install or reinstall the environment |
| 2 | 新建角色 | Create a character |
| 3 | 修改角色配置 | Change a character's settings |
| 4 | 语音 | Voice |
| 5 | nginx 反代 / HTTPS | nginx reverse proxy and HTTPS |
| 6 / 7 / 8 | 启动 / 停止 / 重启 | Start / stop / restart |
| 9 | 日志 / 网页地址 / 后台命令 | Logs, web address, admin commands |
| 10 | 开机自启 开/关 | Start on boot, on or off |
| 11 / 12 | 备份 / 更新程序 | Back up / update |
| 13 / 14 | 移除一个角色 / 完全卸载 | Remove a character / uninstall everything |
| 15 | 查看状态 | Status |
| 0 | 退出 | Quit |

### 2. Install the environment (menu 1)

Press Enter for both the repository and install directories. The default location is `/opt/nagisa-agent`. The script installs dependencies, creates a dedicated system user and registers the service. From then on, `sudo nagisa-agent` opens the menu from anywhere.

### 3. Create a character (menu 2)

| Prompt | What to enter |
|---|---|
| 实例名 (instance name) | Lowercase letters, for example `nagisa` |
| 模板名或人格文件目录 (template or prompt directory) | `nagisa`, `kyou`, `ao`, `kamome`, or the absolute path of your own prompt directory |
| 角色全名、角色简称、口吻 (full name, short name, tone) | Press Enter if you use a built-in template |
| 接 Telegram 机器人 (connect Telegram) | `y` if you want it, then the bot token and your user ID |
| 接 QQ (connect QQ) | See [QQ](#qq). Choose `n` for now and add it once the web page works |
| 大模型服务商、模型名、API Key (provider, model, key) | 1 is DeepSeek, 2 is Gemini, 3 is any other compatible API. The key stays hidden as you paste it |
| 辅助调用……单独用一个服务商 (separate provider for helper calls) | `n` if unsure |
| 时区 (time zone) | She lives by this clock, for example `America/New_York` |
| 网页端口 (web port) | Press Enter |
| 监听地址 (listen address) | Keep `127.0.0.1` if you will use a domain |
| 安全入口 (secret path) | Part of the web address. Press Enter for a random one |
| 网页登录密码 (web password) | At least 12 characters, entered twice |
| 开机自动启动、现在启动 (start on boot, start now) | `y` to both |

The script then prints a local address such as `http://127.0.0.1:8780/<secret-path>/`. To see it again, use menu 9 → 6.

If you have no domain yet, open an SSH tunnel from your own computer and visit that address in a browser:

```bash
ssh -L 8780:127.0.0.1:8780 user@your-server
```

### 4. Domain and HTTPS (menu 5)

1. Enter your domain. If nginx is missing, the script offers to install it.
2. Choose 1 (新建一个站点) if nginx does not serve this domain yet. Choose 2 (加进已有站点) if it does, then add the `include` line it shows.
3. Set up HTTPS in one of two ways:
   - **No CDN**: let the script request a Let's Encrypt certificate. Ports 80 and 443 must be reachable from the internet.
   - **Behind Cloudflare's proxy**: if the server has no certificate, the SSL/TLS mode must be Flexible, which leaves traffic between Cloudflare and your server unencrypted. It is safer to request a certificate anyway and use Full (strict).
4. When asked 访问时用的是 https 吗 (do you visit over https?), answer `y` if you set up HTTPS.

Now open `https://your-domain/<secret-path>/` and enter your password. The bare domain returns 404, which is expected.

### 5. Check the status

```bash
sudo nagisa-agent status
```

This actually tests the website (网站), voice (语音生成), Telegram and QQ. ⚪ means not enabled, not broken.

## Telegram

1. Send `/newbot` to [@BotFather](https://t.me/BotFather) and copy the token.
2. Enter it when you create a character. For an existing one, use menu 3 → 5 and choose 2 (Telegram + 网页).
3. Open your bot in Telegram and send `/start`.
4. To let her message you first, send `/proactive on`. **This is off by default.**

| Command | What it does |
|---|---|
| `/status` | Current state of the website, voice, Telegram and QQ |
| `/proactive on` / `off` / `status` | Messages she starts. By default at most one a day, none between 23:00 and 8:00, and none within 12 hours of your last chat |
| `/proactive now` | Sends one right away, for testing |
| `/location city` | Sets your location so she knows the weather |
| `/lang` | Shows or changes the translation language |
| `/memory`, `/forget number` | Shows her memory, or deletes one fact |
| `/export` | Exports the chat log |
| `/exclude`, `/include` | Keeps certain messages out of memory, or restores them |
| `/reset confirm` | Erases all chats and memory. **This cannot be undone** |

The bot answers only the user ID you entered.

## QQ

QQ works through [NapCat](https://github.com/NapNeko/NapCatQQ), which signs in to a spare account that acts as the character.

> **Risk**: running a personal account this way breaks Tencent's terms. The account may be signed out, restricted or banned. Use one you can afford to lose.

**For her to message you first on QQ, Telegram must be connected as well**, with `/proactive on` sent there. With QQ alone you can chat normally, but she won't start a conversation.

### NapCat on the same server

1. Menu 3 → choose the character → 9. Enter your main QQ number, the one allowed to chat with her.
2. Leave 主动消息 at `both` to receive her messages on QQ and Telegram.
3. For NapCat 装在哪, choose 1 and enter the spare account's number. The script installs NapCat with Docker and sets up the connection.
4. Run `sudo docker logs -f napcat` and scan the QR code with the phone signed in to the spare account. A code lasts about two minutes and is then replaced. Press Ctrl+C to leave the log.
5. Add the spare account as a friend from your main account and say hello.

### NapCat on another machine

This suits servers with little memory. NapCat connects out to your server, so the other machine needs no open ports.

1. Finish [Domain and HTTPS](#4-domain-and-https-menu-5) first.
2. Go to menu 3 → 9 as above, but choose 2 for NapCat 装在哪. The screen shows a URL and a token.
3. On the other machine, run:

   ```bash
   docker run -d --init --name napcat --restart=always \
     -e ACCOUNT=SPARE_QQ -e NAPCAT_QUICK_ACCOUNT=SPARE_QQ \
     -e NAPCAT_UID=1000 -e NAPCAT_GID=1000 \
     -p 127.0.0.1:6099:6099 \
     -v /opt/napcat/config:/app/napcat/config \
     -v /opt/napcat/qq:/app/.config/QQ \
     mlikiowa/napcat-docker:latest
   ```

   Keep both `-v` lines and `NAPCAT_UID`. Without them you may have to scan again after the container is recreated.
4. Sign in with the QR code in `docker logs napcat`.
5. From your own computer, run `ssh -L 6099:127.0.0.1:6099 user@that-machine` and open `http://127.0.0.1:6099/webui`. The login token is in the NapCat log.
6. Under 网络配置 (network), add a WebSocket 客户端 (WebSocket client). Enter the URL and token from step 2, set the message format to `array`, enable it and save.

Commands in QQ: `/译` or `/tr` translates her last message, `/lang on|off` toggles automatic translation, and `/lang zh|en` picks the language.

## Sprites and backgrounds

Put your files in `/opt/nagisa-agent/instances/<instance>/assets/`. The folder layout and `manifest.json` format are in [ASSETS.md](ASSETS.md) (Chinese). Then fix the permissions and reload the page:

```bash
sudo chown -R nagisa:nagisa /opt/nagisa-agent/instances/<instance>/assets
```

Prepare art from games you legally own, for personal use only, and don't redistribute it.

## Voice

This project **does not provide voice models** or links to them. Releasing them will only be considered once it is certain there is no problem in doing so. You need your own Style-Bert-VITS2 (JP-Extra) model, and the right to use the voice it was trained on.

A model has three files: `*.safetensors`, `config.json` and `style_vectors.npy`.

**Worker on the same server**

1. Put the three files where the service user can read them, for example `/opt/nagisa-agent/tts/models/<character>/`. Don't use `/root`.
2. Menu 4 → 1. Follow the prompts to install the environment (about 1 GB, plus about 1.3 GB on first start), then choose the character and enter the paths.
3. Wait a minute or two, until `sudo nagisa-agent status` shows 语音生成 in green.

**Worker on another computer**

The worker connects out to your server for jobs, so a home computer without a public IP works.

1. On that computer, set up a Python environment with PyTorch (`"torch<2.16"`; 2.16 and later are incompatible), then run `pip install "style-bert-vits2==2.5.0" soundfile "transformers<5" "numpy<2"`.
2. Download this repository and copy `worker_config.example.json` to `worker_config.json`.
3. On the server, open menu 4 → 2 and copy what it shows into `servers`. Enter the three file paths under `models`. With an NVIDIA GPU you can set `device` to `cuda`.
4. Run:

   ```bash
   <python of the SBV2 environment> -E tts_worker.py worker_config.json
   ```

Several characters can share one worker: add an entry to both `servers` and `models`. Don't run several workers at once, as they compete for CPU and memory.

## Windows setup

This runs on your own Windows 10 or 11 PC, with no administrator rights or domain needed. Telegram, QQ and voice all work, but she is offline whenever the PC is off or asleep. As on Linux, the menu is in Chinese only.

1. [Download the ZIP](https://github.com/scirpius112411/nagisa-agent/archive/refs/heads/main.zip) and extract it, or use `git clone`, which lets you update from the menu later.
2. Double-click `nagisa.bat`. If Windows shows "Windows protected your PC", click "More info", then "Run anyway".
3. Choose 1 to install the environment. If Python is missing, the script offers to install it with winget.
4. Choose 2 to create a character and answer the prompts, which match the [table above](#3-create-a-character-menu-2). Start it at the end to get the web address.

| No. | On screen | Meaning |
|---|---|---|
| 1 | 安装 / 更新运行环境 | Install or update the environment |
| 2 / 3 | 新建角色 / 修改角色配置 | Create a character / change its settings |
| 4 | 语音 | Voice |
| 5 / 6 / 7 | 启动 / 停止 / 重启 | Start / stop / restart |
| 8 / 9 | 查看状态 / 日志、网页地址 | Status / logs and web address |
| 10 | 登录 Windows 时自启 | Start when you sign in to Windows |
| 11 / 12 | 备份 / 更新程序 | Back up / update |
| 13 / 14 | 移除一个角色 / 卸载 | Remove a character / uninstall |

- Characters run in the background, so you can close the menu window.
- **Phone access**: choose 2 for 监听范围 (listen range) and phones on the same Wi-Fi can connect. Allow it in the firewall prompt the first time. Don't do this on public Wi-Fi.
- **QQ**: [download NapCat](https://github.com/NapNeko/NapCatQQ/releases) yourself. Menu 3 → 7 shows the address and token to enter. See [QQ](#qq) for the risks and the limit on messages she starts.
- **Voice**: menu 4 → 1. Install a new environment or point to an existing Style-Bert-VITS2 one, then enter the voice model path.
- All data is in `local\`: art goes in `local\<character>\assets\`, and backups are in `local\_backups\`.
- Commands work too, for example `nagisa.bat start ao`, `nagisa.bat status` and `nagisa.bat backup all`.

## Day-to-day management

```bash
sudo nagisa-agent                  # open the menu
sudo nagisa-agent list             # all characters and ports
sudo nagisa-agent status           # live state of each part
sudo nagisa-agent logs ao -f       # follow the log
sudo nagisa-agent restart ao       # restart; also start / stop, and "all"
sudo nagisa-agent backup all       # back up without stopping
sudo nagisa-agent update           # update and restart; backs up the old version first
```

Backups go to `/var/backups/nagisa-agent/`. They contain API keys and chat logs, so keep them private. Updates don't overwrite prompts you have edited.

To restore a character, here `ao`:

```bash
sudo nagisa-agent stop ao
sudo mkdir -p /tmp/restore
sudo tar -xzf /var/backups/nagisa-agent/ao-<time>.tar.gz -C /tmp/restore
cd /opt/nagisa-agent/instances/ao
sudo rm -f data/nagisa.db-wal data/nagisa.db-shm
sudo cp /tmp/restore/nagisa.db data/nagisa.db
sudo chown nagisa:nagisa data/nagisa.db
sudo rm -rf /tmp/restore
sudo nagisa-agent start ao
```

## Your own character

Copy a directory such as `characters/ao` and edit the files:

| File | Contents |
|---|---|
| `persona_v2_1.md` | Personality, speech, habits, emotional reactions, things she must not do (required) |
| `canon_v2_1.md` | What she knows from the original story, and what she must not spoil |
| `relationship_v2_1.md` | How the relationship with you develops |
| `agency_v2_1.md` | What she likes to talk about, and when she reaches out |
| `facts.md`, `summarize_v2_1.md` | Rules for extracting memories and writing summaries |
| `proactive_topics.json` | Topics for messages she starts |

Enter the directory's absolute path when you create a character. For an existing one, use menu 3 → 10. Missing `.md` files are filled in from Nagisa's, so remember to rewrite those for your character.

## Troubleshooting

**Run `sudo nagisa-agent status` first, then `sudo nagisa-agent logs <instance>`.** Those two explain most problems.

| Symptom | Check |
|---|---|
| The domain shows 404 | The address must include the secret path and end with `/` |
| 502 | The main program isn't running. See the log |
| Errors 521, 525 or 526 behind Cloudflare | The SSL/TLS mode doesn't match the server's certificate. See [Domain and HTTPS](#4-domain-and-https-menu-5) |
| The right password returns you to the login page | You visit over http but answered `y` to 访问时用的是 https 吗 |
| No reply to messages | A problem with the API key, balance or model name. The log has the exact error |
| No sprites | `manifest.json`, file names and permissions |
| No voice | Whether the worker is online, and whether the character name matches its key in `models` |
| Telegram doesn't respond | Whether the user ID is yours, and the mode is Telegram + 网页 |
| She never messages first | Send `/proactive on` in Telegram, then test with `/proactive now` |
| QQ goes offline | Look for a security notice in the QQ phone app. If the account is flagged, lift the restriction on the phone and use it normally for a while. Don't keep scanning |

## Security

- `.env` (API keys, password hash), `worker_config.json` and `data/` (chat logs) are in `.gitignore` and won't be committed.
- Keep the secret path, bot token, and QQ and worker tokens private. Blur them in screenshots and recordings.
- The web client is protected by a random path, a password and login rate limiting. If you suspect a leak, change the path and password in menu 3. Changing the password signs out every device.
- Don't expose NapCat's port 6099 to the internet.
- Your messages are sent to the LLM provider you choose. Read its privacy policy.
