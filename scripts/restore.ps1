# ==============================================================================
# bidding-rag 生产级还原与三项自动化一致性校验脚本
#   1) MySQL + Qdrant/Chroma + 上传文件恢复，全程记录耗时并输出实测 RTO 与 RPO 说明
#   2) 校验 1: MySQL tender_documents(status='ready') 总行数 vs 向量库点数/文档数
#   3) 校验 2: 逐标段比对 MySQL 与 Qdrant 中各文档 doc_version 一致性
#   4) 校验 3: 可选带入 JWT_TOKEN 调用 /api/rag/chat 实时问答核验 (sources + done)
# ==============================================================================
[CmdletBinding()]
param(
    [string]$BackupDir = '',
    [switch]$Latest,
    [ValidateSet('auto', 'docker', 'local')]
    [string]$Mode = 'auto',
    [string]$DbHost = $(if ($env:DB_HOST) { $env:DB_HOST } else { '127.0.0.1' }),
    [int]$DbPort = $(if ($env:DB_PORT) { [int]$env:DB_PORT } else { 3306 }),
    [string]$DbName = $(if ($env:DB_NAME) { $env:DB_NAME } else { 'bidding_system' }),
    [string]$DbUser = $(if ($env:DB_USER) { $env:DB_USER } else { 'root' }),
    [string]$DbPassword = $(if ($env:DB_PASSWORD) { $env:DB_PASSWORD } else { '' }),
    [string]$MysqlRootPassword = $(if ($env:MYSQL_ROOT_PASSWORD) { $env:MYSQL_ROOT_PASSWORD } else { '' }),
    [string]$QdrantUrl = $(if ($env:QDRANT_URL) { $env:QDRANT_URL } else { '' }),
    [string]$QdrantCollection = $(if ($env:QDRANT_COLLECTION) { $env:QDRANT_COLLECTION } else { 'bidding_chunks' }),
    [string]$QdrantApiKey = $(if ($env:QDRANT_API_KEY) { $env:QDRANT_API_KEY } else { '' }),
    [string]$JwtToken = $(if ($env:JWT_TOKEN) { $env:JWT_TOKEN } else { '' }),
    [string]$BackendUrl = $(if ($env:BACKEND_URL) { $env:BACKEND_URL } else { '' }),
    [string]$VerifyTenderId = $(if ($env:VERIFY_TENDER_ID) { $env:VERIFY_TENDER_ID } else { '' }),
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$repoRoot = Split-Path -Parent $PSScriptRoot
$composeFile = Join-Path $repoRoot 'docker-compose.yml'

function Import-DotEnv([string]$EnvPath) {
    if (-not (Test-Path -LiteralPath $EnvPath)) { return }
    foreach ($line in Get-Content -LiteralPath $EnvPath -Encoding UTF8) {
        $trimmed = $line.Trim()
        if ([string]::IsNullOrWhiteSpace($trimmed) -or $trimmed.StartsWith('#')) { continue }
        $idx = $trimmed.IndexOf('=')
        if ($idx -le 0) { continue }
        $k = $trimmed.Substring(0, $idx).Trim()
        $v = $trimmed.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable($k))) {
            [Environment]::SetEnvironmentVariable($k, $v, 'Process')
        }
    }
}

function Resolve-PythonExe([string]$Explicit) {
    if (-not [string]::IsNullOrWhiteSpace($Explicit)) { return $Explicit.Trim() }
    if (-not [string]::IsNullOrWhiteSpace($env:RAG_PYTHON)) { return $env:RAG_PYTHON.Trim() }
    $venvPy = Join-Path $repoRoot 'rag-service\.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPy) { return $venvPy }
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source -and ($cmd.Source -notmatch 'WindowsApps\\python3?\.exe$')) {
            return $cmd.Source
        }
    }
    return 'python'
}

