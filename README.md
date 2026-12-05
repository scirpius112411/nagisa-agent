# nagisa-agent

《CLANNAD》古河渚等角色的 AI 陪伴对话 bot。支持 Telegram 与网页端，带长期记忆、关系状态、主动话题，并且可以外接本地 Style-Bert-VITS2 语音 worker。

> 粉丝作品，与 Key / VisualArts 无关。本仓库**只包含程序和自己写的人设 prompt**，
> 不含任何声音模型、训练数据、立绘、背景或游戏原始素材。素材请自行准备并放到 ssets/ 目录（已加入 gitignore）。

## 结构

| 路径 | 说明 |
|---|---|
| 
agisa/ | 主程序：core（对话逻辑）、memory（长期记忆 / 摘要）、llm（OpenAI 兼容 / DeepSeek）、ot（Telegram）、web + webui/（网页端）、	ts（语音任务队列）、weather |
| 
agisa/prompts/ | 古河渚的人设、世界观、关系、事实提取、摘要 prompt |
| characters/ | 其他角色 prompt（ao / kamome / kyou），用 PROMPTS_DIR 切换 |
| 	ts_worker.py | 本地语音 worker：从网页服务领取任务，用 SBV2 合成后回传 |

## 运行

```bash
python -m venv venv && venv/Scripts/pip install -r requirements.txt
cp .env.example .env              # 填写 LLM_API_KEY 等
python -m nagisa                  # Telegram + 网页
python -m nagisa.webonly          # 只启动网页
```

网页密码哈希由 
agisa.webauth.hash_password() 生成，WEB_SECRET_PATH 填一段随机字符串。

切换角色：改 PROMPTS_DIR=characters/kyou，以及 CHAR_ID / CHAR_NAME / CHAR_SHORT / CHAR_TONE。

### 语音（可选）

需要另外装 Style-Bert-VITS2 环境和你自己的模型。把 worker_config.example.json 复制成 worker_config.json 并填写路径，然后运行：

```bash
<sbv2-venv>/Scripts/python -E tts_worker.py worker_config.json
```

.env 里的 TTS_WORKER_TOKEN 要和 worker 配置里的 	oken 一致。

## 安全

.env、worker_config.json、login.txt、data/（聊天记忆）都不会进仓库，提交前请再确认一遍。