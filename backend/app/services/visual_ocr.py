"""视频课件的本机中英文 OCR。每个视频仅启动一个进程，结束即释放显存。"""
from __future__ import annotations

from collections import Counter
import contextlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import threading

MODEL = "PP-OCRv6 Small"
VERSION = "ppocr-v6-small-1"
MAX_REVIEW_REQUESTS = 2
_DET = "PP-OCRv6_det_small.onnx"
_REC = "PP-OCRv6_rec_small.onnx"
_GPU_DIR = Path(sys.prefix) / "ocr-gpu"
_SLOT = threading.Lock()
_CODE = re.compile(
    r"(?:^|\s)(?:if|elif|else|def|class|for|while|except|try)\b.*[:{]\s*$"
    r"|(?:^|\s)(?:import|return|public|private|const|let|void)\s+[\w.]+[\w\s.,();]*$"
    r"|[<>=!]=|(?:print|range|len|printf|console\.log)\s*\(|^\s*\w+\s*=\s*[\[({]"
)
_FORMULA = re.compile(
    r"[∑∫√∞≈≠≤≥∂∇∏πθΣ∈±⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]|\\(?:frac|sum|int|sqrt)|\b(?:lim|sin|cos|log)\s*[\d(xθ]"
    r"|[a-zA-Z0-9)\]]\s*[=<>^]\s*[-+(\w]|[a-zA-Z]\s*_[{(a-zA-Z0-9]"
)
_DOTS = re.compile(r"[oO○〇]{4,}")


def available() -> bool:
    spec = importlib.util.find_spec("rapidocr")
    if not spec or not spec.origin or getattr(sys, "frozen", False):
        return False
    models = Path(spec.origin).parent / "models"
    return all((models / name).is_file() for name in (_DET, _REC))


def recognize(frames: list[dict]) -> tuple[str, list]:
    """只传本机文件名。独立进程避免 CUDA 版 ONNX 与转写共用的 CPU 版本冲突。"""
    if not available():
        raise ValueError("本机 OCR 未就绪，请安装 requirements-ocr.txt 或在设置中选择完整识别。")
    paths = [str(Path(f["path"]).resolve()) for f in frames]
    with _SLOT:
        for device in (("cuda", "cpu") if (_GPU_DIR / "onnxruntime").is_dir() else ("cpu",)):
            try:
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), device],
                    input=json.dumps(paths), capture_output=True, encoding="utf-8", errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=45 + 10 * len(paths),
                    check=True,
                )
                actual, rows = json.loads(proc.stdout)
                if len(rows) == len(frames):
                    return actual, rows
            except (subprocess.SubprocessError, OSError, ValueError):
                continue
    raise ValueError("本机 OCR 运行失败，未发送画面。请检查本地识别组件或手动切换完整识别。")


def _read_images(paths: list[str], device: str):
    if device == "cuda":
        sys.path.insert(0, str(_GPU_DIR))
    import onnxruntime as ort
    import rapidocr

    gpu = device == "cuda" and "CUDAExecutionProvider" in ort.get_available_providers()
    if gpu and sys.platform == "win32":
        ort.preload_dlls()
    models = Path(rapidocr.__file__).parent / "models"
    # 指定安装包自带的权重，禁止识别过程中临时下载模型。
    engine = rapidocr.RapidOCR(params={
        "Global.log_level": "error", "Global.use_cls": False,
        "Det.model_path": str(models / _DET), "Rec.model_path": str(models / _REC),
        "Det.limit_type": "max", "Det.limit_side_len": 1280 if gpu else 960,
        "Rec.rec_batch_num": 12 if gpu else 6,
        "EngineConfig.onnxruntime.intra_op_num_threads": 2 if gpu else 4,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "EngineConfig.onnxruntime.use_cuda": gpu,
        "EngineConfig.onnxruntime.cuda_ep_cfg.cudnn_conv_algo_search": "HEURISTIC",
        "EngineConfig.onnxruntime.cuda_ep_cfg.gpu_mem_limit": 1024 * 1024 * 1024,
    })
    results = []
    for path in paths:
        out = engine(path)
        results.append([(t.strip(), round(float(s), 3)) for t, s in zip(out.txts or (), out.scores or ()) if t.strip()])
    return ("cuda" if gpu else "cpu"), results


def observations(scout: dict) -> tuple[list[dict], list[dict]]:
    frames = scout["frames"]
    device, pages = recognize(frames)
    notes, difficult = [], []
    # 持续显示的菜单、页眉等只抄录一次。运算式和代码保留每个时刻的版本。
    repeated = Counter(t for lines in pages for t in {t for t, _ in lines})
    seen_labels = set()
    for frame, lines in zip(frames, pages, strict=True):
        texts, symbols = [], []
        unclear = 0
        for text, score in lines:
            if score < 0.9 and _DOTS.fullmatch(text):
                continue
            sensitive = _CODE.search(text) or _FORMULA.search(text)
            if sensitive:
                symbols.append(text)
            if len(text) >= 2 and score < 0.82:
                unclear += 1
            if score < 0.70:
                continue
            if len(lines) >= 20 and not sensitive and repeated[text] >= max(5, len(pages) * 0.7):
                if text in seen_labels:
                    continue
                seen_labels.add(text)
            texts.append(text)
        joined = "\n".join(texts)
        empty = not any(score >= 0.7 for _, score in lines)
        diagram = sum(len(t) for t, _ in lines) < 12 and frame.get("non_face_edge_density", 0) >= 0.08
        risk = 5 * empty + 4 * bool(symbols) + 2 * diagram + min(unclear, 2)
        if risk and (symbols or not frame.get("is_talking_head")):
            difficult.append((risk, tuple(symbols) or joined, frame))
        notes.append({
            "frame_id": frame["id"], "frame_path": frame["rel_path"], "timestamp_ms": frame["timestamp_ms"],
            "screen_text": texts, "needs_detail": bool(risk), "visible_facts": [], "actions": [],
            "shot_notes": [], "inferences": [], "model": MODEL, "engine": "local-ocr",
        })
    # 同一段代码停留多帧只复核一次，操作符或数值一旦变化则视为新版本。
    # 风险相同时优先补足远离已选帧的片段，短时间内的修改也不丢弃。
    selected, seen = [], set()

    def priority(candidate):
        ts = candidate[2]["timestamp_ms"]
        separation = min((abs(ts - f["timestamp_ms"]) for f in selected), default=0)
        return candidate[0], separation

    while difficult and len(selected) < MAX_REVIEW_REQUESTS * 2:
        choice = max(difficult, key=priority)
        difficult.remove(choice)
        _, signature, frame = choice
        if signature and signature in seen:
            continue
        seen.add(signature)
        selected.append(frame)
    scout["stats"].update(ocr_frames=len(notes), ocr_device=device, ocr_model=MODEL, review_requests=0)
    return notes, sorted(selected, key=lambda f: f["timestamp_ms"])


if __name__ == "__main__":
    with contextlib.redirect_stdout(sys.stderr):
        result = _read_images(json.load(sys.stdin), sys.argv[1])
    print(json.dumps(result))
