"""渚 / 杏 的语音合成 worker：跑在家里的电脑上，主动去 VPS 领任务，合成 MP3 后回传。

不需要开端口、不需要公网 IP。电脑关机 = 网页自动只显示文字。

用法（Windows，用之前测试装好的 sbv2-venv）：
  set PYTHONPATH=
  <sbv2-venv>\\Scripts\\python.exe -E tts_worker.py worker_config.json
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main(cfg_path: str) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = json.loads(Path(cfg_path).read_text("utf-8"))
    os.environ.setdefault("OPEN_JTALK_DICT_DIR", str(Path(cfg_path).resolve().parent / "data" / "open_jtalk_dic_utf_8-1.11"))
    base = cfg["server"].rstrip("/")             # 例：https://n.example.com/<WEB_SECRET_PATH>
    headers = {"Authorization": f"Bearer {cfg['token']}", "User-Agent": "nagisa-tts-worker/1"}
    params = cfg.get("params", {"noise": 0.4, "noise_w": 0.6, "sdp_ratio": 0.2})

    import numpy as np
    import soundfile as sf
    import torch
    torch.set_num_threads(int(cfg.get("threads") or os.cpu_count() or 2))
    from style_bert_vits2.constants import Languages
    from style_bert_vits2.nlp import bert_models
    from style_bert_vits2.tts_model import TTSModel

    log("加载 BERT…")
    bert_models.load_model(Languages.JP, "ku-nlp/deberta-v2-large-japanese-char-wwm")
    bert_models.load_tokenizer(Languages.JP, "ku-nlp/deberta-v2-large-japanese-char-wwm")
    models = {}
    for name, m in cfg["models"].items():
        tm = TTSModel(model_path=Path(m["model"]), config_path=Path(m["config"]),
                      style_vec_path=Path(m["style_vectors"]), device=cfg.get("device", "cpu"))
        tm.load()
        models[name] = tm
        log(f"模型 {name} 已加载：{Path(m['model']).name}")
    # 预热一次，避免第一句特别慢
    first = next(iter(models.values()))
    first.infer(text="こんにちは。", style="Neutral", **params)
    log("就绪，开始领任务")

    def req(method, url, data=None, timeout=40):
        r = urllib.request.Request(url, data=data, method=method, headers=headers)
        if data is not None:
            r.add_header("Content-Type", "application/octet-stream")
        return urllib.request.urlopen(r, timeout=timeout)

    backoff = 2
    while True:
        try:
            with req("GET", f"{base}/worker/next", timeout=40) as r:
                if r.status == 204:
                    backoff = 2
                    continue
                job = json.loads(r.read())
        except urllib.error.HTTPError as e:
            log("服务器返回", e.code, "（404 多半是令牌或地址不对）")
            time.sleep(min(backoff, 60)); backoff *= 2
            continue
        except Exception as e:               # 网络断了、电脑刚唤醒等
            log("连接失败：", type(e).__name__, e)
            time.sleep(min(backoff, 60)); backoff *= 2
            continue
        backoff = 2

        jid, char, text = job["id"], job["char"], job["text"]
        model = models.get(char)
        t = time.time()
        try:
            if model is None:
                raise KeyError(f"没有角色 {char} 的模型")
            style = job["style"] if job["style"] in model.style2id else "Neutral"
            sr, wav = model.infer(text=text, style=style, style_weight=float(job["weight"]), **params)
            if wav.dtype != np.int16:
                wav = (np.clip(wav, -1, 1) * 32767).astype(np.int16)
            buf = io.BytesIO()
            try:
                sf.write(buf, wav, sr, format="MP3")           # 体积小，手机流量友好
            except Exception:
                buf = io.BytesIO(); sf.write(buf, wav, sr, format="WAV")   # 老版 libsndfile 不支持 MP3
            data, err = buf.getvalue(), ""
        except Exception as e:
            log(f"任务 {jid} 合成失败：", type(e).__name__, e)
            data, err = b"", "?error=1"
        try:
            with req("POST", f"{base}/worker/result/{jid}{err}", data=data or b"x", timeout=30):
                pass
            if data:
                dur = len(wav) / sr
                log(f"#{jid} {char}/{style} {dur:.1f}s 音频，用时 {time.time() - t:.1f}s：{text[:24]}")
        except Exception as e:
            log(f"任务 {jid} 回传失败：", e)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "worker_config.json")
