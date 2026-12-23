# -*- coding: utf-8 -*-
"""AI 學習答題助手 4.0｜F8 擷取桌面 → Ollama Qwen3-VL:4B → 答案視窗"""
from __future__ import annotations

import base64
import io
import json
import logging
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk
import winsound
from logging.handlers import RotatingFileHandler

import mss
import requests
from PIL import Image
from pynput import keyboard

APP_NAME = "AI 學習答題助手 4.0"
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "qwen3-vl:4b"
HOTKEY = keyboard.Key.f8

MAX_IMAGE_SIDE = 1600
JPEG_QUALITY = 84
REQUEST_TIMEOUT = (8, 300)
MAX_RETRIES = 1
# 讀取容量與輸出容量分開設定；較高容量會增加記憶體需求。
NUM_CTX = 8192
FIRST_MAX_TOKENS = 2048
RETRY_MAX_TOKENS = 3072
HOTKEY_DEBOUNCE_SECONDS = 0.65

PROMPT = """你是繁體中文國中學習答題助手。請仔細閱讀圖片中可見的題目，包含題幹、圖表、數字、單位及所有選項。
先確認題目要求，再逐項讀取必要條件，檢查計算與答案是否符合題意。
請用繁體中文回答。一般題目請給出正確答案，並附上簡短、清楚的解題理由或計算步驟，讓學生能理解。
數學題請列出必要算式並核對結果；閱讀題請依文章內容作答；選擇題請寫出選項代號及選項內容。
若圖片有多題，請依序分題回答。不要自行補造看不清楚的文字、數字或選項；若關鍵內容確實無法辨認，清楚指出哪個部分看不清楚，不要猜測。
只輸出最終答案，不要解釋、不要理由、不要步驟、不要分析。簡潔直接回答。。"""

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[RotatingFileHandler("ai_learning_assistant.log", maxBytes=1_000_000,
                                  backupCount=2, encoding="utf-8"),
              logging.StreamHandler()],
)
log = logging.getLogger("ai_learning_assistant")


class RecognitionCancelled(RuntimeError):
    pass


class RetryableAnswerError(RuntimeError):
    pass


def make_image_payload() -> str:
    """擷取所有螢幕並縮圖；擷取前會先隱藏本程式視窗。"""
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[0])
        image = Image.frombytes("RGB", shot.size, shot.rgb)
    image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def post_ollama(payload: dict, cancel: threading.Event, holder: list) -> dict:
    response = requests.post(OLLAMA_URL, json=payload, timeout=REQUEST_TIMEOUT,
                             stream=True)
    holder[0] = response
    try:
        response.raise_for_status()
        parts, final = [], None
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
            if isinstance(content, str):
                parts.append(content)
            final = item
            if item.get("done"):
                break
        if final is None:
            raise RetryableAnswerError("AI 沒有回傳有效內容。")
        final["message"] = dict(final.get("message") or {})
        final["message"]["content"] = "".join(parts).strip()
        return final
    finally:
        response.close()
        holder[0] = None


def extract_answer(data: dict) -> str:
    answer = str((data.get("message") or {}).get("content") or "").strip()
    if str(data.get("done_reason", "")).lower() == "length":
        raise RetryableAnswerError("AI 回答達到長度上限，準備增加輸出額度重試。")
    answer = re.sub(r"<think>.*?</think>", "", answer,
                    flags=re.I | re.S).strip()
    answer = answer.replace("```", "").strip()
    answer = re.sub(r"^\s*(答案是|答案：|答案:)\s*", "", answer)
    if not answer:
        raise RetryableAnswerError("AI 沒有提供答案。")
    # 不再限制 500 字；保留完整串流回覆。
    return answer


