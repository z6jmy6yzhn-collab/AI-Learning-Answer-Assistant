# -*- coding: utf-8 -*-
"""
AI 學習答題助手 3.0
F8 擷取桌面 -> 本機 Ollama Qwen3-VL:4B -> 常駐答案懸浮窗
"""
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
import winsound
from logging.handlers import RotatingFileHandler
from typing import Optional

import mss
import requests
from PIL import Image
from pynput import keyboard

APP_NAME = "AI 學習答題助手 3.0"
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "qwen3-vl:4b"
HOTKEY = keyboard.Key.f8

MAX_IMAGE_SIDE = 1600
JPEG_QUALITY = 84
REQUEST_TIMEOUT = (8, 240)  # 連線逾時、讀取逾時
MAX_RETRIES = 1
FIRST_MAX_TOKENS = 768
RETRY_MAX_TOKENS = 1024
HOTKEY_DEBOUNCE_SECONDS = 0.65
CAPTURE_HIDE_DELAY_MS = 180

PROMPT = """你是國中多科目題目辨識與作答工具。請只根據這張圖片中實際清楚可見的題目作答。
先辨認題幹，再辨認所有需要用到的選項或數值，最後核對答案。

嚴格規則：
1. 不得補寫、推測或創造圖片中不存在或看不清楚的題目文字、選項、數字及條件。
2. 選擇題必須確認正確選項的代號及內容都確實出現在圖片中；若題幹或必要選項模糊、被遮住、未拍完整，輸出「無法辨認」。
3. 不得只因為知道某個知識點，就假設圖片中的選項內容。
4. 數學題必須核對計算；英文、國文、自然、歷史、地理、公民均依圖片可見內容作答。
5. 歷史題需核對人物、年代、朝代、事件及選項內容，不可用印象猜測。
6. 不輸出分析、思考、理由、解題步驟、題目重述或開場白。
7. 最終只輸出答案本身。選擇題只輸出 A、B、C 或 D；計算題只輸出結果；其他題只輸出所求內容。
8. 若不能確定，唯一輸出「無法辨認」。
9. 不要輸出 Markdown、標題或「答案是」。
/no_think"""

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        RotatingFileHandler("ai_learning_assistant.log", maxBytes=1_000_000,
                            backupCount=2, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("island_star")


class RetryableAnswerError(RuntimeError):
    pass


class RecognitionCancelled(RuntimeError):
    """使用者主動中止目前辨識。"""
    pass


def post_ollama_stream(payload: dict, cancel_event: threading.Event,
                       response_holder: list) -> dict:
    """以串流讀取 Ollama；取消時關閉 HTTP 回應連線。"""
    response = requests.post(
        OLLAMA_URL, json=payload, timeout=REQUEST_TIMEOUT, stream=True
    )
    response_holder[0] = response
    try:
        if cancel_event.is_set():
            raise RecognitionCancelled("已中止解題。")
        response.raise_for_status()
        final_data = None
        content_parts = []
        # Ollama stream 會把 message.content 分散在多個 chunk；
        # 最後一個 done chunk 常常沒有文字，不能只讀最後一段。
        for line in response.iter_lines():
            if cancel_event.is_set():
                raise RecognitionCancelled("已中止解題。")
            if not line:
                continue
            try:
                chunk = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            message = chunk.get("message") or {}
            piece = message.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
            final_data = chunk
            if chunk.get("done"):
                break
        if cancel_event.is_set():
            raise RecognitionCancelled("已中止解題。")
        if final_data is None:
            raise RetryableAnswerError("Ollama 沒有回傳有效答案。")
        final_message = dict(final_data.get("message") or {})
        final_message["content"] = "".join(content_parts).strip()
        final_data["message"] = final_message
        return final_data
    finally:
        response.close()
        response_holder[0] = None


def make_image_payload() -> str:
    """擷取所有螢幕並適度縮放；不將懸浮窗納入截圖。"""
    with mss.mss() as sct:
        monitor = sct.monitors[0]
        shot = sct.grab(monitor)
        image = Image.frombytes("RGB", shot.size, shot.rgb)

    image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _extract_answer(data: dict) -> str:
    message = data.get("message") or {}
    answer = str(message.get("content") or "").strip()
    done_reason = str(data.get("done_reason") or "").lower()

    # thinking 欄位絕不作為答案來源；length 代表輸出可能被截斷。
    if done_reason == "length":
        raise RetryableAnswerError("模型輸出達到 token 上限，答案可能不完整。")
    if "<think>" in answer.lower():
        answer = re.sub(r"<think>.*?</think>", "", answer,
                        flags=re.IGNORECASE | re.DOTALL).strip()
    answer = answer.replace("```text", "").replace("```", "").strip()
    answer = re.sub(r"^\s*(答案是|答案：|答案:)\s*", "", answer)
    if not answer:
        raise RetryableAnswerError("模型沒有提供最終答案。")
    if len(answer) > 500:
        # 避免意外把長篇推理或整段說明塞進小視窗。
        answer = answer.splitlines()[0].strip()
    return answer or "無法辨認"


def ask_ollama(image_b64: str, status_callback,
               cancel_event: threading.Event, response_holder: list) -> str:
    """有限次重試；支援使用者中止，且不讀取 thinking 作為答案。"""
    last_error = None
    for attempt in range(MAX_RETRIES + 1):
        if cancel_event.is_set():
            raise RecognitionCancelled("已中止解題。")
        if attempt:
            status_callback("正在重新辨識……")
            if cancel_event.wait(0.8):
                raise RecognitionCancelled("已中止解題。")
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": PROMPT,
                          "images": [image_b64]}],
            "stream": True,
            "think": False,
            "keep_alive": "30m",
            "options": {"temperature": 0.1, "num_predict": (FIRST_MAX_TOKENS if attempt == 0 else RETRY_MAX_TOKENS)},
        }
        try:
            try:
                data = post_ollama_stream(payload, cancel_event, response_holder)
            except requests.exceptions.HTTPError as exc:
                detail = exc.response.text[:300] if exc.response is not None else ""
                if cancel_event.is_set():
                    raise RecognitionCancelled("已中止解題。") from exc
                if (attempt == 0 and exc.response is not None
                        and exc.response.status_code == 400
                        and "think" in detail.lower()):
                    payload.pop("think", None)
                    data = post_ollama_stream(payload, cancel_event, response_holder)
                else:
                    raise
            if cancel_event.is_set():
                raise RecognitionCancelled("已中止解題。")
            result = _extract_answer(data)
            log.info("Ollama completed; done_reason=%s",
                     data.get("done_reason", "unknown"))
            return result
        except RecognitionCancelled:
            raise
        except requests.exceptions.Timeout:
            last_error = "等待本機 AI 回應逾時。"
            log.warning("Request timeout (attempt %s)", attempt + 1)
        except requests.exceptions.ConnectionError as exc:
            if cancel_event.is_set():
                raise RecognitionCancelled("已中止解題。") from exc
            last_error = "無法連線到 Ollama，請確認 Ollama 正在執行。"
            log.warning("Connection error (attempt %s): %s", attempt + 1, exc)
        except RetryableAnswerError as exc:
            last_error = str(exc)
            log.warning("Retryable response error (attempt %s): %s",
                        attempt + 1, exc)
        except requests.exceptions.HTTPError as exc:
            log.exception("HTTP error")
            code = exc.response.status_code if exc.response is not None else '?'
            raise RuntimeError(f"Ollama API 發生錯誤（HTTP {code}）。") from exc
        except Exception:
            if cancel_event.is_set():
                raise RecognitionCancelled("已中止解題。")
            log.exception("Unexpected Ollama error")
            raise
    raise RuntimeError(last_error or "辨識失敗，請再試一次。")


