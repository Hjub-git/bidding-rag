# ==============================================================================
# bidding-rag 生产级全量备份脚本 (MySQL + Qdrant/Chroma 向量库 + 上传文档 + manifest.json)
# ==============================================================================
[CmdletBinding()]
param(
    [string]$OutputDir = '',
    [ValidateSet('auto', 'docker', 'local')]
    [string]$Mode = 'auto',
    [string]$DbHost = $(if ($env:DB_HOST) { $env:DB_HOST } else { '127.0.0.1' }),
    [int]$DbPort = $(if ($env:DB_PORT) { [int]$env:DB_PORT } else { 3306 }),
    [string]$DbName = $(if ($env:DB_NAME) { $env:DB_NAME } else { 'bidding_system' }),
    [string]$DbUser = $(if ($env:DB_USER) { $env:DB_USER } else { 'root' }),
    [string]$DbPassword = $(if ($env:DB_PASSWORD) { $env:DB_PASSWORD } else { '' }),
    [string]$MysqlRootPassword = $(if ($env:MYSQL_ROOT_PASSWORD) { $env:MYSQL_ROOT_PASSWORD } else { '' }),
    [string]$VectorStore = $(if ($env:VECTOR_STORE) { $env:VECTOR_STORE } else { 'qdrant' }),
    [string]$QdrantUrl = $(if ($env:QDRANT_URL) { $env:QDRANT_URL } else { '' }),
    [string]$QdrantCollection = $(if ($env:QDRANT_COLLECTION) { $env:QDRANT_COLLECTION } else { 'bidding_chunks' }),
    [string]$QdrantApiKey = $(if ($env:QDRANT_API_KEY) { $env:QDRANT_API_KEY } else { '' }),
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
if ($env:VECTOR_STORE) { $VectorStore = $env:VECTOR_STORE }
if ([string]::IsNullOrWhiteSpace($QdrantApiKey) -and $env:QDRANT_API_KEY) { $QdrantApiKey = $env:QDRANT_API_KEY }

$Python = Resolve-PythonExe $Python
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd_HHmmss')
$backupAt = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    $OutputDir = Join-Path $repoRoot ("backups\{0}" -f $stamp)
}
New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
$OutputDir = (Resolve-Path -LiteralPath $OutputDir).Path

Write-Host '=================================================================='
Write-Host "[BACKUP] 开始全量备份 @ $backupAt"
Write-Host "[BACKUP] 输出目录: $OutputDir"
Write-Host '=================================================================='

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
Write-Host "[BACKUP] 运行模式: $Mode"

$effectiveUser = 'root'
$effectivePass = $MysqlRootPassword
if ([string]::IsNullOrWhiteSpace($effectivePass)) {
    $effectiveUser = if ($DbUser) { $DbUser } else { 'bidding' }
    $effectivePass = $DbPassword
}
if ([string]::IsNullOrWhiteSpace($effectivePass)) {
    throw '请配置 $env:MYSQL_ROOT_PASSWORD 或 $env:DB_PASSWORD（或通过参数传入）'
}

