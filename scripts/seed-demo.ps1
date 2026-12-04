#  演示数据与示范标书一键初始化脚本
#
#  功能：
#    1. 默认 dry-run：展示即将生成与导入的 3 个架空示范标段（100% 虚构地名/企业名）。
#    2. 加 -Yes：调用 scripts/generate_demo_files.py 生成 demo-fixtures/（PDF/DOCX/XLSX），
#       并依次经由 Java 网关上传招标文件、投标正文及分项报价清单 Excel，打通真实向量库与 DB 绑定。
#    3. 可选 -ResetDb：重置并按 schema.sql + 02~12 + seed.sql 顺序重建本地 bidding_system 演示库（需配 $env:DB_PASSWORD）。
[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$ResetDb,
    [string]$User = 'admin',
    [string]$Password = 'admin123',
    [string]$DbUser = $(if ($env:DB_USER) { $env:DB_USER } else { 'root' }),
    [string]$DbPassword = $(if ($env:DB_PASSWORD) { $env:DB_PASSWORD } else { '' })
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

$root = Split-Path -Parent $PSScriptRoot
$fix  = Join-Path $root 'demo-fixtures'
$java = 'http://127.0.0.1:8080'

function Resolve-PythonExe {
    if (-not [string]::IsNullOrWhiteSpace($env:RAG_PYTHON)) { return $env:RAG_PYTHON.Trim() }
    $cmd = Get-Command 'python' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    return 'python'
}

function Test-Port([int]$port) {
    $c = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
    return ($c.Count -gt 0)
}

$py = Resolve-PythonExe

$tenderUploads = @(
    @{ TenderId = 1; File = 'tp001_qinglan_cloud\青岚市政务算力云平台一期建设_招标文件.pdf'; Note = 'TP-2026-001 青岚市政务算力云平台（完整示范）' },
    @{ TenderId = 2; File = 'tp002_hospital_his\青岚第一人民医院核心网络与影像集成项目_招标文件.pdf'; Note = 'TP-2026-002 青岚第一人民医院项目（4家投标）' },
    @{ TenderId = 3; File = 'tp003_port_ess\澄海港区微电网储能与配电系统采购_招标文件.pdf'; Note = 'TP-2026-003 澄海港区储能（2家投标-触发流标提示）' }
)

$bidUploads = @(
    @{ BidId = 1; Doc = 'tp001_qinglan_cloud\青禾云联_投标文件.pdf';  Quote = 'tp001_qinglan_cloud\青禾云联_青岚政务云分项报价清单.xlsx'; Note = 'Bid#1 青禾云联（待复核弹性工期）' },
    @{ BidId = 2; Doc = 'tp001_qinglan_cloud\岚川数智_投标文件.pdf';  Quote = 'tp001_qinglan_cloud\岚川数智_青岚政务云分项报价清单.xlsx'; Note = 'Bid#2 岚川数智（★废标+5%等比例单价）' },
    @{ BidId = 3; Doc = 'tp001_qinglan_cloud\澄海矩元_投标文件.pdf';  Quote = 'tp001_qinglan_cloud\澄海矩元_青岚政务云分项报价清单.xlsx'; Note = 'Bid#3 澄海矩元（正偏离合规）' },
    @{ BidId = 4; Doc = 'tp002_hospital_his\青禾云联_投标文件.docx';  Quote = 'tp002_hospital_his\青禾云联_青岚医院网络报价表.xlsx'; Note = 'Bid#4 青禾云联' },
    @{ BidId = 5; Doc = 'tp002_hospital_his\岚川数智_投标文件.docx';  Quote = 'tp002_hospital_his\岚川数智_青岚医院网络报价表.xlsx'; Note = 'Bid#5 岚川数智' },
    @{ BidId = 6; Doc = 'tp002_hospital_his\澄海矩元_投标文件.docx';  Quote = 'tp002_hospital_his\澄海矩元_青岚医院网络报价表.xlsx'; Note = 'Bid#6 澄海矩元' },
    @{ BidId = 7; Doc = 'tp002_hospital_his\星枢智算_投标文件.docx';  Quote = 'tp002_hospital_his\星枢智算_青岚医院网络报价表.xlsx'; Note = 'Bid#7 星枢智算' },
    @{ BidId = 8; Doc = 'tp003_port_ess\澄海矩元_投标文件.docx';      Quote = 'tp003_port_ess\澄海矩元_澄海储能报价单.xlsx'; Note = 'Bid#8 澄海矩元' },
    @{ BidId = 9; Doc = 'tp003_port_ess\苍梧玄衡_投标文件.docx';      Quote = 'tp003_port_ess\苍梧玄衡_澄海储能报价单.xlsx'; Note = 'Bid#9 苍梧玄衡' }
)

Write-Host '========== seed-demo（架空全流程示范数据包）=========='
Write-Host "示范文件目录：$fix"
Write-Host ''
Write-Host '包含招标主文件：'
foreach ($t in $tenderUploads) { Write-Host ("  [Tender #{0}] {1}" -f $t.TenderId, $t.Note) }
Write-Host '包含投标文件与报价清单：'
foreach ($b in $bidUploads) { Write-Host ("  [Bid #{0}]    {1}" -f $b.BidId, $b.Note) }

if ($ResetDb) {
    if ([string]::IsNullOrWhiteSpace($DbPassword)) {
        Write-Host '[FAIL] 指定了 -ResetDb 但未提供 -DbPassword 或 $env:DB_PASSWORD' -ForegroundColor Red
        exit 1
    }
    $sqlFiles = @(
        'schema.sql',
        '02_rag_tables.sql',
        '04_rag_v2_extensions.sql',
        '05_tender_docgen_extensions.sql',
        '06_bid_compliance.sql',
        '07_evaluation_reports.sql',
        '08_async_tasks.sql',
        '08_collusion_reports.sql',
        '09_expert_evaluations.sql',
        '10_bid_quotations.sql',
        '11_batch_review_orchestration.sql',
        '12_business_alignment.sql',
        'seed.sql'
    )
    Write-Host ''
    Write-Host '>>> 正在按序重建 MySQL bidding_system 演示库...' -ForegroundColor Yellow
    $dropExtSql = 'CREATE DATABASE IF NOT EXISTS bidding_system DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; USE bidding_system; DROP TABLE IF EXISTS bid_compliance_review_audits, flyway_schema_history, tender_experts, batch_review_items, batch_review_jobs, expert_evaluations, tender_collusion_reports, async_tasks, tender_evaluation_reports, bid_compliance_reports, tender_doc_drafts, tender_analysis, tender_documents, rag_qa_log, replies, messages;'
    & mysql -h 127.0.0.1 -u $DbUser "-p$DbPassword" -e $dropExtSql
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[FAIL] 清理旧扩展表失败' -ForegroundColor Red
        exit 1
    }
    foreach ($sf in $sqlFiles) {
        $fullSql = Join-Path $root "database\$sf"
        Write-Host "  执行 $sf ..."
        & cmd /c "mysql -h 127.0.0.1 -u $DbUser -p`"$DbPassword`" --default-character-set=utf8mb4 < `"$fullSql`""
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[FAIL] 执行 $sf 失败" -ForegroundColor Red
            exit 1
        }
    }
    Write-Host '>>> 数据库重建与架空历史数据导入完成。' -ForegroundColor Green
}

