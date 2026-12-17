# nagisa-agent

给 galgame 角色做的 AI 陪伴：网页端是 VN 风格的对话框（立绘、背景、打字机、语音），也可以接 Telegram。角色有长期记忆、关系状态、情绪（会生气、会慢慢消气）、作息和天气，会主动找你聊天。

仓库里带了四个角色的人设 prompt 作为示例：古河渚、藤林杏（CLANNAD）、空門蒼、久島鴎（Summer Pockets）。换成别的角色只需要换一套 prompt。

> 粉丝作品，与 Key / VisualArts 及任何版权方无关。
> 本仓库**只有程序和自己写的人设 prompt**，不含任何立绘、背景、语音、声音模型、训练数据或游戏原始素材。
> 素材请用你自己合法拥有的游戏自行准备，仅限个人使用，不要再分发。

## 功能

- **对话**：DeepSeek 或任何 OpenAI 兼容接口（Gemini、OpenRouter、本地模型……）。主对话和辅助调用（翻译、表情、情绪评分）可以用不同的服务商，省钱
- **记忆**：长对话自动压缩成摘要和长期事实；会记住你提过的烦心事，过一两天随口问一句
- **情绪**：踩雷会累积怒气，分级反应，随时间和道歉慢慢消退
- **网页端**：VN 式对话框，立绘按表情切换（同一句话里也能换表情，和语音同步），背景按时间段变化，日文原文 + 译文，历史记录、修改上一句重新回答、导出 Markdown
- **语音（可选）**：Style-Bert-VITS2。网页服务器不跑模型，任意一台电脑上的 worker 来领任务合成；一个 worker 可以同时服务多个角色
- **Telegram（可选）**：私聊 bot，主动消息、编辑同步

## 快速开始

### 服务器（Debian / Ubuntu，一键部署）

```bash
git clone https://github.com/<you>/nagisa-agent.git
cd nagisa-agent
sudo bash deploy.sh
```

按提示选角色模板、模型、API Key、网页密码，脚本会装好依赖、生成配置、注册 systemd 服务并启动。1 核 1G 的小 VPS 可以同时跑好几个角色（每个约 60–100MB 内存）。再加一个角色就再运行一次 `sudo bash deploy.sh <名字>`。

部署完用 `nagisa-agent` 管理：

```bash
nagisa-agent list                  # 所有角色、状态、端口
nagisa-agent logs ao -f            # 看日志
sudo nagisa-agent restart ao
sudo nagisa-agent password ao      # 改网页密码
sudo nagisa-agent backup all       # 备份数据库和配置
sudo nagisa-agent update           # git pull + 更新 + 重启（会先备份旧程序）
sudo nagisa-agent worker ao        # 生成语音 worker 的配置片段
nagisa-agent admin ao list         # 查看 / 排除测试消息等，见 nagisa/admin.py
```

网页只监听 127.0.0.1，对外请用 nginx 反代（部署完会打印配置片段），建议套 HTTPS。

### Windows 本机试用

需要 Python 3.10+。在仓库目录打开 PowerShell：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\local.ps1 setup ao
.\local.ps1 start ao
```

同一 Wi-Fi 下的手机也能打开（启动时会打印局域网地址）。

## 素材（可选）

没有素材也能聊，只是没有立绘和背景。格式见 [ASSETS.md](ASSETS.md)。

## 语音（可选）

1. 准备 Style-Bert-VITS2 环境和你自己训练的模型（JP-Extra）。
2. 复制 `worker_config.example.json` 为 `worker_config.json`，填模型路径；`servers` 里每个角色一项（`nagisa-agent worker <名字>` 会给出地址和 token）。
3. 运行：`<sbv2-venv>/bin/python -E tts_worker.py worker_config.json`

worker 主动连服务器，所以放在家里的电脑上也行，不需要公网 IP。

## 写自己的角色

复制 `characters/ao` 这样的一个目录，改里面的文件：

| 文件 | 内容 |
|---|---|
| `persona_v2_1.md` | 性格、口吻、说话习惯、情绪反应、禁止事项 |
| `canon_v2_1.md` | 原作知识：她知道什么、不能剧透什么 |
| `relationship_v2_1.md` | 和用户的关系怎么发展 |
| `agency_v2_1.md` | 主动性：什么话题会多聊、什么时候主动找你 |
| `facts.md` / `summarize_v2_1.md` | 记忆提取和摘要的规则 |
| `proactive_topics.json` | 主动消息的话题池 |

然后部署时选这个目录作模板，或直接改实例里的 `prompts/`。

## 安全

- `.env`（API Key、密码哈希）、`worker_config.json`、`data/`（聊天记录）都在 `.gitignore` 里，不会被提交。
- 网页入口是一段随机路径 + 密码 + 登录限速；改 `WEB_SESSION_SECRET` 可以让所有设备立即下线。
- Telegram 只回应 `ALLOWED_USERS` 里的用户。
