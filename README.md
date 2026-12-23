**简体中文** | [English](README.en.md) | [日本語](README.ja.md)

# nagisa-agent

给 galgame 角色做的 AI 陪伴。网页端是 VN 风格的对话框（立绘、背景、打字机、语音），也可以接 Telegram 和 QQ。角色有长期记忆、关系状态、情绪（会生气，也会慢慢消气）、作息和天气，还会主动找你聊天。

仓库自带四个角色的人设 prompt 作为示例：古河渚、藤林杏（CLANNAD），空門蒼、久島鴎（Summer Pockets）。换成别的角色，只要换一套 prompt。

> 粉丝作品，与 Key / VisualArt's 及任何版权方无关。
> 本仓库**只有程序和自己写的人设 prompt**，不含立绘、背景、语音、声音模型、训练数据或游戏原始素材。
> **声音模型目前不公开。只有确定没有问题之后，才会考虑公开。**

**目录**：[功能](#功能) · [部署前准备](#部署前准备) · [服务器部署](#服务器部署) · [Telegram](#接-telegram) · [QQ](#接-qq) · [立绘和背景](#立绘和背景) · [语音](#语音) · [Windows 本机部署](#windows-本机部署) · [日常管理](#日常管理) · [写自己的角色](#写自己的角色) · [常见问题](#常见问题) · [安全](#安全)

## 功能

- **对话**：DeepSeek，或任何 OpenAI 兼容接口（Gemini、OpenRouter、本地模型……）。翻译、表情、情绪评分这些辅助调用可以单独用更便宜的服务商
- **记忆**：长对话自动压缩成摘要和长期事实；会记住你提过的烦心事，过一两天再问一句
- **情绪**：踩雷会累积怒气，分级反应，随时间和道歉慢慢消退
- **网页**：立绘按表情切换（一句话中途也能换，和语音同步），背景随时间段变化，日文原文加中文或英文翻译，可以修改上一句重新回答、导出 Markdown
- **Telegram / QQ（可选）**：和网页共用同一份记忆，能主动找你
- **语音（可选）**：Style-Bert-VITS2。合成由单独的 worker 完成，可以放在另一台电脑上，一个 worker 能服务多个角色

## 部署前准备

| 需要 | 说明 |
|---|---|
| 一台服务器或电脑 | Windows 电脑直接看 [Windows 本机部署](#windows-本机部署)。服务器：Debian 或 Ubuntu，有 root 权限，Python 3.10 以上。只跑对话的话 1 核 1 GB 内存就够 |
| 大模型 API Key | [DeepSeek](https://platform.deepseek.com/) 或 [Gemini](https://aistudio.google.com/)，或其他 OpenAI 兼容接口 |
| 域名（推荐） | 用来从外网打开网页并启用 HTTPS，先把它解析到服务器 |
| Telegram bot（可选） | 找 [@BotFather](https://t.me/BotFather) 创建；用 [@userinfobot](https://t.me/userinfobot) 查自己的用户 ID |
| QQ 小号（可选） | 有被风控的可能，别用主号。NapCat 另外要 300–500 MB 内存 |
| 声音模型（可选） | 自己准备的 Style-Bert-VITS2 模型。在服务器上合成约需 3 GB 内存、4 GB 磁盘 |

没有素材和声音模型也能正常聊天，可以先部署，以后再加。

## 服务器部署

### 1. 下载并打开菜单

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/scirpius112411/nagisa-agent.git
cd nagisa-agent
sudo bash nagisa.sh
```

打开的是一个菜单，每一项单独做，随时可以回来改。方括号里是当前值，直接回车表示不改。

```
   1) 安装 / 重装运行环境        2) 新建角色            3) 修改角色配置
   4) 语音                      5) nginx 反代 / HTTPS
   6) 启动   7) 停止   8) 重启   9) 日志 / 网页地址 / 后台命令
  10) 开机自启 开/关            15) 查看状态
  11) 备份  12) 更新程序  13) 移除一个角色  14) 完全卸载