if (-not $Yes) {
    Write-Host ''
    Write-Host '这是 dry-run：未生成文件也未调用上传接口。' -ForegroundColor Green
    Write-Host '确认生成 demo-fixtures 并导入系统，请先确保服务已启动，然后执行：' -ForegroundColor Green
    Write-Host '  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\seed-demo.ps1 -Yes'
    exit 0
}

Write-Host ''
Write-Host '>>> [1/3] 生成本地示范 PDF / DOCX / XLSX 文件...'
& $py (Join-Path $PSScriptRoot 'generate_demo_files.py')
if ($LASTEXITCODE -ne 0) {
    Write-Host '[FAIL] generate_demo_files.py 执行失败' -ForegroundColor Red
    exit 1
}

if (-not (Test-Port 8080)) {
    Write-Host '[FAIL] 8080 端口未启动，请先执行 start-all.ps1 再运行 -Yes 导入文件' -ForegroundColor Red
    exit 1
}

Write-Host '>>> [2/3] 登录系统获取 JWT 令牌...'
try {
    $login = Invoke-RestMethod -Uri "$java/api/auth/login" -Method Post `
                -ContentType 'application/json' `
                -Body (@{ username = $User; password = $Password } | ConvertTo-Json -Compress) `
                -TimeoutSec 30 -ErrorAction Stop
    $tok = $login.data.token
    if (-not $tok) { throw '登录响应缺少 token' }
} catch {
    Write-Host ("[FAIL] 登录失败：{0}" -f $_.Exception.Message) -ForegroundColor Red
    exit 1
}

$fail = 0
Write-Host '>>> [3/3] 依次上传招标文件、投标正文与分项报价清单...'
foreach ($t in $tenderUploads) {
    $p = Join-Path $fix $t.File
    if (-not (Test-Path $p)) { Write-Host "  [SKIP] 缺失 $p"; $fail++; continue }
    Write-Host ("  上传招标书 tender_id={0} : {1}" -f $t.TenderId, (Split-Path -Leaf $p))
    $raw = (& curl.exe -s -X POST "$java/api/rag/upload" -H "Authorization: Bearer $tok" -F "file=@$p" -F "tender_id=$($t.TenderId)" 2>&1 | Out-String)
    if ($raw -match '"code"\s*:\s*200') {
        Write-Host '    OK' -ForegroundColor Green
    } else {
        Write-Host ("    异常：{0}" -f ($raw.Trim() -replace '\s+', ' ')) -ForegroundColor Yellow
        $fail++
    }
}

foreach ($b in $bidUploads) {
    $dp = Join-Path $fix $b.Doc
    $qp = Join-Path $fix $b.Quote
    if (Test-Path $dp) {
        Write-Host ("  上传投标书 bid_id={0} : {1}" -f $b.BidId, (Split-Path -Leaf $dp))
        $rawDoc = (& curl.exe -s -X POST "$java/api/bids/$($b.BidId)/document" -H "Authorization: Bearer $tok" -F "file=@$dp" 2>&1 | Out-String)
        if ($rawDoc -match '"code"\s*:\s*200') { Write-Host '    投标书入库 OK' -ForegroundColor Green }
        else { Write-Host ("    投标书异常：{0}" -f ($rawDoc.Trim() -replace '\s+', ' ')) -ForegroundColor Yellow; $fail++ }
    }
    if (Test-Path $qp) {
        Write-Host ("  上传报价单 bid_id={0} : {1}" -f $b.BidId, (Split-Path -Leaf $qp))
        $rawQ = (& curl.exe -s -X POST "$java/api/bids/$($b.BidId)/quotation" -H "Authorization: Bearer $tok" -F "file=@$qp" 2>&1 | Out-String)
        if ($rawQ -match '"code"\s*:\s*200') { Write-Host '    报价清单解析 OK' -ForegroundColor Green }
        else { Write-Host ("    报价单异常：{0}" -f ($rawQ.Trim() -replace '\s+', ' ')) -ForegroundColor Yellow; $fail++ }
    }
}

if ($fail -gt 0) {
    Write-Host "完成，但有 $fail 项异常，请检查上方输出。" -ForegroundColor Yellow
    exit 1
}
Write-Host '全部架空示范数据与标书导入完成！' -ForegroundColor Green
exit 0
