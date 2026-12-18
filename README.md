# AI 學習答題助手 3.0｜智慧型一體化安裝版（GitHub 自動建置預覽）

本專案以原 2.1.5 程式為基礎，保留 F8 螢幕辨識、本機 Ollama、Qwen3-VL:4B、答案懸浮視窗、取消工作、提示音及串流辨識等功能，提供 Windows 安裝檔建置流程。

## 同學版安裝流程
1. 雙擊 `AI 學習答題助手_1.0_Setup.exe`。
2. 首次設定時會顯示電腦規格，準備 Ollama 並下載 Qwen3-VL:4B。
3. 完成後自動啟動程式。

## 使用者安裝流程（目標）
1. 安裝單一 Windows Setup。
2. 首次執行檢查 Windows 10/11 64 位元、RAM 與系統磁碟空間。
3. 若未安裝 Ollama，下載並開啟官方安裝程式，使用者依畫面完成安裝。
4. 確認本機 Ollama 服務，自動下載 `qwen3-vl:4b`。
5. 完成後啟動 App。AI 推論在使用者自己的電腦執行，不呼叫雲端 AI API。

## 初版目標規格（待實機驗證）
- Windows 10/11 64 位元
- RAM 與磁碟需求尚未完成不同硬體實測；模型下載需要數 GB 額外空間。
- 首次安裝需要網路
- 固定模型：`qwen3-vl:4b`
- 不強制要求 GPU；純 CPU 可能較慢

## 在 Windows 建置
1. 在 Windows 10/11 64 位元建置機安裝 Python 3.10+ 及 Inno Setup 6。
2. 執行 `build_windows.bat`，產生 `dist\AI 學習答題助手.exe`。
3. 用 Inno Setup Compiler 開啟 `installer.iss` 並編譯。
4. 安裝檔輸出至 `installer_output\AI 學習答題助手_1.0_Setup.exe`。

## 尚未完成的驗證
- 本交付是安裝器建置原始檔與首次設定流程，不是已編譯、已簽章的 Windows 安裝 EXE。
- 目前工作環境不是 Windows，無法直接產生或實測 Windows EXE / Inno Setup 安裝包。
- Ollama 安裝後 PATH、服務啟動、模型下載、首次啟動、F8 擷取及取消流程，必須在實際 Windows 10/11 電腦測試。
- 首次下載模型需要穩定網路，時間依網速而異。
- 公開前應補齊程式碼簽章、雜湊值、隱私說明及第三方授權清單。

## 保留的原有功能
F8 全域快捷鍵、背景截圖與 JPEG 編碼、Tkinter 主執行緒 UI、generation ID 取消競態保護、Ollama 串流答案、有限次重試、懸浮窗拖曳/隱藏/關閉、提示音、嚴格只輸出答案。

## 一鍵產生 Windows 安裝檔（GitHub Actions）

已附 `.github/workflows/build-windows.yml`。將此資料夾內容推送到 GitHub 後：
- 在 Actions 頁面手動執行 **Build Windows Installer**，或
- 推送 `v3.0.0` 這類 `v*` 標籤觸發建置。

成功後，到該次 Actions 執行紀錄的 Artifacts 下載 `AI 學習答題助手-3.0-Windows-Setup`，內含 `AI 學習答題助手_1.0_Setup.exe`。

此流程會在 GitHub 的 Windows 建置機上編譯；目前尚未代表已完成 Windows 安裝與 Ollama 實機測試。正式公開前仍須先測試安裝器、首次模型下載及 F8 完整流程。


## 本次檢查狀態
- ZIP 結構可正常讀取；app.py 已通過 Python 語法編譯檢查。
- 尚未在 Windows runner 完成 PyInstaller / Inno Setup 編譯，也尚未實機測試 Ollama 安裝、模型下載與 F8 操作。
- 首次執行會下載並啟動 Ollama 官方安裝程式，使用者可能仍需依安裝程式畫面確認；因此目前不能宣稱完全無人值守的一鍵安裝。
