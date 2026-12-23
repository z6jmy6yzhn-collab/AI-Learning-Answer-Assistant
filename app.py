# -*- coding: utf-8 -*-
"""AI 學習答題助手 5.2｜語意理解 + F8 桌面擷取"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

import mss
import requests
from PIL import Image
from pynput import keyboard
import winsound

APP_NAME = "AI 學習答題助手 5.2｜語意理解版"
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "qwen3-vl:4b-instruct"
HOTKEY = keyboard.Key.f8

MAX_IMAGE_SIDE = 1600
JPEG_QUALITY = 84
REQUEST_TIMEOUT = (8, 300)
NUM_CTX = 8192                 # 上下文容量；與 num_predict（輸出上限）不同
MIN_TOKENS = 768
DEFAULT_TOKENS = 1024
MAX_TOKENS = 3072
TOKEN_STEP = 256
# 連續幾次明顯未用滿，才下調記憶值，避免單題太短造成誤降。
LOW_USAGE_GAP = TOKEN_STEP
HOTKEY_DEBOUNCE_SECONDS = 0.65
CAPTURE_HIDE_DELAY_MS = 180
SUBJECTS = ("數學", "國文", "英文", "歷史", "地理", "自然", "其他")

# 分類只輸出一個科目名稱；答案呼叫則只輸出答案，不輸出題型標記。
ANSWER_PROMPT = """你是台灣國中七科的圖片題目理解與解答助手。你的首要任務不是急著作答，而是正確理解出題者真正想問的意思。

請在內部依序完成以下工作，不要把分析過程輸出給使用者：

一、理解人類語言與上下文
- 把整句、前後文、題幹、圖片、表格、圖例及所有選項一起理解，不可只抓單一關鍵字。
- 題目可能有口語、語序不自然、省略、錯別字、標點錯誤或翻譯腔。先依上下文理解最合理的意思，不要因句子不完美就直接誤解。
- 分辨「何者正確／錯誤／不正確／不符合／並非／除了／最不可能／主要原因／最適當」等相反或限制語意，特別留意否定詞、例外詞、程度詞與比較對象。
- 找出題目明確提供的條件、限制、時間、單位、對象、範圍，以及題目要求的答案形式。
- 代名詞（例如它、此地、上述、下列、其）要依上下文找出正確指涉。
- 若題目句子不完整，先利用同一題的上下文和選項補足語意；不可憑空增加題目沒有的條件。

二、確認題目真正要求
- 判斷題目要你選出、排除、比較、計算、解釋、推論、排序或填寫什麼。
- 區分「題目提到的內容」與「題目實際要求回答的內容」。
- 選擇題要逐一理解選項，並確認題目是要找唯一正確項還是錯誤項。
- 長題目先掌握問題句，再回頭核對相關條件，不要被無關敘述帶偏。

三、讀圖與辨識
- 仔細辨認繁體中文、英文、數字、正負號、分數、單位、上下標、圖表、座標、幾何標記及選項順序。
- 不確定的字或符號不可自行當成確定內容；若該資訊會改變答案且無法從上下文判斷，回答「無法辨認」。
- 不可忽略圖片邊緣、題目下方、表格欄位或圖例中的必要條件。

四、作答與核對
- 理解題意後，使用該科正確知識解題。
- 作答前核對答案是否符合題目要求，尤其再次檢查否定詞、例外條件、單位、題號與選項。
- 簡單題直接處理；只有條件多或推理複雜時才增加分析，不要為簡單題過度思考。
- 如果題目本身有歧義，優先依國中教材與上下文採用最合理解讀；若兩種解讀會導致不同答案且無法判斷，回答「題意不明」。