Import-DotEnv (Join-Path $repoRoot '.env')
if ([string]::IsNullOrWhiteSpace($MysqlRootPassword) -and $env:MYSQL_ROOT_PASSWORD) { $MysqlRootPassword = $env:MYSQL_ROOT_PASSWORD }
if ([string]::IsNullOrWhiteSpace($DbPassword) -and $env:DB_PASSWORD) { $DbPassword = $env:DB_PASSWORD }
if ($env:DB_NAME) { $DbName = $env:DB_NAME }
if ($env:QDRANT_COLLECTION) { $QdrantCollection = $env:QDRANT_COLLECTION }
if ([string]::IsNullOrWhiteSpace($QdrantApiKey) -and $env:QDRANT_API_KEY) { $QdrantApiKey = $env:QDRANT_API_KEY }

if ($Latest -and [string]::IsNullOrWhiteSpace($BackupDir)) {
    $backupsRoot = Join-Path $repoRoot 'backups'
    if (Test-Path -LiteralPath $backupsRoot) {
        $latestDir = Get-ChildItem -LiteralPath $backupsRoot -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($latestDir) { $BackupDir = $latestDir.FullName }
    }
}

if ([string]::IsNullOrWhiteSpace($BackupDir) -or -not (Test-Path -LiteralPath $BackupDir)) {
    throw "备份目录不存在或未指定: $BackupDir（请传 -BackupDir <dir> 或 -Latest）"
}
$BackupDir = (Resolve-Path -LiteralPath $BackupDir).Path
$manifestPath = Join-Path $BackupDir 'manifest.json'
if (-not (Test-Path -LiteralPath $manifestPath)) {
    throw "备份目录缺少 manifest.json: $manifestPath"
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json

$Python = Resolve-PythonExe $Python
$rtoTimer = [Diagnostics.Stopwatch]::StartNew()

$hasDockerMysql = $false
if (Get-Command 'docker' -ErrorAction SilentlyContinue) {
    try {
        $cid = (& docker compose -f $composeFile ps -q mysql 2>$null | Out-String).Trim()
        if (-not [string]::IsNullOrWhiteSpace($cid)) { $hasDockerMysql = $true }
    } catch { }
}
if ($Mode -eq 'auto') {
    $Mode = if ($hasDockerMysql) { 'docker' } else { 'local' }
}
if ([string]::IsNullOrWhiteSpace($BackendUrl)) {
    $webPort = if ($env:WEB_PORT) { $env:WEB_PORT } else { '80' }
    $BackendUrl = if ($Mode -eq 'docker') { "http://127.0.0.1:$webPort" } else { 'http://127.0.0.1:8080' }
}

$effectiveUser = 'root'
$effectivePass = $MysqlRootPassword
if ([string]::IsNullOrWhiteSpace($effectivePass)) {
    $effectiveUser = if ($DbUser) { $DbUser } else { 'bidding' }
    $effectivePass = $DbPassword
}
if ([string]::IsNullOrWhiteSpace($effectivePass)) {
    throw '请配置 $env:MYSQL_ROOT_PASSWORD 或 $env:DB_PASSWORD'
}

Write-Host '=================================================================='
Write-Host "[RESTORE] 开始全量还原 | 模式=$Mode | 备份目录=$BackupDir"
Write-Host '=================================================================='

# 1. 恢复 MySQL
$mysqlDumpFile = Join-Path $BackupDir 'mysql_backup.sql'
if (-not (Test-Path -LiteralPath $mysqlDumpFile)) {
    throw "缺少 MySQL 备份文件: $mysqlDumpFile"
}
Write-Host "[1/3] 恢复 MySQL ($DbName) ..."
if ($Mode -eq 'docker') {
    & cmd /c "docker compose -f `"$composeFile`" exec -T -e MYSQL_PWD=`"$effectivePass`" mysql mysql -u $effectiveUser --default-character-set=utf8mb4 < `"$mysqlDumpFile`""
    if ($LASTEXITCODE -ne 0) { throw "MySQL 恢复失败 (exit=$LASTEXITCODE)" }
} else {
    $env:MYSQL_PWD = $effectivePass
    & cmd /c "mysql -h $DbHost -P $DbPort -u $effectiveUser --default-character-set=utf8mb4 < `"$mysqlDumpFile`""
    if ($LASTEXITCODE -ne 0) { throw "本地 MySQL 恢复失败 (exit=$LASTEXITCODE)" }
}
Write-Host '[1/3] MySQL 恢复完成'

# 2. 恢复向量库
$vStore = if ($manifest.vector_store) { [string]$manifest.vector_store } else { 'qdrant' }
Write-Host "[2/3] 恢复向量库 (type=$vStore) ..."
if ($manifest.qdrant_snapshot) {
    $snapLocal = Join-Path $BackupDir ([string]$manifest.qdrant_snapshot -replace '/', '\')
    if (-not (Test-Path -LiteralPath $snapLocal)) { throw "缺少 Qdrant 快照文件: $snapLocal" }

    $hostQdrant = if ($QdrantUrl) { $QdrantUrl.TrimEnd('/') } else { 'http://127.0.0.1:6333' }
    $hostReachable = $false
    try {
        $resp = Invoke-WebRequest -Uri "$hostQdrant/readyz" -TimeoutSec 3 -UseBasicParsing
        if ($resp.StatusCode -eq 200) { $hostReachable = $true }
    } catch { }

    $uploadSnapPy = @'
import os, sys, httpx
url, col, snap_path = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
api_key = os.environ.get("QDRANT_API_KEY", "")
headers = {"api-key": api_key} if api_key else {}
with open(snap_path, "rb") as fh:
    resp = httpx.post(
        f"{url}/collections/{col}/snapshots/upload?priority=snapshot",
        headers=headers,
        files={"snapshot": (os.path.basename(snap_path), fh, "application/octet-stream")},
        timeout=300.0,
    )
resp.raise_for_status()
'@

    if ($hostReachable) {
        $tmpUpPy = Join-Path $env:TEMP ("qdrant_res_{0}.py" -f ([guid]::NewGuid().ToString('N')))
        [System.IO.File]::WriteAllText($tmpUpPy, $uploadSnapPy, (New-Object System.Text.UTF8Encoding($false)))
        $prevQdrantApiKey = $env:QDRANT_API_KEY
        $env:QDRANT_API_KEY = $QdrantApiKey
        try {
            & $Python -X utf8 $tmpUpPy $hostQdrant $QdrantCollection $snapLocal
            if ($LASTEXITCODE -ne 0) { throw 'Qdrant 快照上传恢复失败' }
        } finally {
            $env:QDRANT_API_KEY = $prevQdrantApiKey
            Remove-Item -LiteralPath $tmpUpPy -Force -ErrorAction SilentlyContinue
        }
    } elseif ($Mode -eq 'docker') {
        $cSnap = "/tmp/restore_${QdrantCollection}.snapshot"
        & docker compose -f $composeFile cp $snapLocal "rag-service:$cSnap"
        if ($LASTEXITCODE -ne 0) { throw '拷贝快照至 rag-service 失败' }
        $uploadSnapPy | & docker compose -f $composeFile exec -T -e "QDRANT_API_KEY=$QdrantApiKey" rag-service python - 'http://qdrant:6333' $QdrantCollection $cSnap
        if ($LASTEXITCODE -ne 0) { throw 'Docker 内恢复 Qdrant 快照失败' }
        & docker compose -f $composeFile exec -T rag-service rm -f $cSnap | Out-Null
    } else {
        throw '无法连接 Qdrant 执行快照恢复'
    }
    Write-Host "[2/3] Qdrant 快照恢复完成: $($manifest.qdrant_snapshot)"
} elseif ($manifest.chroma_archive) {
    $chromaLocal = Join-Path $BackupDir ([string]$manifest.chroma_archive -replace '/', '\')
    if (Test-Path -LiteralPath $chromaLocal) {
        $localVd = if ($env:RAG_VECTOR_DB_PATH) { $env:RAG_VECTOR_DB_PATH } else { Join-Path $repoRoot 'rag-service\vector_data' }
        if ($Mode -eq 'docker') {
            $tmpVd = Join-Path $env:TEMP ("vd_res_{0}" -f ([guid]::NewGuid().ToString('N')))
            New-Item -ItemType Directory -Path $tmpVd -Force | Out-Null
            try {
                if ($chromaLocal.EndsWith('.zip')) {
                    Expand-Archive -LiteralPath $chromaLocal -DestinationPath $tmpVd -Force
                } else {
                    & tar -xzf $chromaLocal -C $tmpVd
                }
                & docker compose -f $composeFile exec -T rag-service rm -rf /data/vector_data/* | Out-Null
                & docker compose -f $composeFile cp (Join-Path $tmpVd 'vector_data') 'rag-service:/data/'
            } finally {
                Remove-Item -LiteralPath $tmpVd -Recurse -Force -ErrorAction SilentlyContinue
            }
        } else {
            New-Item -ItemType Directory -Path $localVd -Force | Out-Null
            Get-ChildItem -LiteralPath $localVd -Force | Remove-Item -Recurse -Force
            if ($chromaLocal.EndsWith('.zip')) {
                Expand-Archive -LiteralPath $chromaLocal -DestinationPath (Split-Path -Parent $localVd) -Force
            } else {
                & tar -xzf $chromaLocal -C (Split-Path -Parent $localVd)
            }
        }
        Write-Host '[2/3] Chroma vector_data 恢复完成'
    }
}

# 3. 恢复上传文档目录
if ($manifest.uploads_archive) {
    $uploadsLocal = Join-Path $BackupDir ([string]$manifest.uploads_archive -replace '/', '\')
    if (Test-Path -LiteralPath $uploadsLocal) {
        Write-Host "[3/3] 恢复上传文档目录 ($($manifest.uploads_archive)) ..."
        if ($Mode -eq 'docker') {
            $tmpUp = Join-Path $env:TEMP ("up_res_{0}" -f ([guid]::NewGuid().ToString('N')))
            New-Item -ItemType Directory -Path $tmpUp -Force | Out-Null
            try {
                if ($uploadsLocal.EndsWith('.zip')) {
                    Expand-Archive -LiteralPath $uploadsLocal -DestinationPath $tmpUp -Force
                } else {
                    & tar -xzf $uploadsLocal -C $tmpUp
                }
                & docker compose -f $composeFile exec -T backend mkdir -p /data/uploads | Out-Null
                & docker compose -f $composeFile cp (Join-Path $tmpUp 'uploads') 'backend:/data/'
            } finally {
                Remove-Item -LiteralPath $tmpUp -Recurse -Force -ErrorAction SilentlyContinue
            }
        } else {
            $localUploads = if ($env:UPLOAD_ROOT) { $env:UPLOAD_ROOT } else { Join-Path $repoRoot 'rag-service\data\uploads' }
            New-Item -ItemType Directory -Path $localUploads -Force | Out-Null
            if ($uploadsLocal.EndsWith('.zip')) {
                Expand-Archive -LiteralPath $uploadsLocal -DestinationPath (Split-Path -Parent $localUploads) -Force
            } else {
                & tar -xzf $uploadsLocal -C (Split-Path -Parent $localUploads)
            }
        }
        Write-Host '[3/3] 上传文档目录恢复完成'
    }
}

# ==============================================================================
# 三项自动化一致性校验
# ==============================================================================
Write-Host '=================================================================='
Write-Host '[VERIFY] 开始执行三项自动化一致性校验...'
Write-Host '=================================================================='

function Invoke-MySqlTsv([string]$Sql) {
    if ($Mode -eq 'docker') {
        $out = & docker compose -f $composeFile exec -T -e MYSQL_PWD="$effectivePass" mysql mysql -N -B -u $effectiveUser $DbName -e $Sql
        if ($LASTEXITCODE -ne 0) { throw "MySQL 查询失败: $Sql" }
        return ($out -join "`n")
    } else {
        $env:MYSQL_PWD = $effectivePass
        $out = & mysql -h $DbHost -P $DbPort -N -B -u $effectiveUser $DbName -e $Sql
        if ($LASTEXITCODE -ne 0) { throw "MySQL 查询失败: $Sql" }
        return ($out -join "`n")
    }
}

