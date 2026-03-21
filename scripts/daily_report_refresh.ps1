# 每晚 22:00 自動觸發當日快報生成並存檔
# 前提：FastAPI 伺服器需在 localhost:8000 運行
$logFile = "$PSScriptRoot\refresh.log"
try {
    Invoke-WebRequest -Uri "http://localhost:8000/report/daily/refresh" `
        -Method POST `
        -TimeoutSec 120 `
        -UseBasicParsing | Out-Null
    Add-Content $logFile "$(Get-Date -Format 'yyyy-MM-dd HH:mm') - OK: 當日快報已生成"
} catch {
    Add-Content $logFile "$(Get-Date -Format 'yyyy-MM-dd HH:mm') - FAIL: $_"
}
