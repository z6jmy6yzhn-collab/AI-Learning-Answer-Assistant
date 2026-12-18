$ErrorActionPreference = "Stop"
$Model = "qwen3-vl:4b"
$OllamaUrl = "https://ollama.com/download/OllamaSetup.exe"
function Fail($Message) { Write-Host "`n$Message" -ForegroundColor Red; Read-Host "按 Enter 結束"; exit 1 }
Write-Host "AI 學習答題助手 3.0 - 首次環境設定" -ForegroundColor Cyan
if (-not [Environment]::Is64BitOperatingSystem) { Fail "只支援 Windows 10/11 64 位元。" }
if ([Environment]::OSVersion.Version.Major -lt 10) { Fail "需要 Windows 10 或 Windows 11。" }
$ramGB=[math]::Floor((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB)
$drive=$env:SystemDrive
$disk=Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$drive'"
$freeGB=[math]::Floor($disk.FreeSpace/1GB)
Write-Host "電腦資訊：RAM ${ramGB}GB；系統磁碟剩餘 ${freeGB}GB。模型下載需要額外磁碟空間，若空間不足請先清理磁碟。" -ForegroundColor Yellow
$env:Path=[Environment]::GetEnvironmentVariable("Path","Machine")+";"+[Environment]::GetEnvironmentVariable("Path","User")
$ollama=Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
  $installer=Join-Path $env:TEMP "OllamaSetup.exe"
  Write-Host "下載 Ollama 官方 Windows 安裝程式..."
  try { Invoke-WebRequest -Uri $OllamaUrl -OutFile $installer } catch { Fail "無法下載 Ollama：$($_.Exception.Message)" }
  Write-Host "即將開啟 Ollama 安裝程式，請依畫面完成安裝後回到此視窗。"
  Start-Process -FilePath $installer -Wait
  $env:Path=[Environment]::GetEnvironmentVariable("Path","Machine")+";"+[Environment]::GetEnvironmentVariable("Path","User")
  $ollama=Get-Command ollama -ErrorAction SilentlyContinue
}
if (-not $ollama) { Fail "找不到 Ollama 指令。請確認已完成安裝，必要時重新開機後再執行。" }
try { $null=Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 5 }
catch {
  Start-Process -FilePath $ollama.Source -ArgumentList "serve" -WindowStyle Hidden
  $ready=$false
  for($i=0;$i -lt 30;$i++){ Start-Sleep -Seconds 2; try{$null=Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 3;$ready=$true;break}catch{} }
  if(-not $ready){ Fail "Ollama 服務無法啟動，請先手動開啟 Ollama 再重試。" }
}
Write-Host "正在下載 AI 模型 $Model，請保持網路連線..."
& $ollama.Source pull $Model
if($LASTEXITCODE -ne 0){ Fail "模型下載失敗（錯誤碼 $LASTEXITCODE），請確認網路與磁碟空間後重試。" }
Write-Host "環境與 AI 模型準備完成！" -ForegroundColor Green
$exe=Join-Path $PSScriptRoot "AI 學習答題助手.exe"
if(Test-Path $exe){Start-Process -FilePath $exe -WorkingDirectory $PSScriptRoot}else{Fail "找不到主程式 EXE。"}