class AnswerOverlay:
    def __init__(self, root: tk.Tk):
        self.root = root
        # 每個工作都有獨立 generation；舊工作即使晚到也不能更新 UI。
        self.generation = 0
        self.events: queue.Queue[tuple[Optional[int], str, str]] = queue.Queue(maxsize=100)
        self.busy = False
        self.closing = False
        self.cancel_event: Optional[threading.Event] = None
        self.response_holder = [None]
        self.sound_enabled = True
        self.listener: Optional[keyboard.Listener] = None
        self.last_hotkey_time = 0.0
        self._build_window()
        self.root.after(80, self._poll_events)
        self._start_hotkey_listener()

    def _post_event(self, generation: Optional[int], kind: str,
                    value: str = "") -> None:
        try:
            self.events.put_nowait((generation, kind, value))
        except queue.Full:
            log.warning("UI event queue full; dropping event %s", kind)

    def _play_answer_sound(self):
        """在背景執行緒播放 Windows 系統提示音，避免卡住 Tkinter。"""
        if not self.sound_enabled:
            return
        try:
            winsound.Beep(880, 130)
            winsound.Beep(1175, 180)
        except Exception:
            log.exception("Unable to play answer notification sound")

    def toggle_sound(self):
        self.sound_enabled = not self.sound_enabled
        self.sound_button.config(
            text=("🔔 提示音：開" if self.sound_enabled else "🔕 提示音：關"),
            fg=("#8ee6a8" if self.sound_enabled else "#ffcf8a")
        )

    def _build_window(self):
        self.root.title(APP_NAME)
        self.root.geometry("390x225")
        self.root.minsize(300, 160)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#172033")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.title_bar = tk.Frame(self.root, bg="#24324b", height=34)
        self.title_bar.pack(fill="x")
        self.title_bar.pack_propagate(False)
        tk.Label(
            self.title_bar, text="AI 學習答題助手  ·  F8 解題",
            bg="#24324b", fg="#ffffff",
            font=("Microsoft JhengHei UI", 10, "bold")
        ).pack(side="left", padx=10)
        self.sound_button = tk.Button(
            self.title_bar, text="🔔 提示音：開", command=self.toggle_sound,
            bg="#24324b", fg="#8ee6a8", activebackground="#314563",
            activeforeground="#ffffff", bd=0,
            font=("Microsoft JhengHei UI", 9, "bold"), padx=7
        )
        self.sound_button.pack(side="right", padx=(0, 4))
        tk.Button(
            self.title_bar, text="×", command=self.hide,
            bg="#24324b", fg="#ffffff", bd=0,
            font=("Arial", 15), width=3
        ).pack(side="right")

        self.status = tk.Label(
            self.root, text="準備就緒｜切換到題目畫面後按 F8",
            bg="#172033", fg="#a9c5ee", anchor="w",
            font=("Microsoft JhengHei UI", 9), padx=12, pady=8
        )
        self.status.pack(fill="x")
        self.cancel_button = tk.Button(
            self.root, text="⏹ 中止解題", command=self.cancel_recognition,
            state="disabled", bg="#6b2935", fg="#ffffff",
            activebackground="#923b4a", activeforeground="#ffffff",
            disabledforeground="#8b929e", bd=0,
            font=("Microsoft JhengHei UI", 9, "bold"), padx=10, pady=5
        )
        self.cancel_button.pack(anchor="e", padx=10, pady=(0, 2))
        self.answer = tk.Label(
            self.root, text="答案會顯示在這裡",
            bg="#172033", fg="#ffffff", justify="left", anchor="nw",
            wraplength=355, font=("Microsoft JhengHei UI", 12),
            padx=12, pady=8
        )
        self.answer.pack(fill="both", expand=True)
        self.footer = tk.Label(
            self.root, text="本機 AI · Qwen3-VL:4B",
            bg="#172033", fg="#8092ad", anchor="e",
            font=("Microsoft JhengHei UI", 8), padx=10, pady=4
        )
        self.footer.pack(fill="x")

        for widget in (self.title_bar, self.status):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
        self._place_bottom_right()

    def _place_bottom_right(self):
        self.root.update_idletasks()
        width, height = 390, 225
        x = self.root.winfo_screenwidth() - width - 24
        y = self.root.winfo_screenheight() - height - 70
        self.root.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")

    def _drag_start(self, event):
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _drag_move(self, event):
        x = event.x_root - getattr(self, "_drag_x", 0)
        y = event.y_root - getattr(self, "_drag_y", 0)
        self.root.geometry(f"+{x}+{y}")

    def _start_hotkey_listener(self):
        try:
            self.listener = keyboard.Listener(on_press=self._on_key_press)
            self.listener.daemon = True
            self.listener.start()
        except Exception as exc:
            log.exception("Hotkey listener failed")
            self.status.config(text=f"快捷鍵啟動失敗：{exc}")

    def _on_key_press(self, key):
        if key == HOTKEY:
            now = time.monotonic()
            if now - self.last_hotkey_time < HOTKEY_DEBOUNCE_SECONDS:
                return
            self.last_hotkey_time = now
            self._post_event(None, "trigger")

    def _poll_events(self):
        if self.closing:
            return
        try:
            while True:
                generation, kind, value = self.events.get_nowait()
                if kind == "trigger":
                    self.start_capture()
                    continue
                # 所有工作事件都必須屬於目前 generation。
                if generation != self.generation:
                    continue
                if kind == "status":
                    self.status.config(text=value)
                elif kind == "captured":
                    if self.cancel_event is None or self.cancel_event.is_set():
                        continue
                    self.show()
                    self.status.config(text="正在辨識題目……")
                    self.answer.config(text="本機 AI 正在分析，請稍候……")
                    worker = threading.Thread(
                        target=self._work,
                        args=(value, self.cancel_event, self.response_holder, generation),
                        daemon=True, name=f"OllamaWorker-{generation}"
                    )
                    worker.start()
                elif kind == "capture_error":
                    self.busy = False
                    self.cancel_event = None
                    self.cancel_button.config(state="disabled")
                    self.show()
                    self.status.config(text="擷取失敗｜可以再次按 F8")
                    self.answer.config(text=value)
                elif kind == "answer":
                    self.answer.config(text=value)
                    self.status.config(text="完成｜再次按 F8 可辨識下一題")
                    self.busy = False
                    self.cancel_event = None
                    self.cancel_button.config(state="disabled")
                    self.show()
                    if self.sound_enabled:
                        threading.Thread(
                            target=self._play_answer_sound, daemon=True,
                            name="AnswerNotificationSound"
                        ).start()
                elif kind == "error":
                    self.status.config(text="處理失敗｜可以再次按 F8")
                    self.answer.config(text=value)
                    self.busy = False
                    self.cancel_event = None
                    self.cancel_button.config(state="disabled")
                    self.show()
        except queue.Empty:
            pass
        self.root.after(80, self._poll_events)

    def start_capture(self):
        if self.busy:
            self.status.config(text="正在處理上一題，請稍候……")
            self.show()
            return

        self.generation += 1
        generation = self.generation
        cancel_event = threading.Event()
        response_holder = [None]
        self.cancel_event = cancel_event
        self.response_holder = response_holder
        self.busy = True
        self.cancel_button.config(state="normal")
        self.show()
        self.status.config(text="正在擷取畫面……")
        self.answer.config(text="準備辨識，請稍候……")

        # 先由 Tk 主執行緒隱藏視窗；延遲後才啟動背景截圖，
        # 確保懸浮視窗不會被 MSS 擷取進題目圖片。
        self.root.withdraw()
        self.root.after(
            CAPTURE_HIDE_DELAY_MS,
            lambda: self._begin_capture(generation, cancel_event, response_holder)
        )

    def _begin_capture(self, generation: int, cancel_event: threading.Event,
                       response_holder: list):
        if (self.closing or generation != self.generation
                or cancel_event.is_set()):
            return
        threading.Thread(
            target=self._capture_worker,
            args=(generation, cancel_event, response_holder),
            daemon=True, name=f"ScreenCapture-{generation}"
        ).start()

    def _capture_worker(self, generation: int, cancel_event: threading.Event,
                        response_holder: list):
        try:
            image_b64 = make_image_payload()
            if cancel_event.is_set():
                return
            self._post_event(generation, "captured", image_b64)
        except Exception as exc:
            log.exception("Screen capture failed")
            if not cancel_event.is_set():
                self._post_event(
                    generation, "capture_error",
                    f"無法擷取畫面：{type(exc).__name__}"
                )

    def cancel_recognition(self):
        """立即使舊 generation 失效；舊工作與佇列事件都不能污染新工作。"""
        if not self.busy or self.cancel_event is None:
            return

        old_generation = self.generation
        old_cancel_event = self.cancel_event
        old_response_holder = self.response_holder
        old_cancel_event.set()
        # 先增加 generation，任何已排入佇列的舊 answer/error/status
        # 從此刻起都會在 _poll_events 被丟棄。
        self.generation += 1
        self.busy = False
        self.cancel_event = None
        self.response_holder = [None]

        active_response = old_response_holder[0]
        if active_response is not None:
            try:
                active_response.close()
            except Exception:
                log.exception("Failed to close cancelled Ollama response")

        self.cancel_button.config(state="disabled")
        self.status.config(text="已取消｜準備就緒，可再次按 F8")
        self.answer.config(text="這次解題已取消，舊工作結果不會覆蓋新題目。")
        self.show()
        log.info("User cancelled generation %s", old_generation)

    def _work(self, image_b64: str, cancel_event: threading.Event,
              response_holder: list, generation: int):
        try:
            answer = ask_ollama(
                image_b64,
                lambda message: self._post_event(generation, "status", message),
                cancel_event, response_holder
            )
            if not cancel_event.is_set():
                self._post_event(generation, "answer", answer)
        except RecognitionCancelled:
            log.info("Recognition generation %s cancelled", generation)
        except Exception as exc:
            log.exception("Background recognition failed")
            message = str(exc).splitlines()[0][:180]
            if not cancel_event.is_set():
                self._post_event(
                    generation, "error", message or "辨識失敗，請再按 F8。"
                )
        finally:
            log.info("Recognition generation %s worker finished", generation)

    def show(self):
        if self.closing:
            return
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()

    def hide(self):
        self.root.withdraw()

    def close(self):
        self.closing = True
        if self.cancel_event is not None:
            self.cancel_event.set()
        active_response = self.response_holder[0]
        if active_response is not None:
            try:
                active_response.close()
            except Exception:
                log.exception("Failed to close response during shutdown")
        self.generation += 1
        if self.listener:
            try:
                self.listener.stop()
            except Exception:
                log.exception("Failed to stop hotkey listener")
        self.root.destroy()


def main():
    root = tk.Tk()
    AnswerOverlay(root)
    root.mainloop()


if __name__ == "__main__":
    main()