```

### 2. 安装运行环境（菜单 1）

仓库目录和安装目录都可以直接回车，默认装在 `/opt/nagisa-agent`。脚本会装好依赖、建一个专用的系统用户，并注册服务。装完以后，在任何目录输入 `sudo nagisa-agent` 都能回到菜单。

### 3. 新建角色（菜单 2）

依次会问：

| 提示 | 怎么填 |
|---|---|
| 实例名 | 英文小写，例如 `nagisa` |
| 模板名或人格文件目录 | `nagisa` / `kyou` / `ao` / `kamome`，或你自己的人设目录的绝对路径 |
| 角色全名、简称、口吻 | 用自带模板时直接回车 |
| 接 Telegram 机器人 | 要的话选 y，填 bot token 和你的用户 ID |
| 接 QQ | 要的话选 y，见[接 QQ](#接-qq)。建议先选 n，等网页能打开了再接 |
| 大模型服务商、模型名、API Key | Key 输入时不显示，粘贴后回车即可 |
| 辅助调用单独用一个服务商 | 不确定就选 n |
| 时区 | 角色按这个时区作息，例如 `Asia/Shanghai` |
| 网页端口 | 直接回车 |
| 监听地址 | 用域名访问就保持 `127.0.0.1` |
| 安全入口 | 网址里的一段路径，回车随机生成 |
| 网页登录密码 | 至少 12 位 |
| 开机自动启动、现在启动 | 都选 y |

最后会显示本机地址，形如 `http://127.0.0.1:8780/<安全入口>/`。以后要看地址，用菜单 9 → 6。

还没配域名时，可以先在自己电脑上建一条 SSH 隧道测试，然后用浏览器打开上面的地址：

```bash
ssh -L 8780:127.0.0.1:8780 用户名@服务器地址
```

### 4. 配置域名和 HTTPS（菜单 5）

1. 填域名。没有 nginx 的话，脚本会问要不要安装。
2. 这个域名还没在 nginx 里用过，选「新建一个站点」；已经有站点，选「加进已有站点」，再按提示加一行 `include`。
3. HTTPS 二选一：
   - **没有套 CDN**：让脚本用 Let's Encrypt 申请证书。80 和 443 端口要能从外网访问。
   - **套了 Cloudflare 橙云**：源站没有证书时，SSL/TLS 模式要设为 Flexible，但这样 Cloudflare 到服务器之间不加密。更安全的做法是同样申请证书，再把模式设为 Full (strict)。
4. 问「访问时用的是 https 吗」时，用了 HTTPS 就选 y。

完成后访问 `https://你的域名/<安全入口>/`，输入密码就能聊天。直接打开域名首页会返回 404，这是正常的。

### 5. 检查状态

```bash
sudo nagisa-agent status
```

会实际检查网站、语音、Telegram、QQ 是否可用。⚪ 表示没启用，不是故障。

## 接 Telegram