$hasDocVerCol = [int]((Invoke-MySqlTsv "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_documents' AND COLUMN_NAME = 'doc_version';").Trim())
$restoredMysqlReady = [int]((Invoke-MySqlTsv "SELECT COUNT(*) FROM tender_documents WHERE status = 'ready';").Trim())
$docsSql = if ($hasDocVerCol -gt 0) {
    "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, COALESCE(doc_version, '') FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;"
} else {
    "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, '' FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;"
}
$restoredDocsTsv = Invoke-MySqlTsv $docsSql

$inspectQdrantPy = @'
import json, os, sys, urllib.request
url, col = sys.argv[1].rstrip("/"), sys.argv[2]
api_key = os.environ.get("QDRANT_API_KEY", "")
headers = {"api-key": api_key} if api_key else {}
def req(method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = dict(headers)
    if data is not None:
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(f"{url}{path}", data=data, headers=h, method=method)
    with urllib.request.urlopen(r, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))
info = req("GET", f"/collections/{col}")
points_count = int((info.get("result") or {}).get("points_count") or 0)
docs = {}
offset = None
while True:
    body = {"limit": 500, "with_payload": ["tender_id", "doc_id", "doc_version"], "with_vector": False}
    if offset is not None:
        body["offset"] = offset
    sc = req("POST", f"/collections/{col}/points/scroll", body)
    res = sc.get("result") or {}
    for pt in (res.get("points") or []):
        pl = pt.get("payload") or {}
        tid = str(pl.get("tender_id") if pl.get("tender_id") is not None else "unknown")
        did = str(pl.get("doc_id") if pl.get("doc_id") is not None else "unknown")
        ver = str(pl.get("doc_version") or "")
        entry = docs.setdefault(tid, {}).setdefault(did, {"chunks": 0, "versions": []})
        entry["chunks"] += 1
        if ver and ver not in entry["versions"]:
            entry["versions"].append(ver)
    offset = res.get("next_page_offset")
    if offset is None:
        break
