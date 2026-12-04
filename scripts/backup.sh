#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# bidding-rag 生产级全量备份脚本 (MySQL + Qdrant/Chroma 向量库 + 上传文档 + manifest.json)
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

OUTPUT_DIR=""
BACKUP_MODE="${BACKUP_MODE:-auto}" # auto | docker | local
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"
DB_NAME="${DB_NAME:-bidding_system}"
DB_USER="${DB_USER:-root}"
DB_PASSWORD="${DB_PASSWORD:-}"
MYSQL_ROOT_PASSWORD="${MYSQL_ROOT_PASSWORD:-}"
VECTOR_STORE="${VECTOR_STORE:-qdrant}"
QDRANT_URL="${QDRANT_URL:-}"
QDRANT_COLLECTION="${QDRANT_COLLECTION:-bidding_chunks}"
QDRANT_API_KEY="${QDRANT_API_KEY:-}"
UPLOAD_ROOT="${UPLOAD_ROOT:-${REPO_ROOT}/rag-service/data/uploads}"
VECTOR_DB_PATH="${VECTOR_DB_PATH:-${REPO_ROOT}/rag-service/vector_data}"

usage() {
  cat <<EOF
用法: $0 [--output-dir <dir>] [--mode auto|docker|local]

环境变量:
  MYSQL_ROOT_PASSWORD / DB_PASSWORD  MySQL 密码
  DB_NAME (默认 bidding_system)
  QDRANT_URL / QDRANT_COLLECTION (默认 bidding_chunks)
  VECTOR_STORE (默认 qdrant，兼容 chroma)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir|-o)
      OUTPUT_DIR="$2"
      shift 2
      ;;
    --mode|-m)
      BACKUP_MODE="$2"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# 加载根目录 .env（若存在且未显式传入环境变量）
if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

DB_NAME="${DB_NAME:-bidding_system}"
QDRANT_COLLECTION="${QDRANT_COLLECTION:-bidding_chunks}"
VECTOR_STORE="${VECTOR_STORE:-qdrant}"

TIMESTAMP="$(date -u +%Y%m%d_%H%M%S)"
BACKUP_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
if [[ -z "${OUTPUT_DIR}" ]]; then
  OUTPUT_DIR="${REPO_ROOT}/backups/${TIMESTAMP}"
fi
mkdir -p "${OUTPUT_DIR}"
OUTPUT_DIR="$(cd "${OUTPUT_DIR}" && pwd)"

echo "=================================================================="
echo "[BACKUP] 开始全量备份 @ ${BACKUP_AT}"
echo "[BACKUP] 输出目录: ${OUTPUT_DIR}"
echo "=================================================================="

# 检测运行模式（Docker Compose vs 本地）
COMPOSE_CMD=""
if command -v docker >/dev/null 2>&1; then
  if docker compose -f "${REPO_ROOT}/docker-compose.yml" ps -q mysql >/dev/null 2>&1 \
     && [[ -n "$(docker compose -f "${REPO_ROOT}/docker-compose.yml" ps -q mysql 2>/dev/null)" ]]; then
    COMPOSE_CMD="docker compose -f ${REPO_ROOT}/docker-compose.yml"
  fi
fi

if [[ "${BACKUP_MODE}" == "auto" ]]; then
  if [[ -n "${COMPOSE_CMD}" ]]; then
    BACKUP_MODE="docker"
  else
    BACKUP_MODE="local"
  fi
fi
echo "[BACKUP] 运行模式: ${BACKUP_MODE}"

# 确定 MySQL 认证
EFFECTIVE_DB_USER="root"
EFFECTIVE_DB_PASS="${MYSQL_ROOT_PASSWORD}"
if [[ -z "${EFFECTIVE_DB_PASS}" ]]; then
  EFFECTIVE_DB_USER="${DB_USER:-bidding}"
  EFFECTIVE_DB_PASS="${DB_PASSWORD}"
fi
if [[ -z "${EFFECTIVE_DB_PASS}" ]]; then
  echo "[ERROR] 请配置 MYSQL_ROOT_PASSWORD 或 DB_PASSWORD" >&2
  exit 1
fi

# 1. 导出 MySQL（强制一致性参数）
MYSQL_DUMP_FILE="${OUTPUT_DIR}/mysql_backup.sql"
echo "[1/4] 导出 MySQL (${DB_NAME}) -> ${MYSQL_DUMP_FILE} ..."
if [[ "${BACKUP_MODE}" == "docker" ]]; then
  ${COMPOSE_CMD} exec -T -e MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
    mysqldump \
      -u "${EFFECTIVE_DB_USER}" \
      --single-transaction \
      --routines \
      --triggers \
      --set-gtid-purged=OFF \
      --default-character-set=utf8mb4 \
      --databases "${DB_NAME}" \
      > "${MYSQL_DUMP_FILE}"
