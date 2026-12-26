$queueFile = "C:\Apps\mpv_queue.txt"
Write-Host "mpv watcher actif - en attente..."
while ($true) {
    if (Test-Path $queueFile) {
        $lines = Get-Content $queueFile -Encoding UTF8
        Remove-Item $queueFile
        $path = if ($lines.Count -ge 1) { $lines[0].Trim() } else { "" }
        $startSec = 0
        if ($lines.Count -ge 2 -and $lines[1].Trim() -match '^start=(\d+)$') {
            $startSec = [int]$Matches[1]
        }
        if ($path -and $path -notmatch '["\r\n\x00]') {
            Write-Host "Lecture: $path (start=$startSec)"
            $mpvArgs = @("--fs")
            if ($startSec -ge 30) {
                $mpvArgs += "--start=$startSec"
            }
            $mpvArgs += @("--", $path)
            Start-Process "c:\Apps\mpv\mpv.exe" -ArgumentList $mpvArgs
        }
    }
    Start-Sleep -Milliseconds 500
}
