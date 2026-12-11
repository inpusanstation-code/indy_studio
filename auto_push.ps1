# Studio 폴더 변경을 GitHub main(inpusanstation-code/indy_studio)에 자동으로 올림.
# 작업 스케줄러 "Studio_자동올리기"가 10분마다 실행. 바뀐 게 없으면 아무것도 안 함.
# 로그: logs\auto_push.log
$ErrorActionPreference = "Continue"
Set-Location -LiteralPath $PSScriptRoot
New-Item -ItemType Directory -Force logs | Out-Null
$log = Join-Path $PSScriptRoot "logs\auto_push.log"
function W($m) { Add-Content -LiteralPath $log -Encoding utf8 -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $m) }
git add -A 2>$null
$changed = git diff --cached --name-only
if ($changed) {
    $n = @($changed).Count
    git commit -q -m ("자동 동기화 {0:yyyy-MM-dd HH:mm} ({1}개 파일)" -f (Get-Date), $n) 2>$null
    W "커밋 $n 개: $((@($changed) | Select-Object -First 5) -join ', ')"
}
git fetch -q origin main 2>$null
$ahead = git rev-list --count origin/main..HEAD
$behind = git rev-list --count HEAD..origin/main
if ([int]$behind -gt 0) {
    git rebase -q origin/main 2>$null
    if ($LASTEXITCODE -ne 0) { git rebase --abort 2>$null; W "rebase 충돌 - 손으로 정리 필요 (origin 이 $behind 커밋 앞섬)"; exit 1 }
    W "origin/main $behind 커밋 받음"
}
if ([int]$ahead -gt 0) {
    $out = git push -q origin HEAD:main 2>&1
    if ($LASTEXITCODE -eq 0) { W "push $ahead 커밋 → $(git rev-parse --short HEAD)" } else { W "push 실패: $out" }
}