# 1. 导出 MySQL
$mysqlDumpFile = Join-Path $OutputDir 'mysql_backup.sql'
Write-Host "[1/4] 导出 MySQL ($DbName) -> $mysqlDumpFile ..."
if ($Mode -eq 'docker') {
    $dumpBytes = & cmd /c "docker compose -f `"$composeFile`" exec -T -e MYSQL_PWD=`"$effectivePass`" mysql mysqldump -u $effectiveUser --single-transaction --routines --triggers --set-gtid-purged=OFF --default-character-set=utf8mb4 --databases $DbName > `"$mysqlDumpFile`""
    if ($LASTEXITCODE -ne 0) { throw "mysqldump 失败 (exit=$LASTEXITCODE)" }
} else {
    $env:MYSQL_PWD = $effectivePass
    & cmd /c "mysqldump -h $DbHost -P $DbPort -u $effectiveUser --single-transaction --routines --triggers --set-gtid-purged=OFF --default-character-set=utf8mb4 --databases $DbName > `"$mysqlDumpFile`""
    if ($LASTEXITCODE -ne 0) { throw "本地 mysqldump 失败 (exit=$LASTEXITCODE)" }
}
Write-Host ("[1/4] MySQL 导出完成 ({0} bytes)" -f (Get-Item -LiteralPath $mysqlDumpFile).Length)

# 2. 备份向量库（优先 Qdrant Snapshot API，兼容本地 Chroma）
$qdrantSnapScript = @'
import json, os, sys, urllib.request
url, col, out_path = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]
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
snap_resp = req("POST", f"/collections/{col}/snapshots")
snap_name = (snap_resp.get("result") or {}).get("name")
if not snap_name:
    raise RuntimeError(f"Qdrant snapshot missing name: {snap_resp}")
dl_req = urllib.request.Request(f"{url}/collections/{col}/snapshots/{snap_name}", headers=headers, method="GET")
with urllib.request.urlopen(dl_req, timeout=300) as resp, open(out_path, "wb") as fh:
    while True:
        chunk = resp.read(1024 * 1024)
        if not chunk:
            break
        fh.write(chunk)
versions = {}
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
        versions.setdefault(tid, {}).setdefault(did, [])
        if ver and ver not in versions[tid][did]:
            versions[tid][did].append(ver)
    offset = res.get("next_page_offset")
    if offset is None:
        break
print(json.dumps({"snapshot_name": snap_name, "points_count": points_count, "versions": versions}, ensure_ascii=False))
'@

$qdrantSnapRel = ''
$qdrantPointsCount = 0
$qdrantVersionsJson = '{}'
$chromaArchiveRel = ''
$actualVectorStore = $VectorStore

Write-Host "[2/4] 备份向量库 (VECTOR_STORE=$VectorStore) ..."
if ($VectorStore -eq 'qdrant') {
    $qdrantDir = Join-Path $OutputDir 'qdrant'
    New-Item -ItemType Directory -Path $qdrantDir -Force | Out-Null
    $snapDest = Join-Path $qdrantDir ("{0}.snapshot" -f $QdrantCollection)
    $hostQdrant = if ($QdrantUrl) { $QdrantUrl.TrimEnd('/') } else { 'http://127.0.0.1:6333' }
    $hostReachable = $false
    try {
        $resp = Invoke-WebRequest -Uri "$hostQdrant/readyz" -TimeoutSec 3 -UseBasicParsing
        if ($resp.StatusCode -eq 200) { $hostReachable = $true }
    } catch { }

    $metaRaw = ''
    if ($hostReachable) {
        $tmpPy = Join-Path $env:TEMP ("qdrant_bak_{0}.py" -f $stamp)
        [System.IO.File]::WriteAllText($tmpPy, $qdrantSnapScript, (New-Object System.Text.UTF8Encoding($false)))
        $prevQdrantApiKey = $env:QDRANT_API_KEY
        $env:QDRANT_API_KEY = $QdrantApiKey
        try {
            $metaRaw = (& $Python -X utf8 $tmpPy $hostQdrant $QdrantCollection $snapDest | Out-String).Trim()
            if ($LASTEXITCODE -ne 0) { throw 'Qdrant 快照脚本执行失败' }
        } finally {
            $env:QDRANT_API_KEY = $prevQdrantApiKey
            Remove-Item -LiteralPath $tmpPy -Force -ErrorAction SilentlyContinue
        }
        $qdrantSnapRel = "qdrant/$QdrantCollection.snapshot"
    } elseif ($Mode -eq 'docker') {
        $cSnap = "/tmp/${QdrantCollection}_${stamp}.snapshot"
        $metaRaw = ($qdrantSnapScript | & docker compose -f $composeFile exec -T -e "QDRANT_API_KEY=$QdrantApiKey" rag-service python - 'http://qdrant:6333' $QdrantCollection $cSnap | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Docker 内执行 Qdrant 快照失败: $metaRaw" }
        & docker compose -f $composeFile cp "rag-service:$cSnap" $snapDest
        if ($LASTEXITCODE -ne 0) { throw '拷贝 Qdrant 快照失败' }
        & docker compose -f $composeFile exec -T rag-service rm -f $cSnap | Out-Null
        $qdrantSnapRel = "qdrant/$QdrantCollection.snapshot"
    } else {
        Write-Warning 'Qdrant 不可达，尝试回退至本地 Chroma vector_data 备份...'
        $actualVectorStore = 'chroma'
    }

    if ($qdrantSnapRel -and $metaRaw) {
        $metaObj = $metaRaw | ConvertFrom-Json
        $qdrantPointsCount = [int]$metaObj.points_count
        $qdrantVersionsJson = ($metaObj.versions | ConvertTo-Json -Depth 10 -Compress)
        if (-not $qdrantVersionsJson) { $qdrantVersionsJson = '{}' }
        Write-Host "[2/4] Qdrant 快照完成: $qdrantSnapRel (points_count=$qdrantPointsCount)"
    }
}

if ($actualVectorStore -eq 'chroma') {
    $chromaZip = Join-Path $OutputDir 'vector_data.zip'
    if ($Mode -eq 'docker') {
        $tmpVd = Join-Path $env:TEMP ("vd_bak_{0}" -f $stamp)
        New-Item -ItemType Directory -Path $tmpVd -Force | Out-Null
        try {
            & docker compose -f $composeFile cp 'rag-service:/data/vector_data' $tmpVd
            Compress-Archive -Path (Join-Path $tmpVd 'vector_data') -DestinationPath $chromaZip -Force
            $chromaArchiveRel = 'vector_data.zip'
        } finally {
            Remove-Item -LiteralPath $tmpVd -Recurse -Force -ErrorAction SilentlyContinue
        }
    } else {
        $localVd = if ($env:RAG_VECTOR_DB_PATH) { $env:RAG_VECTOR_DB_PATH } else { Join-Path $repoRoot 'rag-service\vector_data' }
        if (Test-Path -LiteralPath $localVd) {
            Compress-Archive -Path $localVd -DestinationPath $chromaZip -Force
            $chromaArchiveRel = 'vector_data.zip'
        }
    }
    if ($chromaArchiveRel) {
        Write-Host "[2/4] Chroma vector_data 备份完成: $chromaArchiveRel"
    }
}

# 3. 打包上传文档目录 -> uploads.zip
$uploadsZip = Join-Path $OutputDir 'uploads.zip'
Write-Host "[3/4] 打包上传文档目录 -> $uploadsZip ..."
if ($Mode -eq 'docker') {
    $tmpUp = Join-Path $env:TEMP ("uploads_bak_{0}" -f $stamp)
    New-Item -ItemType Directory -Path $tmpUp -Force | Out-Null
    try {
        & docker compose -f $composeFile exec -T backend mkdir -p /data/uploads | Out-Null
        & docker compose -f $composeFile cp 'backend:/data/uploads' $tmpUp
        Compress-Archive -Path (Join-Path $tmpUp 'uploads') -DestinationPath $uploadsZip -Force
    } finally {
        Remove-Item -LiteralPath $tmpUp -Recurse -Force -ErrorAction SilentlyContinue
    }
} else {
    $localUploads = if ($env:UPLOAD_ROOT) { $env:UPLOAD_ROOT } else { Join-Path $repoRoot 'rag-service\data\uploads' }
    New-Item -ItemType Directory -Path $localUploads -Force | Out-Null
    Compress-Archive -Path $localUploads -DestinationPath $uploadsZip -Force
}
Write-Host ("[3/4] 上传文档打包完成 ({0} bytes)" -f (Get-Item -LiteralPath $uploadsZip).Length)

# 4. 生成 manifest.json
Write-Host '[4/4] 生成 manifest.json ...'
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
$mysqlReadyCount = [int]((Invoke-MySqlTsv "SELECT COUNT(*) FROM tender_documents WHERE status = 'ready';").Trim())
$docsSql = if ($hasDocVerCol -gt 0) {
    "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, COALESCE(doc_version, '') FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;"
} else {
    "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, '' FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;"
}
$docsTsv = Invoke-MySqlTsv $docsSql

$manifestPath = Join-Path $OutputDir 'manifest.json'
$manifestPy = @'
import json, sys

manifest_path, input_path = sys.argv[1:3]
with open(input_path, "r", encoding="utf-8") as fh:
    inp = json.load(fh)

backup_at = inp["backup_at"]
mode = inp["mode"]
db_name = inp["db_name"]
vector_store = inp["vector_store"]
qdrant_col = inp["qdrant_collection"]
qdrant_snap = inp.get("qdrant_snapshot") or ""
qdrant_points = inp.get("qdrant_points") or 0
chroma_arch = inp.get("chroma_archive") or ""
uploads_arch = inp.get("uploads_archive") or "uploads.zip"
mysql_ready_count = inp.get("mysql_ready_count") or 0
has_doc_ver_col = inp.get("has_doc_ver_col") or 0
qdrant_versions = json.loads(inp.get("qdrant_versions_raw") or "{}")
docs_tsv = inp.get("docs_tsv") or ""

tender_doc_versions = {}
for line in docs_tsv.splitlines():
    if not line.strip():
        continue
    parts = line.split("\t")
    tid, did, fname, chunk_cnt = parts[0], int(parts[1]), parts[2], int(parts[3])
    doc_ver = parts[4] if len(parts) > 4 else ""
    if not doc_ver:
        q_vers = (qdrant_versions.get(str(tid)) or {}).get(str(did)) or []
        if len(q_vers) == 1:
            doc_ver = q_vers[0]
    tender_doc_versions.setdefault(str(tid), []).append({
        "doc_id": did,
        "file_name": fname,
        "chunk_count": chunk_cnt,
        "doc_version": doc_ver,
    })
manifest = {
    "backup_at": backup_at,
    "mode": mode,
    "database": db_name,
    "vector_store": vector_store,
    "qdrant_collection": qdrant_col,
    "qdrant_snapshot": qdrant_snap or None,
    "qdrant_points_count": int(qdrant_points or 0),
    "chroma_archive": chroma_arch or None,
    "uploads_archive": uploads_arch,
    "mysql_ready_docs_count": int(mysql_ready_count or 0),
    "has_mysql_doc_version_column": bool(int(has_doc_ver_col or 0)),
    "tender_doc_versions": tender_doc_versions,
    "rpo_note": f"Snapshot captured at {backup_at}; RPO equals the interval between this backup and failure time.",
}
with open(manifest_path, "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, ensure_ascii=False, indent=2)
'@
$tmpManPy = Join-Path $env:TEMP ("manifest_{0}.py" -f $stamp)
$tmpManInput = Join-Path $env:TEMP ("manifest_in_{0}.json" -f $stamp)
$manifestInputJson = @{
    backup_at           = $backupAt
    mode                = $Mode
    db_name             = $DbName
    vector_store        = $actualVectorStore
    qdrant_collection   = $QdrantCollection
    qdrant_snapshot     = $qdrantSnapRel
    qdrant_points       = $qdrantPointsCount
    chroma_archive      = $chromaArchiveRel
    uploads_archive     = 'uploads.zip'
    mysql_ready_count   = $mysqlReadyCount
    has_doc_ver_col     = $hasDocVerCol
    qdrant_versions_raw = $qdrantVersionsJson
    docs_tsv            = $docsTsv
} | ConvertTo-Json -Depth 5 -Compress
[System.IO.File]::WriteAllText($tmpManPy, $manifestPy, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText($tmpManInput, $manifestInputJson, (New-Object System.Text.UTF8Encoding($false)))
try {
    & $Python -X utf8 $tmpManPy $manifestPath $tmpManInput
    if ($LASTEXITCODE -ne 0) { throw '生成 manifest.json 失败' }
} finally {
    Remove-Item -LiteralPath $tmpManPy, $tmpManInput -Force -ErrorAction SilentlyContinue
}

Write-Host '=================================================================='
Write-Host '[BACKUP] 备份完成!'
Write-Host "  目录: $OutputDir"
Write-Host "  manifest: $manifestPath"
Write-Host "  MySQL ready 文档数: $mysqlReadyCount"
Write-Host '=================================================================='