1. 在 [@BotFather](https://t.me/BotFather) 发 `/newbot`，拿到 token。
2. 新建角色时填上；已有的角色用菜单 3 → 5，选「Telegram + 网页」。
3. 在 Telegram 里打开你的 bot，发 `/start`。
4. 想让她主动找你，发 `/proactive on`。**默认是关闭的。**

| 命令 | 作用 |
|---|---|
| `/status` | 网站、语音、Telegram、QQ 的当前状态 |
| `/proactive on` / `off` / `status` | 主动消息开关。默认每天最多 1 条，23:00–8:00 不打扰，距上次聊天不到 12 小时不发 |
| `/proactive now` | 立刻主动发一条，用来测试 |
| `/location 城市名` | 设置地点，她会知道当地天气 |
| `/lang` | 查看或切换翻译语言 |
| `/memory`、`/forget 编号` | 查看记忆、删除一条长期事实 |
| `/export` | 导出聊天记录 |
| `/exclude`、`/include` | 把某几条消息排除出记忆，或恢复 |
| `/reset confirm` | 清空所有聊天和记忆，**无法恢复** |

bot 只回应你填的那个用户 ID，对其他人不作反应。

## 接 QQ

QQ 通过 [NapCat](https://github.com/NapNeko/NapCatQQ) 登录一个小号，把它当作角色本人。

> **风险**：个人号挂协议端不符合腾讯的用户协议，可能被强制下线、限制功能甚至封号。请只用不重要的小号。

**主动消息要同时接 Telegram**，并在 Telegram 里发过 `/proactive on`。只接 QQ 的话，可以正常聊天，但她不会主动找你。

### NapCat 装在同一台服务器

1. 菜单 3 → 选角色 → 9，填你的大号（允许和她聊天的 QQ）。
2. 「主动消息」保持 `both`，QQ 和 Telegram 两边都会发。
3. 「NapCat 装在哪」选 1，填小号。脚本会用 Docker 装好并自动配置连接。
4. 运行 `sudo docker logs -f napcat`，用登着小号的手机 QQ 扫码。二维码约 2 分钟过期，会自动换新的。扫完按 Ctrl+C 退出日志。
5. 用大号加小号为好友，发一句话试试。

### NapCat 装在另一台机器

内存小的服务器建议这样做。NapCat 会主动连过来，那台机器不用开放端口。

1. 先完成[域名和 HTTPS](#4-配置域名和-https菜单-5)。
2. 同样进入菜单 3 → 9，「NapCat 装在哪」选 2，屏幕上会显示连接地址和 token。
3. 在另一台机器上运行：

   ```bash
   docker run -d --init --name napcat --restart=always \
     -e ACCOUNT=小号QQ号 -e NAPCAT_QUICK_ACCOUNT=小号QQ号 \
     -e NAPCAT_UID=1000 -e NAPCAT_GID=1000 \
     -p 127.0.0.1:6099:6099 \
     -v /opt/napcat/config:/app/napcat/config \
     -v /opt/napcat/qq:/app/.config/QQ \
     mlikiowa/napcat-docker:latest
   ```

   两个 `-v` 和 `NAPCAT_UID` 不要省略，否则重建容器后可能要重新扫码。
4. 用 `docker logs napcat` 里的二维码登录。
5. 在自己电脑上运行 `ssh -L 6099:127.0.0.1:6099 用户名@那台机器`，打开 `http://127.0.0.1:6099/webui`。登录 token 在 NapCat 日志里。
6. 「网络配置」→ 新建「WebSocket 客户端」，填第 2 步显示的 URL 和 Token，消息格式选 `array`，启用并保存。

QQ 里的命令：`/译` 看她上一条的翻译，`/lang on|off` 开关自动附翻译，`/lang zh|en` 切换翻译语言。

## 立绘和背景

把素材放进 `/opt/nagisa-agent/instances/<实例名>/assets/`，目录结构和 `manifest.json` 的写法见 [ASSETS.md](ASSETS.md)。放好后修正权限，再刷新网页：

```bash
sudo chown -R nagisa:nagisa /opt/nagisa-agent/instances/<实例名>/assets
```

素材请从你合法拥有的游戏中自行准备，仅限个人使用，不要再分发。

## 语音

本项目**不提供声音模型**，也没有下载链接。只有确定没有问题之后，才会考虑公开。你需要自己准备 Style-Bert-VITS2（JP-Extra）模型，并确认你有权使用训练用的声音。

每个模型有三个文件：`*.safetensors`、`config.json`、`style_vectors.npy`。

**worker 装在同一台服务器**

1. 把三个文件放进服务用户能读到的目录，例如 `/opt/nagisa-agent/tts/models/<角色>/`。不要放在 `/root` 下。
2. 菜单 4 → 1，按提示安装环境（下载约 1 GB，首次启动再下载约 1.3 GB），然后选角色、填模型路径。
3. 等一两分钟，用 `sudo nagisa-agent status` 看到「语音生成」变绿就好了。

**worker 装在另一台电脑**

worker 会主动连服务器领任务，不需要公网 IP，家里的电脑也行。

1. 在那台电脑上准备 Python 环境，安装 PyTorch（`"torch<2.16"`，2.16 起不兼容），再运行 `pip install "style-bert-vits2==2.5.0" soundfile "transformers<5" "numpy<2"`。
2. 下载本仓库，把 `worker_config.example.json` 复制为 `worker_config.json`。
3. 在服务器上用菜单 4 → 2，把显示的内容填进 `servers`；在 `models` 里填三个文件的路径。有 NVIDIA 显卡可以把 `device` 改成 `cuda`。
4. 运行：

   ```bash
   <SBV2 环境的 python> -E tts_worker.py worker_config.json
   ```

多个角色共用一个 worker 就行：`servers` 和 `models` 各加一项。不要同时开多个 worker，会互相抢 CPU 和内存。

## Windows 本机部署

装在自己的 Windows 10 / 11 电脑上，不需要管理员权限，也不需要域名。Telegram、QQ 和语音都能用，但电脑关机或睡眠时她就不在线。

1. [下载 ZIP](https://github.com/scirpius112411/nagisa-agent/archive/refs/heads/main.zip) 并解压，或者用 `git clone`（以后能直接在菜单里更新）。
2. 双击 `nagisa.bat`。如果 Windows 弹出「已保护你的电脑」，点「更多信息」→「仍要运行」。
3. 选 1 安装运行环境。没有 Python 的话，会问你要不要用 winget 自动安装。
4. 选 2 新建角色，按提示填。最后选择启动，会给出网页地址。

```
   1) 安装 / 更新运行环境   2) 新建角色   3) 修改角色配置   4) 语音
   5) 启动   6) 停止   7) 重启   8) 查看状态   9) 日志 / 网页地址   10) 登录 Windows 时自启
  11) 备份  12) 更新程序  13) 移除一个角色  14) 卸载
```

- 角色在后台运行，关掉菜单窗口不影响。
- **手机访问**：监听范围选 2，同一 Wi-Fi 下的手机就能打开，第一次要在防火墙弹窗里点允许。公共 Wi-Fi 下不要这样用。
- **QQ**：NapCat 要自己[下载](https://github.com/NapNeko/NapCatQQ/releases)，菜单 3 → 7 会显示要填的地址和 token。风险和主动消息的限制见[接 QQ](#接-qq)。
- **语音**：菜单 4 → 1，可以新装环境，也可以用电脑上已有的 Style-Bert-VITS2 环境，然后填声音模型路径。
- 所有数据都在 `local\` 里：素材放 `local\<角色>\assets\`，备份在 `local\_backups\`。
- 也可以直接用命令，例如 `nagisa.bat start ao`、`nagisa.bat status`、`nagisa.bat backup all`。

## 日常管理

```bash
sudo nagisa-agent                  # 打开菜单
sudo nagisa-agent list             # 所有角色和端口
sudo nagisa-agent status           # 各部分的实际状态
sudo nagisa-agent logs ao -f       # 实时日志
sudo nagisa-agent restart ao       # 重启；start / stop 同理，all 表示全部
sudo nagisa-agent backup all       # 备份，不用停服务
sudo nagisa-agent update           # 更新程序并重启，会先备份旧程序
```

备份在 `/var/backups/nagisa-agent/`，里面有 API Key 和聊天记录，别外传。更新不会覆盖你改过的人设。

恢复某个角色的备份（以 `ao` 为例）：

```bash
sudo nagisa-agent stop ao
sudo mkdir -p /tmp/restore
sudo tar -xzf /var/backups/nagisa-agent/ao-<时间>.tar.gz -C /tmp/restore
cd /opt/nagisa-agent/instances/ao
sudo rm -f data/nagisa.db-wal data/nagisa.db-shm
sudo cp /tmp/restore/nagisa.db data/nagisa.db
sudo chown nagisa:nagisa data/nagisa.db
sudo rm -rf /tmp/restore
sudo nagisa-agent start ao
```

## 写自己的角色

复制 `characters/ao` 这样的一个目录，改里面的文件：

| 文件 | 内容 |
|---|---|
| `persona_v2_1.md` | 性格、口吻、说话习惯、情绪反应、禁止事项（必须有） |
| `canon_v2_1.md` | 原作知识：她知道什么、不能剧透什么 |
| `relationship_v2_1.md` | 和用户的关系怎么发展 |
| `agency_v2_1.md` | 主动性：什么话题会多聊、什么时候主动找你 |
| `facts.md`、`summarize_v2_1.md` | 记忆提取和摘要的规则 |
| `proactive_topics.json` | 主动消息的话题池 |

新建角色时，在「模板名或人格文件目录」填这个目录的绝对路径。已有的角色用菜单 3 → 10 更换。缺的 `.md` 文件会用渚的模板补上，记得改成你自己的角色。

## 常见问题

**先运行 `sudo nagisa-agent status`，再看 `sudo nagisa-agent logs <实例名>`。** 大部分问题在这两处就能看出来。

| 现象 | 检查 |
|---|---|
| 打开域名是 404 | 网址要带上安全入口，结尾有 `/` |
| 502 | 主程序没在运行，看日志 |
| 套了 Cloudflare 打不开（521、525、526） | SSL/TLS 模式和源站证书不匹配，见[域名和 HTTPS](#4-配置域名和-https菜单-5) |
| 密码正确却一直回到登录页 | 用 http 访问，却把「访问时用的是 https 吗」选成了 y |
| 发消息后没有回复 | API Key、余额或模型名有问题，日志里有具体报错 |
| 没有立绘 | 检查 `manifest.json`、文件名和权限 |
| 没有语音 | worker 是否在线，角色名和 `models` 里的键是否一致 |
| Telegram 没反应 | 填的用户 ID 是不是你自己的，运行方式是不是「Telegram + 网页」 |
| 她从不主动找你 | 在 Telegram 发 `/proactive on`，再用 `/proactive now` 测试 |
| QQ 掉线 | 先看手机 QQ 有没有安全提示。提示账号有风险时，先在手机上解除限制并正常使用一段时间，不要反复扫码 |

## 安全

- `.env`（API Key、密码哈希）、`worker_config.json`、`data/`（聊天记录）都在 `.gitignore` 里，不会被提交。
- 不要公开安全入口、bot token、QQ 和 worker 的 token。截图或录屏前先打码。
- 网页有随机路径、密码和登录限速三层保护。怀疑泄露时，用菜单 3 改安全入口和密码；改密码会让所有设备下线。
- NapCat 的 6099 端口不要对外开放。
- 你发的内容会传给所选的大模型服务商，请看清它的隐私政策。
