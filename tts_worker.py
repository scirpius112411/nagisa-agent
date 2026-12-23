"""语音合成 worker（多角色、多服务器版）：主动去 VPS 领任务，合成后回传。

一个进程只加载一份 BERT 和所有角色模型；每个网页实例一个轮询线程，
合成在单一工作线程里排队执行——多个角色不会抢 CPU、也不会各占一份 BERT 内存。

worker_config.json 兼容旧写法（"server" + "token"），新写法：
  "servers": [
    {"name": "nagisa", "server": "https://…/<secret>", "token": "…"},
    {"name": "ao",     "server": "https://…/<secret>", "token": "…"}
  ],
  "models": {"nagisa": {...}, "ao": {...}}
任务里的 char 字段决定用哪个模型，所以一个网页实例也可以用多个模型。
"""
from __future__ import annotations

import io
import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def ascii_dict() -> None:
    """Windows：Open JTalk 的 C 库打不开含中文 / 日文的路径，这时把词典复制到纯英文目录（约 100MB，只做一次）。"""
    import importlib.util
    import shutil
    spec = importlib.util.find_spec("pyopenjtalk")
    src = next(Path(spec.origin).parent.glob("open_jtalk_dic*"), None) if spec and spec.origin else None
    if src is None or str(src).isascii() or os.environ.get("OPEN_JTALK_DICT_DIR"):
        return
    for root in (os.environ.get("PROGRAMDATA"), os.environ.get("PUBLIC"), src.anchor):
        if not root or not root.isascii():
            continue
        dst = Path(root) / "nagisa-agent" / src.name
        try:
            if not (dst / "sys.dic").is_file() or (dst / "sys.dic").stat().st_size != (src / "sys.dic").stat().st_size:
                log(f"路径里有非英文字符，把日语词典复制到 {dst}")
                shutil.copytree(src, dst, dirs_exist_ok=True)
            os.environ["OPEN_JTALK_DICT_DIR"] = str(dst)
            return
        except OSError as e:
            log(f"复制到 {dst} 失败：{type(e).__name__}")
    log("找不到纯英文目录放日语词典，请把程序移到路径只有英文的文件夹")


def main(cfg_path: str) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = json.loads(Path(cfg_path).read_text("utf-8"))
    dic = Path(cfg_path).resolve().parent / "data" / "open_jtalk_dic_utf_8-1.11"
    if dic.is_dir():                # 没有就用 pyopenjtalk 自带的词典
        os.environ.setdefault("OPEN_JTALK_DICT_DIR", str(dic))
    elif os.name == "nt":
        ascii_dict()
    servers = cfg.get("servers") or [{"name": "default", "server": cfg["server"], "token": cfg["token"]}]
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
    next(iter(models.values())).infer(text="こんにちは。", style="Neutral", **params)

    jobs: queue.Queue = queue.Queue()

    def make_req(srv):
        base = srv["server"].rstrip("/")
        headers = {"Authorization": f"Bearer {srv['token']}", "User-Agent": "nagisa-tts-worker/2"}

        def req(method, path, data=None, timeout=40):
            r = urllib.request.Request(base + path, data=data, method=method, headers=headers)
            if data is not None:
                r.add_header("Content-Type", "application/octet-stream")
            return urllib.request.urlopen(r, timeout=timeout)
        return req

    def poller(srv):
        """每个网页实例一个线程：领到任务放进共享队列，等这条合成完再领下一条。"""
        req, name, backoff = make_req(srv), srv["name"], 2
        while True:
            try:
                with req("GET", "/worker/next", timeout=40) as r:
                    if r.status == 204:
                        backoff = 2
                        continue
                    job = json.loads(r.read())
            except urllib.error.HTTPError as e:
                log(f"[{name}] 服务器返回", e.code, "（404 多半是令牌或地址不对）")
                time.sleep(min(backoff, 60)); backoff *= 2
                continue
            except Exception as e:
                log(f"[{name}] 连接失败：", type(e).__name__, e)
                time.sleep(min(backoff, 60)); backoff *= 2
                continue
            backoff = 2
            done = threading.Event()
            jobs.put((name, req, job, done))
            done.wait()

    for srv in servers:
        threading.Thread(target=poller, args=(srv,), daemon=True, name=f"poll-{srv['name']}").start()
    log(f"就绪，轮询 {len(servers)} 个实例：{', '.join(s['name'] for s in servers)}")

    while True:                                   # 唯一的合成线程：一次只合成一条
        name, req, job, done = jobs.get()
        jid, char, text = job["id"], job["char"], job["text"]
        model, t, style, marks = models.get(char), time.time(), "?", ""
        try:
            if model is None:
                raise KeyError(f"没有角色 {char} 的模型")
            def synth(tx, st, w):
                st = st if st in model.style2id else "Neutral"
                sr_, wv = model.infer(text=tx, style=st, style_weight=float(w), **params)
                if wv.dtype != np.int16:
                    wv = (np.clip(wv, -1, 1) * 32767).astype(np.int16)
                return sr_, wv, st
            marks = ""
            parts = job.get("parts") or []
            if len(parts) > 1:                    # 句中换表情：每段用自己的语气合成，拼起来并记下每段起点
                chunks, starts, sr, pos = [], [], None, 0
                for i, pt in enumerate(parts):
                    sr_, wv, st = synth(pt["text"], pt["style"], pt["weight"])
                    sr = sr or sr_
                    if i:
                        gap = np.zeros(int(sr * 0.06), dtype=np.int16)
                        chunks.append(gap); pos += len(gap)
                    starts.append(pos / sr); chunks.append(wv); pos += len(wv)
                    style = st if i == 0 else f"{style}>{st}"
                wav = np.concatenate(chunks)
                marks = ",".join(f"{x:.3f}" for x in starts)
            else:
                sr, wav, style = synth(text, job["style"], job["weight"])
            buf = io.BytesIO()
            try:
                sf.write(buf, wav, sr, format="MP3")
            except Exception:
                buf = io.BytesIO(); sf.write(buf, wav, sr, format="WAV")
            data, err = buf.getvalue(), ""
        except Exception as e:
            log(f"[{name}] 任务 {jid} 合成失败：", type(e).__name__, e)
            data, err = b"", "?error=1"
        try:
            q = err or (f"?marks={marks}" if data and marks else "")
            with req("POST", f"/worker/result/{jid}{q}", data=data or b"x", timeout=30):
                pass
            if data:
                log(f"[{name}] #{jid} {char}/{style} {len(wav) / sr:.1f}s 音频，用时 {time.time() - t:.1f}s：{text[:24]}")
        except Exception as e:
            log(f"[{name}] 任务 {jid} 回传失败：", e)
        finally:
            done.set()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "worker_config.json")