print(json.dumps({"backend": "qdrant", "points_count": points_count, "docs": docs}, ensure_ascii=False))
'@

$vectorInspectJson = '{}'
if ($vStore -eq 'qdrant') {
    $hostQdrant = if ($QdrantUrl) { $QdrantUrl.TrimEnd('/') } else { 'http://127.0.0.1:6333' }
    $hostReachable = $false
    try {
        $resp = Invoke-WebRequest -Uri "$hostQdrant/readyz" -TimeoutSec 3 -UseBasicParsing
        if ($resp.StatusCode -eq 200) { $hostReachable = $true }
    } catch { }
    if ($hostReachable) {
        $tmpInPy = Join-Path $env:TEMP ("qdrant_ins_{0}.py" -f ([guid]::NewGuid().ToString('N')))
        [System.IO.File]::WriteAllText($tmpInPy, $inspectQdrantPy, (New-Object System.Text.UTF8Encoding($false)))
        $prevQdrantApiKey = $env:QDRANT_API_KEY
        $env:QDRANT_API_KEY = $QdrantApiKey
        try {
            $vectorInspectJson = (& $Python -X utf8 $tmpInPy $hostQdrant $QdrantCollection | Out-String).Trim()
        } finally {
            $env:QDRANT_API_KEY = $prevQdrantApiKey
            Remove-Item -LiteralPath $tmpInPy -Force -ErrorAction SilentlyContinue
        }
    } elseif ($Mode -eq 'docker') {
        $vectorInspectJson = ($inspectQdrantPy | & docker compose -f $composeFile exec -T -e "QDRANT_API_KEY=$QdrantApiKey" rag-service python - 'http://qdrant:6333' $QdrantCollection | Out-String).Trim()
    }
}