def ask_ollama(image: str, cancel: threading.Event, holder: list,
               status) -> str:
    last_error = "辨識失敗，請再試一次。"
    for attempt in range(MAX_RETRIES + 1):
        if cancel.is_set():
            raise RecognitionCancelled()
        if attempt:
            status("第一次回答不完整，正在增加輸出容量重試……")
            if cancel.wait(0.8):
                raise RecognitionCancelled()
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": PROMPT, "images": [image]}],
            "stream": True,
            "think": False,
            "keep_alive": "30m",
            "options": {
                "temperature": 0.1,
                "num_ctx": NUM_CTX,
                "num_predict": FIRST_MAX_TOKENS if attempt == 0 else RETRY_MAX_TOKENS,
            },
        }
        try:
            data = post_ollama(payload, cancel, holder)
            if cancel.is_set():
                raise RecognitionCancelled()
            answer = extract_answer(data)
            log.info("Ollama done_reason=%s", data.get("done_reason"))
            return answer
        except RecognitionCancelled:
            raise
        except requests.exceptions.Timeout:
            last_error = "等待本機 AI 回應逾時，請稍後重試。"
            log.warning(last_error)
        except requests.exceptions.ConnectionError:
            last_error = "連不上 Ollama，請確認 Ollama 正在執行。"
            log.warning(last_error)
        except requests.exceptions.HTTPError as exc:
            detail = ""
            if exc.response is not None:
                detail = exc.response.text[:500]
            log.exception("Ollama HTTP error: %s", detail)
            low = detail.lower()
            if "memory" in low or "allocate" in low:
                raise RuntimeError(
                    "電腦記憶體不足，無法載入目前的 AI 上下文容量。"
                    "請關閉其他大型程式，或將 NUM_CTX 從 8192 降為 4096。"
                ) from exc
            if "context" in low or "token" in low:
                raise RuntimeError(
                    "AI 回報上下文／Token 容量不足。可先將 NUM_CTX 調至 4096，"
                    "並確認模型已更新。"
                ) from exc
            code = exc.response.status_code if exc.response is not None else "?"
            raise RuntimeError(f"Ollama API 發生錯誤（HTTP {code}）：{detail[:180]}") from exc
        except RetryableAnswerError as exc:
            last_error = str(exc)
            log.warning(last_error)
        except Exception:
            log.exception("Unexpected recognition error")
            raise
    raise RuntimeError(last_error)