輸出規則：
1. 第一行輸出科目標記：[科目:數學]。科目限數學、國文、英文、歷史、地理、自然、其他。
2. 第二行開始只輸出答案，不輸出分析、理由、步驟或題目重述。
3. 多題依順序作答並保留題號；選擇題只輸出選項代號，除非題目要求完整內容。
4. 看不清楚必要資訊時，該題回答「無法辨認」；題意無法合理判斷時回答「題意不明」，不可猜答案。
5. 答案簡潔，但必須完整回答題目真正要求。
"""


def _data_dir() -> Path:
    """安裝版與 one-file exe 都把可變資料寫到使用者 AppData，不寫入唯讀安裝目錄。"""
    root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "AI 學習答題助手"
    root.mkdir(parents=True, exist_ok=True)
    return root


DATA_DIR = _data_dir()
TOKEN_MEMORY_FILE = DATA_DIR / "token_memory.json"
LOG_FILE = DATA_DIR / "ai_learning_assistant.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")],
)
log = logging.getLogger("ai_learning_assistant")


class RecognitionCancelled(RuntimeError):
    """使用者取消目前辨識。"""


class RetryableAnswerError(RuntimeError):
    """模型答案因輸出上限而不完整，可增加 num_predict 重試。"""


def load_token_memory() -> dict[str, dict[str, int]]:
    """讀取各科 Token 記憶；同時相容舊版只有「科目: 數字」的 JSON。"""
    tokens = {subject: DEFAULT_TOKENS for subject in SUBJECTS}
    low_usage_streak = {subject: 0 for subject in SUBJECTS}
    default_tokens = DEFAULT_TOKENS
    try:
        raw = json.loads(TOKEN_MEMORY_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"tokens": tokens, "low_usage_streak": low_usage_streak,
                    "default_tokens": default_tokens}
        saved_default = raw.get("default_tokens")
        if isinstance(saved_default, int) and not isinstance(saved_default, bool):
            default_tokens = max(MIN_TOKENS, min(MAX_TOKENS,
                                  saved_default // TOKEN_STEP * TOKEN_STEP))

        # 舊格式相容：{"數學": 2304, ...}
        token_values = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else raw
        streak_values = raw.get("low_usage_streak", {})
        for subject in SUBJECTS:
            value = token_values.get(subject)
            if isinstance(value, int) and not isinstance(value, bool):
                tokens[subject] = max(MIN_TOKENS, min(MAX_TOKENS, value // TOKEN_STEP * TOKEN_STEP))
            # 舊版的連續低使用次數欄位保留相容讀取；新版不再要求連續多題才降低。
            low_usage_streak[subject] = 0
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("Token 記憶檔讀取失敗，使用預設值。")
    return {"tokens": tokens, "low_usage_streak": low_usage_streak,
            "default_tokens": default_tokens}


def save_token_memory(memory: dict[str, dict[str, int]]) -> None:
    tokens = memory.get("tokens", {})
    streaks = memory.get("low_usage_streak", {})
    safe_tokens = {
        subject: max(MIN_TOKENS, min(MAX_TOKENS, int(tokens.get(subject, DEFAULT_TOKENS))))
        for subject in SUBJECTS
    }
    safe_streaks = {subject: 0 for subject in SUBJECTS}
    safe_default = max(MIN_TOKENS, min(MAX_TOKENS,
                         int(memory.get("default_tokens", DEFAULT_TOKENS))))
    data = {"tokens": safe_tokens, "low_usage_streak": safe_streaks,
            "default_tokens": safe_default}
    temp = TOKEN_MEMORY_FILE.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(TOKEN_MEMORY_FILE)
    except Exception:
        log.exception("Token 記憶檔儲存失敗。")


def update_token_memory_after_success(
    memory: dict[str, dict[str, int]], subject: str, used_tokens: int, eval_count: Optional[int]
) -> int:
    """成功後依實際生成量立即縮小下次上限；資料不足時不亂改記憶。"""
    if subject not in SUBJECTS:
        return used_tokens
    tokens = memory["tokens"]
    next_limit = used_tokens
    if isinstance(eval_count, int) and not isinstance(eval_count, bool):
        if eval_count <= used_tokens - LOW_USAGE_GAP:
            # 預留 256 Token 緩衝，向上取整到 256 倍數；至少保留 MIN_TOKENS。
            suggested = ((max(0, eval_count) + TOKEN_STEP - 1) // TOKEN_STEP) * TOKEN_STEP + TOKEN_STEP
            next_limit = max(MIN_TOKENS, min(used_tokens, suggested))
            if next_limit < used_tokens:
                log.info("Token memory lowered: subject=%s tokens=%s eval_count=%s",
                         subject, next_limit, eval_count)
    tokens[subject] = next_limit
    memory["default_tokens"] = next_limit
    save_token_memory(memory)
    return next_limit


def make_image_payload() -> str:
    """擷取所有螢幕並縮圖；擷取前由 UI 隱藏懸浮窗。"""
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[0])
        image = Image.frombytes("RGB", shot.size, shot.rgb)
    image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def post_ollama(payload: dict, cancel: threading.Event, holder: list) -> dict:
    if cancel.is_set():
        raise RecognitionCancelled("已取消辨識。")
    response = requests.post(OLLAMA_URL, json=payload, timeout=REQUEST_TIMEOUT, stream=True)
    holder[0] = response
    try:
        if cancel.is_set():
            raise RecognitionCancelled("已取消辨識。")
        response.raise_for_status()
        parts: list[str] = []
        final: Optional[dict] = None
        for line in response.iter_lines():
            if cancel.is_set():
                raise RecognitionCancelled("已取消辨識。")
            if not line:
                continue
            try:
                item = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            content = (item.get("message") or {}).get("content")
            if isinstance(content, str) and content:
                parts.append(content)
            final = item
            if item.get("done"):
                break
        if cancel.is_set():
            raise RecognitionCancelled("已取消辨識。")
        if final is None:
            raise RuntimeError("Ollama 沒有回傳有效內容。")
        final["message"] = dict(final.get("message") or {})
        final["message"]["content"] = "".join(parts).strip()
        return final
    finally:
        try:
            response.close()
        finally:
            if holder[0] is response:
                holder[0] = None


def _base_payload(image: str, prompt: str, num_predict: int) -> dict:
    return {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt, "images": [image]}],
        "stream": True,
        # 啟用 Qwen3 的內部思考通道；思考內容不會放進答案視窗。
        "think": True,
        "keep_alive": "30m",
        "options": {"temperature": 0.1, "num_ctx": NUM_CTX, "num_predict": num_predict},
    }


def extract_subject_marker(data: dict) -> Optional[str]:
    raw = str((data.get("message") or {}).get("content") or "")
    match = re.search(r"^\s*\[科目\s*[:：]\s*(數學|國文|英文|歷史|地理|自然|其他)\s*\]", raw)
    return match.group(1) if match else None


def extract_answer(data: dict) -> str:
    answer = str((data.get("message") or {}).get("content") or "").strip()
    if str(data.get("done_reason", "")).lower() == "length":
        raise RetryableAnswerError("答案達到輸出上限，正在增加 Token 重試。")
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.I | re.S).strip()
    answer = re.sub(r"<\|.*?\|>", "", answer).strip()
    answer = answer.replace("```text", "").replace("```", "").strip()
    # 先移除內部題型標記，再移除可能出現的「答案是」前綴。
    answer = re.sub(r"(?im)^\s*(?:\[?科目\s*[:：]|\[?SUBJECT\s*[:：]).*$", "", answer).strip()
    answer = re.sub(r"^\s*答案(?:是)?[：:]?\s*", "", answer)
    if not answer:
        raise RuntimeError("AI 沒有提供最終答案。")
    return answer


def ask_ollama(image: str, cancel: threading.Event, holder: list, status) -> str:
    """模型單次作答；只有明確因輸出長度截斷才增加 Token。"""
    memory = load_token_memory()
    # 單次請求完成理解、作答與必要核對，不額外呼叫分類或驗證模型。
    # 使用上次成功後調整的全域起始值；若截斷，只在明確 length 時逐步增加。
    current_tokens = max(MIN_TOKENS, min(MAX_TOKENS,
                         int(memory.get("default_tokens", DEFAULT_TOKENS))))

    while True:
        if cancel.is_set():
            raise RecognitionCancelled()
        status(f"正在辨識題目……（輸出上限 {current_tokens} Token）")
        payload = _base_payload(image, ANSWER_PROMPT, current_tokens)
        try:
            data = post_ollama(payload, cancel, holder)
            if cancel.is_set():
                raise RecognitionCancelled()
            answer_marker = extract_subject_marker(data)
            answer = extract_answer(data)
            # 作答回傳的科目標記直接用於記憶，不再先額外呼叫一次模型分類。
            if answer_marker in SUBJECTS:
                eval_count = data.get("eval_count")
                next_limit = update_token_memory_after_success(
                    memory, answer_marker, current_tokens, eval_count
                )
                log.info("Saved token memory: subject=%s used=%s next_limit=%s eval_count=%s",
                         answer_marker, current_tokens, next_limit, eval_count)
            else:
                log.warning("Missing/invalid subject marker; token memory not updated.")
            log.info("Ollama completed: subject=%s limit=%s eval_count=%s done_reason=%s",
                     answer_marker or "unknown", current_tokens, data.get("eval_count"),
                     data.get("done_reason"))
            return answer
        except RecognitionCancelled:
            raise
        except RetryableAnswerError as exc:
            if current_tokens >= MAX_TOKENS:
                raise RuntimeError(
                    f"答案仍然不完整，已達最高輸出上限 {MAX_TOKENS} Token。請確認題目畫面完整，或分開辨識。"
                ) from exc
            next_tokens = min(MAX_TOKENS, current_tokens + TOKEN_STEP)
            status(f"答案可能被截斷，正在增加 Token：{current_tokens} → {next_tokens}……")
            current_tokens = next_tokens
            if cancel.wait(0.25):
                raise RecognitionCancelled()
        except requests.exceptions.Timeout as exc:
            raise RuntimeError("等待本機 AI 回應逾時，請稍後再試。") from exc
        except requests.exceptions.ConnectionError as exc:
            raise RuntimeError("無法連線到 Ollama，請確認 Ollama 正在執行。") from exc
        except requests.exceptions.HTTPError as exc:
            detail = exc.response.text[:350] if exc.response is not None else ""
            log.exception("Ollama HTTP error: %s", detail)
            low = detail.lower()
            if "memory" in low or "allocate" in low:
                raise RuntimeError("電腦記憶體不足，Ollama 無法載入模型或上下文。請關閉其他大型程式後再試。") from exc
            code = exc.response.status_code if exc.response is not None else "?"
            raise RuntimeError(f"Ollama API 發生錯誤（HTTP {code}）。") from exc


class AnswerOverlay:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        self.closing = False
        self.cancel_event: Optional[threading.Event] = None
        self.response_holder = [None]
        self.generation = 0
        self.last_hotkey = 0.0
        self.sound_enabled = True
        self.listener: Optional[keyboard.Listener] = None
        self._build_window()
        self.root.after(80, self._poll_events)
        self._start_hotkey_listener()

    def _build_window(self):
        self.root.title(APP_NAME)
        self.root.geometry("520x500")
        self.root.minsize(460, 420)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#f3f6fb")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        top = tk.Frame(self.root, bg="#173b70", height=54)
        top.pack(fill="x")
        top.pack_propagate(False)
        tk.Label(top, text="AI 學習答題助手", bg="#173b70", fg="white",
                 font=("Microsoft JhengHei UI", 17, "bold")).pack(side="left", padx=18, pady=8)
        self.sound_button = tk.Button(top, text="🔔 提示音：開", command=self.toggle_sound,
                                      bg="#244d82", fg="white", bd=0, padx=10, pady=5)
        self.sound_button.pack(side="right", padx=8, pady=8)
        body = tk.Frame(self.root, bg="#f3f6fb", padx=22, pady=17)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="切換到題目畫面，按 F8 或下方按鈕。", bg="#f3f6fb", fg="#52647c",
                 font=("Microsoft JhengHei UI", 10)).pack(anchor="w", pady=(0, 12))
        self.start_button = tk.Button(body, text="開始辨識題目（F8）", command=self.start_capture,
                                       bg="#2474d8", fg="white", bd=0,
                                       font=("Microsoft JhengHei UI", 16, "bold"), pady=14)
        self.start_button.pack(fill="x", pady=(0, 9))
        row = tk.Frame(body, bg="#f3f6fb")
        row.pack(fill="x", pady=(0, 10))
        self.cancel_button = tk.Button(row, text="停止辨識", command=self.cancel_recognition,
                                       state="disabled", padx=12, pady=6)
        self.cancel_button.pack(side="left")
        tk.Button(row, text="檢查 AI 環境", command=self.check_environment,
                  padx=12, pady=6).pack(side="right")
        status_card = tk.Frame(body, bg="#e8f0fb", padx=12, pady=9)
        status_card.pack(fill="x", pady=(0, 10))
        tk.Label(status_card, text="目前狀態", bg="#e8f0fb", fg="#45617f",
                 font=("Microsoft JhengHei UI", 9, "bold")).pack(anchor="w")
        self.status = tk.Label(status_card, text="準備就緒", bg="#e8f0fb", fg="#173b70",
                               font=("Microsoft JhengHei UI", 10, "bold"), anchor="w",
                               justify="left", wraplength=450)
        self.status.pack(fill="x", pady=3)
        result = tk.Frame(body, bg="white", highlightthickness=1, highlightbackground="#dbe3ef", padx=10, pady=9)
        result.pack(fill="both", expand=True)
        tk.Label(result, text="最終答案（可捲動）", bg="white", fg="#45617f",
                 font=("Microsoft JhengHei UI", 10, "bold")).pack(anchor="w")
        text_frame = tk.Frame(result, bg="white")
        text_frame.pack(fill="both", expand=True, pady=(6, 0))
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.answer = tk.Text(text_frame, wrap="word", font=("Microsoft JhengHei UI", 13),
                              bg="white", fg="#172b4d", relief="flat", padx=4, pady=5,
                              yscrollcommand=scrollbar.set, state="disabled")
        self.answer.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.answer.yview)
        self.set_answer("答案會顯示在這裡。")
        tk.Label(body, text="本機 AI：Qwen3-VL:4B-Instruct　｜　5.2 語意理解　｜　F8",
                 bg="#f3f6fb", fg="#7a8799", font=("Microsoft JhengHei UI", 8)).pack(fill="x", pady=(6, 0))
        top.bind("<ButtonPress-1>", self._drag_start)
        top.bind("<B1-Motion>", self._drag_move)
        self.root.after(700, self.check_environment)

    def set_answer(self, value: str):
        self.answer.config(state="normal")
        self.answer.delete("1.0", "end")
        self.answer.insert("1.0", str(value))
        self.answer.config(state="disabled")
        self.answer.yview_moveto(0)

    def toggle_sound(self):
        self.sound_enabled = not self.sound_enabled
        self.sound_button.config(text="🔔 提示音：開" if self.sound_enabled else "🔕 提示音：關")

    def _drag_start(self, event):
        self.drag_x = event.x_root - self.root.winfo_x()
        self.drag_y = event.y_root - self.root.winfo_y()

    def _drag_move(self, event):
        self.root.geometry(f"+{event.x_root-self.drag_x}+{event.y_root-self.drag_y}")

    def _start_hotkey_listener(self):
        try:
            self.listener = keyboard.Listener(on_press=self._key_press)
            self.listener.daemon = True
            self.listener.start()
        except Exception:
            log.exception("F8 listener failed")
            self.status.config(text="F8 快捷鍵啟動失敗，請使用畫面按鈕。")

    def _key_press(self, key):
        if key == HOTKEY and time.monotonic() - self.last_hotkey > HOTKEY_DEBOUNCE_SECONDS:
            self.last_hotkey = time.monotonic()
            self.events.put(("trigger", None, ""))

    def check_environment(self):
        self.status.config(text="正在檢查 Ollama 與模型……")
        threading.Thread(target=self._health_worker, daemon=True).start()

    def _health_worker(self):
        try:
            response = requests.get("http://localhost:11434/api/tags", timeout=5)
            response.raise_for_status()
            models = [m.get("name", "").lower() for m in response.json().get("models", [])]
            found = any(name.split(":")[0] == MODEL.split(":")[0] and "4b" in name for name in models)
            message = "AI 已準備完成，可以開始辨識。" if found else "Ollama 已啟動，但找不到 qwen3-vl:4b 模型。"
        except Exception:
            message = "尚未連上 Ollama，請確認 Ollama 正在執行。"
        self.events.put(("health", None, message))

    def start_capture(self):
        if self.busy:
            self.status.config(text="正在處理上一題，請稍候。")
            self.show()
            return
        self.generation += 1
        generation = self.generation
        cancel = threading.Event()  # 每次辨識建立獨立取消事件
        holder = [None]
        self.cancel_event = cancel
        self.response_holder = holder
        self.busy = True
        self.start_button.config(state="disabled")
        self.cancel_button.config(state="normal")
        self.status.config(text="正在擷取畫面……")
        self.set_answer("正在準備辨識……")
        self.root.withdraw()
        self.root.after(CAPTURE_HIDE_DELAY_MS, lambda: self._capture(generation, cancel, holder))

    def _capture(self, generation, cancel, holder):
        if self.closing or generation != self.generation or cancel.is_set():
            return
        def worker():
            try:
                image = make_image_payload()
                if not cancel.is_set():
                    self.events.put(("captured", generation, image))
            except Exception as exc:
                self.events.put(("error", generation, f"擷取畫面失敗：{exc}"))
        threading.Thread(target=worker, daemon=True).start()

    def _poll_events(self):
        if self.closing:
            return
        try:
            while True:
                kind, generation, value = self.events.get_nowait()
                if kind == "trigger":
                    self.start_capture()
                    continue
                if kind == "health":
                    self.status.config(text=value)
                    continue
                if generation != self.generation:
                    continue
                if kind == "captured":
                    self.show()
                    self.status.config(text="正在讀取題目並解題……")
                    self.set_answer("本機 AI 正在辨識題目，請稍候。")
                    cancel, holder = self.cancel_event, self.response_holder
                    threading.Thread(target=self._solve, args=(value, cancel, holder, generation), daemon=True).start()
                elif kind == "answer":
                    self.set_answer(value)
                    self.status.config(text="完成｜再次按 F8 可辨識下一題")
                    self._finish()
                    if self.sound_enabled:
                        threading.Thread(target=self._beep, daemon=True).start()
                elif kind == "error":
                    self.set_answer(value)
                    self.status.config(text="處理失敗｜請查看錯誤訊息")
                    self._finish()
                elif kind == "status":
                    self.status.config(text=value)
        except queue.Empty:
            pass
        self.root.after(80, self._poll_events)

    def _solve(self, image, cancel, holder, generation):
        try:
            answer = ask_ollama(image, cancel, holder,
                                lambda message: self.events.put(("status", generation, message)))
            if not cancel.is_set():
                self.events.put(("answer", generation, answer))
        except RecognitionCancelled:
            pass
        except Exception as exc:
            log.exception("Recognition failed")
            if not cancel.is_set():
                self.events.put(("error", generation, str(exc)[:500]))

    def _finish(self):
        self.busy = False
        self.cancel_event = None
        self.response_holder = [None]
        self.start_button.config(state="normal")
        self.cancel_button.config(state="disabled")
        self.show()

    def cancel_recognition(self):
        if not self.busy or self.cancel_event is None:
            return
        cancel = self.cancel_event
        cancel.set()
        self.generation += 1  # 丟棄舊工作晚到的 UI 訊息
        response = self.response_holder[0]
        if response is not None:
            try:
                response.close()
            except Exception:
                log.exception("Close response failed")
        self.busy = False
        self.cancel_event = None
        self.response_holder = [None]
        self.start_button.config(state="normal")
        self.cancel_button.config(state="disabled")
        self.status.config(text="已取消，可以再次辨識。")
        self.set_answer("這次辨識已取消。")
        self.show()

    def _beep(self):
        try:
            winsound.Beep(880, 130)
            winsound.Beep(1175, 180)
        except Exception:
            log.exception("Beep failed")

    def show(self):
        if not self.closing:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()

    def close(self):
        self.closing = True
        if self.cancel_event:
            self.cancel_event.set()
        response = self.response_holder[0]
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        if self.listener:
            self.listener.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    AnswerOverlay(root)
    root.mainloop()


if __name__ == "__main__":
    main()