$verifyPy = @'
import json, sys

manifest_path, mysql_ready_str, docs_tsv_path, vec_json_path = sys.argv[1:5]
with open(manifest_path, "r", encoding="utf-8") as fh:
    manifest = json.load(fh)
with open(docs_tsv_path, "r", encoding="utf-8") as fh:
    docs_tsv = fh.read()
with open(vec_json_path, "r", encoding="utf-8") as fh:
    vec_raw = fh.read()

mysql_ready = int(mysql_ready_str or 0)
manifest_ready = int(manifest.get("mysql_ready_docs_count") or 0)
vec = json.loads(vec_raw or "{}")
vec_backend = vec.get("backend")
vec_points = int(vec.get("points_count") or 0)
vec_docs = vec.get("docs") or {}

mysql_docs = {}
first_tid = ""
total_mysql_chunks = 0
for line in docs_tsv.splitlines():
    if not line.strip():
        continue
    parts = line.split("\t")
    tid, did, fname, chunk_cnt = parts[0], parts[1], parts[2], int(parts[3])
    doc_ver = parts[4] if len(parts) > 4 else ""
    if not first_tid:
        first_tid = tid
    total_mysql_chunks += chunk_cnt
    mysql_docs.setdefault(tid, {})[did] = {
        "file_name": fname,
        "chunk_count": chunk_cnt,
        "doc_version": doc_ver,
    }

