# 총괄 중재(arbiter) 효과 측정을 한 번에 돌리는 스크립트.
# 기본은 계획만 출력한다(모델 호출 0). 실제 실행은 -Run을 줄 때만 한다.
#
#   .\tools\graph_ab\measure_arbiter.ps1                 # 계획 확인(dry-run)
#   .\tools\graph_ab\measure_arbiter.ps1 -Run            # 1단계 + 2단계 실행
#   .\tools\graph_ab\measure_arbiter.ps1 -Run -Step Replay   # 이미 1단계가 끝났다면 재생만
#
# 비용(2026-11-30 추정): 개발용 3편의 그래프 실행이 편당 18~19회였으므로
#   1단계 14편 약 260회, 2단계 재생 14회. 1단계가 거의 전부다.
# -ModelTier는 두 단계에 같은 값을 넘긴다(같은 등급끼리만 비교).
#   tiered  : 기본. media_review/model_tiers.py에 정해진 단계별 모델(운영과 같은 설정).
#             reviewer_*·editorial·graph_* 단계가 최상위 등급이라 비용이 크다.
#   uniform : CLI 기본 모델 하나로 통일(운영과 다른 설정이므로 결과를 운영 효과로 주장하지 않는다).
param(
    [switch]$Run,
    [ValidateSet("All", "Graph", "Replay")] [string]$Step = "All",
    [ValidateSet("tiered", "uniform")] [string]$ModelTier = "tiered",
    [string]$Backend = "claude",
    [string]$Mode = "balanced",
    [int]$MaxLlmCalls = 0,
    [string]$ManifestName = "manifest_holdout.json",
    [string]$OutputName = "arbiter_holdout_run"
)

$ErrorActionPreference = "Stop"
$repo = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$data = Resolve-Path (Join-Path $repo "..\..\mpr_eval_data")
$py = Join-Path $repo "..\..\_venv314\Scripts\python.exe"   # LangGraph가 있는 Python 3.14
$manifest = Join-Path $data ("graph_ab_inputs\" + $ManifestName)
$out = Join-Path $data $OutputName
$replayJson = Join-Path $out "arbiter_replay.json"

foreach ($path in @($py, $manifest)) {
    if (-not (Test-Path $path)) { throw "필요한 파일이 없습니다: $path" }
}
if ($Run -and $Step -ne "Replay" -and (Test-Path $out)) {
    throw "출력 폴더가 이미 있습니다. 덮어쓰지 않습니다: $out (새 경로를 쓰거나 -Step Replay로 재생만 하세요)"
}

$graphArgs = @("-m", "tools.graph_ab.run_ab", $manifest, "--output", $out,
    "--backend", $Backend, "--mode", $Mode, "--allow-external",
    "--only", "graph", "--no-arbiter", "--model-tier", $ModelTier)
if ($MaxLlmCalls -gt 0) { $graphArgs += @("--max-llm-calls", $MaxLlmCalls) }

$replayArgs = @("-m", "tools.graph_ab.arbiter_replay", (Join-Path $out "summary.json"),
    "--backend", $Backend, "--allow-external", "--model-tier", $ModelTier, "--json", $replayJson)

Push-Location $repo
try {
    if ($Step -in "All", "Graph") {
        Write-Host "[1단계] 중재자 없이 홀드아웃 14편 그래프 실행"
        if ($Run) { & $py @graphArgs "--run" } else { & $py @graphArgs "--dry-run" | Select-Object -First 8; Write-Host "... (계획만 출력, 모델 호출 없음)" }
        if ($Run -and $LASTEXITCODE -ne 0) { throw "1단계 실패(exit $LASTEXITCODE). 2단계는 실행하지 않습니다." }
    }
    if ($Step -in "All", "Replay") {
        Write-Host "[2단계] 중재자만 편당 1회 재생(사라지는 지적·잃는 주입 집계)"
        if ($Run) { & $py @replayArgs }
        elseif (Test-Path (Join-Path $out "summary.json")) { & $py @replayArgs "--dry-run" }
        else { Write-Host "(1단계 결과가 없어 재생 대상을 아직 셀 수 없습니다.)" }
    }
    if ($Run) {
        Write-Host "완료. 결과: $replayJson"
        Write-Host "다음: docs/multi_agent_architecture.md 4절 '미측정' 줄에 결과를 채운다. 14편 미만이면 '방향만 확인'이라고 적는다."
    }
} finally {
    Pop-Location
}