class AnswerOverlay:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.busy = False
        self.closing = False
        self.cancel_event = None
        self.response_holder = [None]
        self.generation = 0
        self.last_hotkey = 0.0
        self.sound_enabled = True
        self.listener = None
        self._build()
        self.root.after(80, self._poll)
        self._start_hotkey()

    def _build(self):
        self.root.title(APP_NAME)
        self.root.geometry("540x540")
        self.root.minsize(460, 420)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#f3f6fb")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        top = tk.Frame(self.root, bg="#173b70", height=52)
        top.pack(fill="x")
        top.pack_propagate(False)
        tk.Label(top, text="AI 學習答題助手", bg="#173b70", fg="white",
                 font=("Microsoft JhengHei UI", 17, "bold")).pack(
                     side="left", padx=16, pady=8)
        self.sound_btn = tk.Button(top, text="🔔 提示音：開",
                                   command=self.toggle_sound, bd=0,
                                   bg="#244d82", fg="white", padx=10, pady=5)
        self.sound_btn.pack(side="right", padx=8)

        body = tk.Frame(self.root, bg="#f3f6fb", padx=20, pady=16)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="切換到題目畫面，按 F8 或下方按鈕。",
                 bg="#f3f6fb", fg="#52647c",
                 font=("Microsoft JhengHei UI", 10)).pack(anchor="w", pady=(0, 12))
        self.start_btn = tk.Button(
            body, text="開始辨識題目（F8）", command=self.start_capture,
            bg="#2474d8", fg="white", activebackground="#185eae",
            bd=0, font=("Microsoft JhengHei UI", 16, "bold"), pady=13)
        self.start_btn.pack(fill="x", pady=(0, 8))
        row = tk.Frame(body, bg="#f3f6fb")
        row.pack(fill="x", pady=(0, 10))
        self.cancel_btn = tk.Button(row, text="停止辨識",
                                    command=self.cancel_recognition,
                                    state="disabled", padx=12, pady=6)
        self.cancel_btn.pack(side="left")
        tk.Button(row, text="檢查 AI 環境", command=self.check_environment,
                  padx=12, pady=6).pack(side="right")

        status_card = tk.Frame(body, bg="#e8f0fb", padx=12, pady=9)
        status_card.pack(fill="x", pady=(0, 10))
        tk.Label(status_card, text="目前狀態", bg="#e8f0fb", fg="#45617f",
                 font=("Microsoft JhengHei UI", 9, "bold")).pack(anchor="w")
        self.status = tk.Label(status_card, text="準備就緒",
                               bg="#e8f0fb", fg="#173b70",
                               font=("Microsoft JhengHei UI", 10, "bold"),
                               anchor="w", justify="left", wraplength=460)
        self.status.pack(fill="x", pady=3)

        result = tk.Frame(body, bg="white", highlightthickness=1,
                          highlightbackground="#dbe3ef", padx=10, pady=9)
        result.pack(fill="both", expand=True)
        tk.Label(result, text="完整辨識結果（可捲動）", bg="white",
                 fg="#45617f", font=("Microsoft JhengHei UI", 10, "bold")
                 ).pack(anchor="w")
        text_frame = tk.Frame(result, bg="white")
        text_frame.pack(fill="both", expand=True, pady=(6, 0))
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.answer = tk.Text(
            text_frame, wrap="word", font=("Microsoft JhengHei UI", 13),
            bg="white", fg="#172b4d", relief="flat", padx=4, pady=5,
            yscrollcommand=scrollbar.set, state="disabled")
        self.answer.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.answer.yview)
        self.set_answer("答案會顯示在這裡。長答案可使用右側捲動條查看。")

        tk.Label(body, text="本機 AI：Qwen3-VL:4B　｜　快捷鍵：F8",
                 bg="#f3f6fb", fg="#7a8799",
                 font=("Microsoft JhengHei UI", 8)).pack(fill="x", pady=(6, 0))
        top.bind("<ButtonPress-1>", self._drag_start)
        top.bind("<B1-Motion>", self._drag_move)
        self.root.after(700, self.check_environment)

    def set_answer(self, text):
        self.answer.config(state="normal")
        self.answer.delete("1.0", "end")
        self.answer.insert("1.0", str(text))
        self.answer.config(state="disabled")
        self.answer.yview_moveto(0)

    def toggle_sound(self):
        self.sound_enabled = not self.sound_enabled
        self.sound_btn.config(text="🔔 提示音：開" if self.sound_enabled else "🔕 提示音：關")

    def _drag_start(self, event):
        self.drag_x = event.x_root - self.root.winfo_x()
        self.drag_y = event.y_root - self.root.winfo_y()

    def _drag_move(self, event):
        self.root.geometry(f"+{event.x_root-self.drag_x}+{event.y_root-self.drag_y}")

    def _start_hotkey(self):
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
            r = requests.get("http://localhost:11434/api/tags", timeout=5)
            r.raise_for_status()
            models = [m.get("name", "").lower() for m in r.json().get("models", [])]
            ok = any(n.split(":")[0] == MODEL.split(":")[0] and "4b" in n for n in models)
            msg = "AI 已準備完成，可以開始辨識。" if ok else "Ollama 已啟動，但找不到 qwen3-vl:4b 模型。"
        except Exception:
            msg = "尚未連上 Ollama，請確認 Ollama 已啟動。"
        self.events.put(("health", None, msg))

    def start_capture(self):
        if self.busy:
            self.status.config(text="正在處理上一題，請稍候。")
            self.show()
            return
        self.generation += 1
        gen = self.generation
        self.cancel_event = threading.Event()
        self.response_holder = [None]
        self.busy = True
        self.start_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.status.config(text="正在擷取畫面……")
        self.set_answer("正在準備辨識……")
        self.root.withdraw()
        self.root.after(180, lambda: self._capture(gen, self.cancel_event,
                                                   self.response_holder))

    def _capture(self, gen, cancel, holder):
        if self.closing or gen != self.generation or cancel.is_set():
            return
        def worker():
            try:
                image = make_image_payload()
                if not cancel.is_set():
                    self.events.put(("captured", gen, image))
            except Exception as exc:
                self.events.put(("error", gen, f"擷取畫面失敗：{exc}"))
        threading.Thread(target=worker, daemon=True).start()

    def _poll(self):
        if self.closing:
            return
        try:
            while True:
                kind, gen, value = self.events.get_nowait()
                if kind == "trigger":
                    self.start_capture()
                    continue
                if kind == "health":
                    self.status.config(text=value)
                    continue
                if gen != self.generation:
                    continue
                if kind == "captured":
                    self.show()
                    self.status.config(text="正在讀取題目並解題……")
                    self.set_answer("本機 AI 正在分析，複雜題目可能需要較長時間。")
                    cancel, holder = self.cancel_event, self.response_holder
                    threading.Thread(target=self._solve,
                                     args=(value, cancel, holder, gen),
                                     daemon=True).start()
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
        self.root.after(80, self._poll)

    def _solve(self, image, cancel, holder, gen):
        try:
            answer = ask_ollama(image, cancel, holder,
                                lambda s: self.events.put(("status", gen, s)))
            if not cancel.is_set():
                self.events.put(("answer", gen, answer))
        except RecognitionCancelled:
            pass
        except Exception as exc:
            log.exception("Recognition failed")
            if not cancel.is_set():
                self.events.put(("error", gen, str(exc)[:500]))

    def _finish(self):
        self.busy = False
        self.cancel_event = None
        self.response_holder = [None]
        self.start_btn.config(state="normal")
        self.cancel_btn.config(state="disabled")
        self.show()

    def cancel_recognition(self):
        if not self.busy or self.cancel_event is None:
            return
        self.cancel_event.set()
        self.generation += 1
        response = self.response_holder[0]
        if response is not None:
            try:
                response.close()
            except Exception:
                log.exception("Close response failed")
        self.busy = False
        self.cancel_event = None
        self.response_holder = [None]
        self.start_btn.config(state="normal")
        self.cancel_btn.config(state="disabled")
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
        if self.response_holder[0] is not None:
            try:
                self.response_holder[0].close()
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