else
  MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysqldump \
    -h "${DB_HOST}" -P "${DB_PORT}" -u "${EFFECTIVE_DB_USER}" \
    --single-transaction \
    --routines \
    --triggers \
    --set-gtid-purged=OFF \
    --default-character-set=utf8mb4 \
    --databases "${DB_NAME}" \
    > "${MYSQL_DUMP_FILE}"
fi
echo "[1/4] MySQL 导出完成 ($(wc -c < "${MYSQL_DUMP_FILE}") bytes)"

# 2. 备份向量库（优先 Qdrant Snapshot API，兼容本地 Chroma）
QDRANT_SNAPSHOT_REL=""
QDRANT_POINTS_COUNT=0
CHROMA_ARCHIVE_REL=""
ACTUAL_VECTOR_STORE="${VECTOR_STORE}"
QDRANT_DOC_VERSIONS_JSON="{}"

run_qdrant_backup_via_python() {
  local target_url="$1"
  local snapshot_out="$2"
  python3 - "$target_url" "${QDRANT_COLLECTION}" "${QDRANT_API_KEY}" "$snapshot_out" <<'PYEOF'
import json, sys, urllib.request, urllib.error

url, col, api_key, out_path = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4]
headers = {}
if api_key:
    headers["api-key"] = api_key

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
    raise RuntimeError(f"Qdrant snapshot response missing name: {snap_resp}")

dl_req = urllib.request.Request(f"{url}/collections/{col}/snapshots/{snap_name}", headers=headers, method="GET")
with urllib.request.urlopen(dl_req, timeout=300) as resp, open(out_path, "wb") as fh:
    while True:
        chunk = resp.read(1024 * 1024)
        if not chunk:
            break
        fh.write(chunk)

# 汇总 Qdrant payload 中的 (tender_id, doc_id) -> doc_version 供对账校验
versions = {}
offset = None
while True:
    body = {"limit": 500, "with_payload": ["tender_id", "doc_id", "doc_version"], "with_vector": False}
    if offset is not None:
        body["offset"] = offset
    sc = req("POST", f"/collections/{col}/points/scroll", body)
    res = sc.get("result") or {}
    pts = res.get("points") or []
    for pt in pts:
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
PYEOF
}

echo "[2/4] 备份向量库 (VECTOR_STORE=${VECTOR_STORE}) ..."
if [[ "${VECTOR_STORE}" == "qdrant" ]]; then
  mkdir -p "${OUTPUT_DIR}/qdrant"
  SNAPSHOT_DEST="${OUTPUT_DIR}/qdrant/${QDRANT_COLLECTION}.snapshot"
  HOST_QDRANT_URL="${QDRANT_URL:-http://127.0.0.1:6333}"

  if command -v python3 >/dev/null 2>&1 && curl -fsS -m 3 "${HOST_QDRANT_URL}/readyz" >/dev/null 2>&1; then
    QDRANT_META_JSON="$(run_qdrant_backup_via_python "${HOST_QDRANT_URL}" "${SNAPSHOT_DEST}")"
    QDRANT_SNAPSHOT_REL="qdrant/${QDRANT_COLLECTION}.snapshot"
  elif [[ "${BACKUP_MODE}" == "docker" ]]; then
    CONTAINER_SNAP="/tmp/${QDRANT_COLLECTION}_${TIMESTAMP}.snapshot"
    QDRANT_META_JSON="$(${COMPOSE_CMD} exec -T rag-service python - "${QDRANT_COLLECTION}" "${QDRANT_API_KEY}" "${CONTAINER_SNAP}" <<'PYEOF'
import json, os, sys, urllib.request

