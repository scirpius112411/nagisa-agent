# 素材格式

放在实例的 `assets/` 目录下（服务器：`/opt/nagisa-agent/instances/<名字>/assets/`；本机：`local\<名字>\assets\`）。
素材请从你自己合法拥有的游戏中提取，仅限个人使用。

```
assets/
├── sprites/
│   ├── manifest.json
│   ├── uniform/            # 一套服装一个目录
│   │   ├── normal_1.webp
│   │   └── smile_1.webp
│   └── casual/
│       └── ...
└── bg/
    ├── manifest.json
    ├── school_day.webp
    └── ...
```

## sprites/manifest.json

```json
{
  "sets": {
    "uniform": {
      "bbox": [356, 73, 573, 887],
      "sprites": {
        "normal_1":  {"expr": "normal", "face": "front"},
        "smile_1":   {"expr": "smile"},
        "angry_2":   {"expr": "angry", "intensity": 2}
      }
    },
    "casual": { "bbox": [356, 73, 573, 887], "sprites": { "...": {"expr": "normal", "face": "front"} } }
  },
  "outfits": { "rotation": [["uniform"], ["casual"]] }
}
```

- `expr` 取值：`normal smile happy shy worried sad serious surprised angry`。每种至少准备一张，缺的会退回 `normal`。
- `bbox`：立绘里人物所在区域 `[x, y, 宽, 高]`（像素），用来缩放和对齐，让脸落在对话框上方。
- `face: "front"`：正脸的 normal，用作兜底。
- `intensity: 2`：更激动的怒气立绘，怒气最高级时优先用。
- `outfits.rotation`：每天按日期轮换服装；不写的话按「工作日白天穿 uniform，其余时间 casual」。
- `fallback`（可选）：某个表情没有立绘时按顺序找替代，例如 `"smile": [{"expr": "normal", "name": "cgng10"}, {"expr": "happy", "intensity": 1}]`；`name` 按前缀匹配，其他字段按相等匹配。
- 图片推荐 webp，透明背景。

## bg/manifest.json

```json
{
  "backgrounds": {
    "school_day":  {"file": "school_day.webp"},
    "street_eve":  {"file": "street_eve.webp"},
    "room_night":  {"file": "room_night.webp"}
  },
  "schedule": {
    "weekday": { "morning": ["school_day"], "day": ["school_day"], "evening": ["street_eve"], "night": ["room_night"] },
    "weekend": { "morning": ["street_eve"], "day": ["street_eve"], "evening": ["street_eve"], "night": ["room_night"] }
  }
}
```

时段：morning 6–10 点、day 10–16 点、evening 16–19 点、night 其余。同一天同一时段的背景固定，不会每次刷新都换。