errors = []
qdrant_distinct_docs = sum(len(d) for d in vec_docs.values())
print(f"[CHECK 1] MySQL ready_docs={mysql_ready} (manifest={manifest_ready}, sum_chunks={total_mysql_chunks}) | "
      f"Vector({vec_backend or 'local'}) points={vec_points} distinct_docs={qdrant_distinct_docs}", file=sys.stderr)

if mysql_ready != manifest_ready:
    errors.append(f"CHECK 1 失败: MySQL ready 行数 ({mysql_ready}) != manifest ({manifest_ready})")
if vec_backend == "qdrant":
    if mysql_ready > 0 and vec_points == 0:
        errors.append("CHECK 1 失败: MySQL 存在 ready 文档但 Qdrant points_count=0")
    if qdrant_distinct_docs != mysql_ready:
        errors.append(f"CHECK 1 失败: Qdrant distinct doc_id 数 ({qdrant_distinct_docs}) != MySQL ready 行数 ({mysql_ready})")

manifest_versions = manifest.get("tender_doc_versions") or {}
for tid, docs_map in sorted(mysql_docs.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
    manifest_by_did = {str(item["doc_id"]): item.get("doc_version", "") for item in manifest_versions.get(tid, [])}
    tid_ok = 0
    for did, info in docs_map.items():
        expected_ver = info["doc_version"] or manifest_by_did.get(did, "")
        if vec_backend == "qdrant":
            q_entry = (vec_docs.get(tid) or {}).get(did)
            if not q_entry:
                errors.append(f"CHECK 2 失败: tender_id={tid} doc_id={did} 在 Qdrant 中缺失")
                continue
            q_vers = q_entry.get("versions") or []
            if len(q_vers) > 1:
                errors.append(f"CHECK 2 失败: tender_id={tid} doc_id={did} 在 Qdrant 存在多版本残留 {q_vers}")
                continue
            q_ver = q_vers[0] if q_vers else ""
            if expected_ver and q_ver != expected_ver:
                errors.append(f"CHECK 2 失败: tender_id={tid} doc_id={did} doc_version 不一致 mysql/manifest={expected_ver} vs qdrant={q_ver}")
                continue
        tid_ok += 1
    print(f"[CHECK 2] tender_id={tid}: docs={len(docs_map)}, verified={tid_ok}", file=sys.stderr)

if errors:
    for err in errors:
        print(f"[FAIL] {err}", file=sys.stderr)
    sys.exit(1)

print("[PASS] CHECK 1 & CHECK 2 全部通过", file=sys.stderr)
print(first_tid or "1")
'@

$tmpVerPy = Join-Path $env:TEMP ("verify_12_{0}.py" -f ([guid]::NewGuid().ToString('N')))
$tmpDocsTsv = Join-Path $env:TEMP ("docs_tsv_{0}.txt" -f ([guid]::NewGuid().ToString('N')))
$tmpVecJson = Join-Path $env:TEMP ("vec_ins_{0}.json" -f ([guid]::NewGuid().ToString('N')))
[System.IO.File]::WriteAllText($tmpVerPy, $verifyPy, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText($tmpDocsTsv, ($restoredDocsTsv | Out-String), (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText($tmpVecJson, ($vectorInspectJson | Out-String), (New-Object System.Text.UTF8Encoding($false)))
$firstTenderId = '1'
try {
    $firstTenderId = (& $Python -X utf8 $tmpVerPy $manifestPath $restoredMysqlReady $tmpDocsTsv $tmpVecJson | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw '校验 1 或 校验 2 失败' }
} finally {
    Remove-Item -LiteralPath $tmpVerPy, $tmpDocsTsv, $tmpVecJson -Force -ErrorAction SilentlyContinue
}

# 校验 3: 可选带入 JWT_TOKEN 调用 /api/rag/chat 实时问答核验
$targetTid = if ($VerifyTenderId) { $VerifyTenderId } else { $firstTenderId }
if (-not [string]::IsNullOrWhiteSpace($JwtToken)) {
    Write-Host "[CHECK 3] 调用 $BackendUrl/api/rag/chat (tender_id=$targetTid) 执行实时问答核验..."
    $chatPy = @'
import json, sys, urllib.request
base_url, token, tid = sys.argv[1].rstrip("/"), sys.argv[2], int(sys.argv[3])
payload = json.dumps({
    "tender_id": tid,
    "query": "请简要概述本项目招标文件的核心采购要求与关键条款",
}).encode("utf-8")
req = urllib.request.Request(
    f"{base_url}/api/rag/chat",
    data=payload,
    headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    },
    method="POST",
)
has_sources = False
has_done = False
with urllib.request.urlopen(req, timeout=120) as resp:
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    body = resp.read().decode("utf-8", errors="replace")
for line in body.splitlines():
    if '"sources"' in line or "event: sources" in line:
        has_sources = True
    if '"done"' in line or "event: done" in line or "[DONE]" in line:
        has_done = True
if not (has_sources and has_done):
    raise RuntimeError(f"CHECK 3 失败: SSE 响应缺少预期字段 (has_sources={has_sources}, has_done={has_done})")
print(f"[PASS] CHECK 3 实时问答核验通过 (tender_id={tid}, sources={has_sources}, done={has_done})")
'@
    $tmpChatPy = Join-Path $env:TEMP ("verify_chat_{0}.py" -f ([guid]::NewGuid().ToString('N')))
    [System.IO.File]::WriteAllText($tmpChatPy, $chatPy, (New-Object System.Text.UTF8Encoding($false)))
    try {
        & $Python -X utf8 $tmpChatPy $BackendUrl $JwtToken $targetTid
        if ($LASTEXITCODE -ne 0) { throw '校验 3 失败' }
    } finally {
        Remove-Item -LiteralPath $tmpChatPy -Force -ErrorAction SilentlyContinue
    }
} else {
    Write-Host '[SKIP] CHECK 3: 未提供 JWT_TOKEN，跳过实时 /api/rag/chat 问答核验'
}

$rtoTimer.Stop()
$rtoSeconds = [Math]::Round($rtoTimer.Elapsed.TotalSeconds, 2)

Write-Host '=================================================================='
Write-Host '[RESTORE] 还原与校验全部完成!'
Write-Host ("  实测 RTO: {0} 秒" -f $rtoSeconds)
Write-Host ("  RPO 说明: 本次恢复数据点为 manifest.backup_at ({0})；实际 RPO 取决于定时备份频率与该时间点到故障发生的时间间隔。" -f $manifest.backup_at)
Write-Host '=================================================================='