url = os.getenv("QDRANT_URL", "http://qdrant:6333").rstrip("/")
col, api_key, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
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
    raise RuntimeError(f"Qdrant snapshot response missing name: {snap_resp}")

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
PYEOF
)"
    ${COMPOSE_CMD} cp "rag-service:${CONTAINER_SNAP}" "${SNAPSHOT_DEST}"
    ${COMPOSE_CMD} exec -T rag-service rm -f "${CONTAINER_SNAP}" || true
    QDRANT_SNAPSHOT_REL="qdrant/${QDRANT_COLLECTION}.snapshot"
  else
    echo "[WARN] Qdrant 不可达，尝试回退至本地 Chroma vector_data 备份..."
    ACTUAL_VECTOR_STORE="chroma"
  fi

  if [[ -n "${QDRANT_SNAPSHOT_REL}" ]]; then
    read -r QDRANT_POINTS_COUNT QDRANT_DOC_VERSIONS_JSON < <(python3 -c '
import json, sys
d = json.loads(sys.argv[1])
print(d["points_count"], json.dumps(d["versions"], ensure_ascii=False))
' "${QDRANT_META_JSON}")
    echo "[2/4] Qdrant 快照完成: ${QDRANT_SNAPSHOT_REL} (points_count=${QDRANT_POINTS_COUNT})"
  fi
fi

if [[ "${ACTUAL_VECTOR_STORE}" == "chroma" ]]; then
  CHROMA_ARCHIVE_REL="vector_data.tar.gz"
  if [[ "${BACKUP_MODE}" == "docker" ]]; then
    ${COMPOSE_CMD} exec -T rag-service tar -czf - -C /data vector_data > "${OUTPUT_DIR}/${CHROMA_ARCHIVE_REL}"
  elif [[ -d "${VECTOR_DB_PATH}" ]]; then
    tar -czf "${OUTPUT_DIR}/${CHROMA_ARCHIVE_REL}" -C "$(dirname "${VECTOR_DB_PATH}")" "$(basename "${VECTOR_DB_PATH}")"
  else
    echo "[WARN] 未找到本地 vector_data 目录: ${VECTOR_DB_PATH}"
    CHROMA_ARCHIVE_REL=""
  fi
  if [[ -n "${CHROMA_ARCHIVE_REL}" ]]; then
    echo "[2/4] Chroma vector_data 备份完成: ${CHROMA_ARCHIVE_REL}"
  fi
fi

# 3. 打包上传文档目录 -> uploads.tar.gz
UPLOADS_ARCHIVE_REL="uploads.tar.gz"
echo "[3/4] 打包上传文档目录 -> ${OUTPUT_DIR}/${UPLOADS_ARCHIVE_REL} ..."
if [[ "${BACKUP_MODE}" == "docker" ]]; then
  ${COMPOSE_CMD} exec -T backend sh -c 'mkdir -p /data/uploads && tar -czf - -C /data uploads' > "${OUTPUT_DIR}/${UPLOADS_ARCHIVE_REL}"
else
  mkdir -p "${UPLOAD_ROOT}"
  tar -czf "${OUTPUT_DIR}/${UPLOADS_ARCHIVE_REL}" -C "$(dirname "${UPLOAD_ROOT}")" "$(basename "${UPLOAD_ROOT}")"
fi
echo "[3/4] 上传文档打包完成 ($(wc -c < "${OUTPUT_DIR}/${UPLOADS_ARCHIVE_REL}") bytes)"

# 4. 生成 manifest.json（记录 backup_at、mysql_ready_docs_count、逐标段 doc_version 汇总）
echo "[4/4] 生成 manifest.json ..."
run_mysql_query() {
  local sql="$1"
  if [[ "${BACKUP_MODE}" == "docker" ]]; then
    ${COMPOSE_CMD} exec -T -e MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
      mysql -N -B -u "${EFFECTIVE_DB_USER}" "${DB_NAME}" -e "${sql}"
  else
    MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
      -h "${DB_HOST}" -P "${DB_PORT}" -N -B -u "${EFFECTIVE_DB_USER}" "${DB_NAME}" -e "${sql}"
  fi
}

HAS_DOC_VER_COL="$(run_mysql_query "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_documents' AND COLUMN_NAME = 'doc_version';")"
MYSQL_READY_COUNT="$(run_mysql_query "SELECT COUNT(*) FROM tender_documents WHERE status = 'ready';")"

if [[ "${HAS_DOC_VER_COL}" -gt 0 ]]; then
  DOCS_TSV="$(run_mysql_query "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, COALESCE(doc_version, '') FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;")"
else
  DOCS_TSV="$(run_mysql_query "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, '' FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;")"
fi

MANIFEST_FILE="${OUTPUT_DIR}/manifest.json"
python3 - "${MANIFEST_FILE}" "${BACKUP_AT}" "${BACKUP_MODE}" "${DB_NAME}" "${ACTUAL_VECTOR_STORE}" "${QDRANT_COLLECTION}" "${QDRANT_SNAPSHOT_REL}" "${QDRANT_POINTS_COUNT}" "${CHROMA_ARCHIVE_REL}" "${UPLOADS_ARCHIVE_REL}" "${MYSQL_READY_COUNT}" "${HAS_DOC_VER_COL}" "${QDRANT_DOC_VERSIONS_JSON}" "${DOCS_TSV}" <<'PYEOF'
import json, sys

(
    manifest_path, backup_at, mode, db_name, vector_store, qdrant_col,
    qdrant_snap, qdrant_points, chroma_arch, uploads_arch,
    mysql_ready_count, has_doc_ver_col, qdrant_versions_raw, docs_tsv
) = sys.argv[1:15]

qdrant_versions = json.loads(qdrant_versions_raw or "{}")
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
PYEOF

echo "=================================================================="
echo "[BACKUP] 备份完成!"
echo "  目录: ${OUTPUT_DIR}"
echo "  manifest: ${MANIFEST_FILE}"
echo "  MySQL ready 文档数: ${MYSQL_READY_COUNT}"
echo "=================================================================="
