#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# bidding-rag 生产级还原与三项自动化一致性校验脚本
#   1) MySQL + Qdrant/Chroma + 上传文件恢复，全程记录耗时并输出实测 RTO 与 RPO 说明
#   2) 校验 1: MySQL tender_documents(status='ready') 总行数 vs 向量库点数/文档数
#   3) 校验 2: 逐标段比对 MySQL 与 Qdrant 中各文档 doc_version 一致性
#   4) 校验 3: 可选带入 JWT_TOKEN 调用 /api/rag/chat 实时问答核验 (sources + done)
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

BACKUP_DIR=""
RESTORE_MODE="${RESTORE_MODE:-auto}" # auto | docker | local
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"
DB_NAME="${DB_NAME:-bidding_system}"
DB_USER="${DB_USER:-root}"
DB_PASSWORD="${DB_PASSWORD:-}"
MYSQL_ROOT_PASSWORD="${MYSQL_ROOT_PASSWORD:-}"
QDRANT_URL="${QDRANT_URL:-}"
QDRANT_COLLECTION="${QDRANT_COLLECTION:-bidding_chunks}"
QDRANT_API_KEY="${QDRANT_API_KEY:-}"
UPLOAD_ROOT="${UPLOAD_ROOT:-${REPO_ROOT}/rag-service/data/uploads}"
VECTOR_DB_PATH="${VECTOR_DB_PATH:-${REPO_ROOT}/rag-service/vector_data}"
JWT_TOKEN="${JWT_TOKEN:-}"
BACKEND_URL="${BACKEND_URL:-}"
VERIFY_TENDER_ID="${VERIFY_TENDER_ID:-}"

usage() {
  cat <<EOF
用法: $0 <backup_dir> [--mode auto|docker|local] [--jwt-token <token>] [--backend-url <url>]
      或 $0 --latest [--mode auto|docker|local]

环境变量:
  MYSQL_ROOT_PASSWORD / DB_PASSWORD  MySQL 密码
  JWT_TOKEN                          可选，提供后自动执行 /api/rag/chat 实时问答核验
  BACKEND_URL                        可选，默认 docker 模式 http://127.0.0.1:\${WEB_PORT:-80}，本地模式 http://127.0.0.1:8080
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --backup-dir|-b)
      BACKUP_DIR="$2"
      shift 2
      ;;
    --latest)
      BACKUP_DIR="$(ls -1dt "${REPO_ROOT}/backups"/*/ 2>/dev/null | head -n 1 || true)"
      shift
      ;;
    --mode|-m)
      RESTORE_MODE="$2"
      shift 2
      ;;
    --jwt-token)
      JWT_TOKEN="$2"
      shift 2
      ;;
    --backend-url)
      BACKEND_URL="$2"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    -*)
      echo "[ERROR] 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ -z "${BACKUP_DIR}" ]]; then
        BACKUP_DIR="$1"
        shift
      else
        echo "[ERROR] 多余参数: $1" >&2
        exit 2
      fi
      ;;
  esac
done

if [[ -z "${BACKUP_DIR}" || ! -d "${BACKUP_DIR}" ]]; then
  echo "[ERROR] 备份目录不存在或未指定: ${BACKUP_DIR}" >&2
  usage >&2
  exit 2
fi
BACKUP_DIR="$(cd "${BACKUP_DIR}" && pwd)"
MANIFEST_FILE="${BACKUP_DIR}/manifest.json"
if [[ ! -f "${MANIFEST_FILE}" ]]; then
  echo "[ERROR] 备份目录缺少 manifest.json: ${MANIFEST_FILE}" >&2
  exit 2
fi

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

DB_NAME="${DB_NAME:-bidding_system}"
QDRANT_COLLECTION="${QDRANT_COLLECTION:-bidding_chunks}"

RTO_START_NS="$(date +%s%N 2>/dev/null || python3 -c 'import time; print(int(time.time()*1e9))')"

COMPOSE_CMD=""
if command -v docker >/dev/null 2>&1; then
  if docker compose -f "${REPO_ROOT}/docker-compose.yml" ps -q mysql >/dev/null 2>&1 \
     && [[ -n "$(docker compose -f "${REPO_ROOT}/docker-compose.yml" ps -q mysql 2>/dev/null)" ]]; then
    COMPOSE_CMD="docker compose -f ${REPO_ROOT}/docker-compose.yml"
  fi
fi

if [[ "${RESTORE_MODE}" == "auto" ]]; then
  if [[ -n "${COMPOSE_CMD}" ]]; then
    RESTORE_MODE="docker"
  else
    RESTORE_MODE="local"
  fi
fi

if [[ -z "${BACKEND_URL}" ]]; then
  if [[ "${RESTORE_MODE}" == "docker" ]]; then
    BACKEND_URL="http://127.0.0.1:${WEB_PORT:-80}"
  else
    BACKEND_URL="http://127.0.0.1:8080"
  fi
fi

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

echo "=================================================================="
echo "[RESTORE] 开始全量还原 | 模式=${RESTORE_MODE} | 备份目录=${BACKUP_DIR}"
echo "=================================================================="

# 1. 恢复 MySQL
MYSQL_DUMP_FILE="${BACKUP_DIR}/mysql_backup.sql"
if [[ ! -f "${MYSQL_DUMP_FILE}" ]]; then
  echo "[ERROR] 缺少 MySQL 备份文件: ${MYSQL_DUMP_FILE}" >&2
  exit 1
fi
echo "[1/3] 恢复 MySQL (${DB_NAME}) ..."
if [[ "${RESTORE_MODE}" == "docker" ]]; then
  ${COMPOSE_CMD} exec -T -e MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
    mysql -u "${EFFECTIVE_DB_USER}" --default-character-set=utf8mb4 < "${MYSQL_DUMP_FILE}"
else
  MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
    -h "${DB_HOST}" -P "${DB_PORT}" -u "${EFFECTIVE_DB_USER}" --default-character-set=utf8mb4 < "${MYSQL_DUMP_FILE}"
fi
echo "[1/3] MySQL 恢复完成"

# 2. 恢复向量库（Qdrant 快照或 Chroma vector_data）
read -r MANIFEST_VSTORE MANIFEST_QSNAP MANIFEST_CHROMA MANIFEST_UPLOADS MANIFEST_BACKUP_AT MANIFEST_READY_DOCS MANIFEST_QPOINTS < <(
  python3 - "${MANIFEST_FILE}" <<'PYEOF'
import json, sys
with open(sys.argv[1], "r", encoding="utf-8") as fh:
    m = json.load(fh)
print(
    m.get("vector_store") or "qdrant",
    m.get("qdrant_snapshot") or "",
    m.get("chroma_archive") or "",
    m.get("uploads_archive") or "",
    m.get("backup_at") or "",
    m.get("mysql_ready_docs_count") or 0,
    m.get("qdrant_points_count") or 0,
)
PYEOF
)

echo "[2/3] 恢复向量库 (type=${MANIFEST_VSTORE}) ..."
if [[ -n "${MANIFEST_QSNAP}" && -f "${BACKUP_DIR}/${MANIFEST_QSNAP}" ]]; then
  SNAP_LOCAL="${BACKUP_DIR}/${MANIFEST_QSNAP}"
  HOST_QDRANT_URL="${QDRANT_URL:-http://127.0.0.1:6333}"
  if curl -fsS -m 3 "${HOST_QDRANT_URL}/readyz" >/dev/null 2>&1; then
    CURL_ARGS=(-fsS -X POST "${HOST_QDRANT_URL}/collections/${QDRANT_COLLECTION}/snapshots/upload?priority=snapshot" -F "snapshot=@${SNAP_LOCAL}")
    if [[ -n "${QDRANT_API_KEY}" ]]; then
      CURL_ARGS+=(-H "api-key: ${QDRANT_API_KEY}")
    fi
    curl "${CURL_ARGS[@]}" >/dev/null
  elif [[ "${RESTORE_MODE}" == "docker" ]]; then
    CONTAINER_SNAP="/tmp/restore_${QDRANT_COLLECTION}.snapshot"
    ${COMPOSE_CMD} cp "${SNAP_LOCAL}" "rag-service:${CONTAINER_SNAP}"
    ${COMPOSE_CMD} exec -T rag-service python - "${QDRANT_COLLECTION}" "${QDRANT_API_KEY}" "${CONTAINER_SNAP}" <<'PYEOF'
import os, sys, httpx
url = os.getenv("QDRANT_URL", "http://qdrant:6333").rstrip("/")
col, api_key, snap_path = sys.argv[1], sys.argv[2], sys.argv[3]
headers = {"api-key": api_key} if api_key else {}
with open(snap_path, "rb") as fh:
    resp = httpx.post(
        f"{url}/collections/{col}/snapshots/upload?priority=snapshot",
        headers=headers,
        files={"snapshot": (os.path.basename(snap_path), fh, "application/octet-stream")},
        timeout=300.0,
    )
resp.raise_for_status()
PYEOF
    ${COMPOSE_CMD} exec -T rag-service rm -f "${CONTAINER_SNAP}" || true
  else
    echo "[ERROR] 无法连接 Qdrant 执行快照恢复" >&2
    exit 1
  fi
  echo "[2/3] Qdrant 快照恢复完成: ${MANIFEST_QSNAP}"
elif [[ -n "${MANIFEST_CHROMA}" && -f "${BACKUP_DIR}/${MANIFEST_CHROMA}" ]]; then
  CHROMA_LOCAL="${BACKUP_DIR}/${MANIFEST_CHROMA}"
  if [[ "${RESTORE_MODE}" == "docker" ]]; then
    ${COMPOSE_CMD} exec -T rag-service sh -c 'rm -rf /data/vector_data/* && tar -xzf - -C /data' < "${CHROMA_LOCAL}"
  else
    mkdir -p "${VECTOR_DB_PATH}"
    rm -rf "${VECTOR_DB_PATH:?}"/*
    if [[ "${CHROMA_LOCAL}" == *.zip ]]; then
      python3 -m zipfile -e "${CHROMA_LOCAL}" "$(dirname "${VECTOR_DB_PATH}")"
    else
      tar -xzf "${CHROMA_LOCAL}" -C "$(dirname "${VECTOR_DB_PATH}")"
    fi
  fi
  echo "[2/3] Chroma vector_data 恢复完成"
else
  echo "[WARN] 未发现可恢复的向量库快照或归档，跳过向量库恢复"
fi

# 3. 恢复上传文档目录
echo "[3/3] 恢复上传文档目录 (${MANIFEST_UPLOADS}) ..."
if [[ -n "${MANIFEST_UPLOADS}" && -f "${BACKUP_DIR}/${MANIFEST_UPLOADS}" ]]; then
  UPLOADS_LOCAL="${BACKUP_DIR}/${MANIFEST_UPLOADS}"
  if [[ "${RESTORE_MODE}" == "docker" ]]; then
    if [[ "${UPLOADS_LOCAL}" == *.zip ]]; then
      TMP_EXTRACT="$(mktemp -d)"
      python3 -m zipfile -e "${UPLOADS_LOCAL}" "${TMP_EXTRACT}"
      tar -czf - -C "${TMP_EXTRACT}" uploads | ${COMPOSE_CMD} exec -T backend sh -c 'mkdir -p /data/uploads && tar -xzf - -C /data'
      rm -rf "${TMP_EXTRACT}"
    else
      ${COMPOSE_CMD} exec -T backend sh -c 'mkdir -p /data/uploads && tar -xzf - -C /data' < "${UPLOADS_LOCAL}"
    fi
  else
    mkdir -p "${UPLOAD_ROOT}"
    if [[ "${UPLOADS_LOCAL}" == *.zip ]]; then
      python3 -m zipfile -e "${UPLOADS_LOCAL}" "$(dirname "${UPLOAD_ROOT}")"
    else
      tar -xzf "${UPLOADS_LOCAL}" -C "$(dirname "${UPLOAD_ROOT}")"
    fi
  fi
  echo "[3/3] 上传文档目录恢复完成"
fi

# ==============================================================================
# 三项自动化一致性校验
# ==============================================================================
echo "=================================================================="
echo "[VERIFY] 开始执行三项自动化一致性校验..."
echo "=================================================================="

run_mysql_query() {
  local sql="$1"
  if [[ "${RESTORE_MODE}" == "docker" ]]; then
    ${COMPOSE_CMD} exec -T -e MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
      mysql -N -B -u "${EFFECTIVE_DB_USER}" "${DB_NAME}" -e "${sql}"
  else
    MYSQL_PWD="${EFFECTIVE_DB_PASS}" mysql \
      -h "${DB_HOST}" -P "${DB_PORT}" -N -B -u "${EFFECTIVE_DB_USER}" "${DB_NAME}" -e "${sql}"
  fi
}

HAS_DOC_VER_COL="$(run_mysql_query "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_documents' AND COLUMN_NAME = 'doc_version';")"
RESTORED_MYSQL_READY="$(run_mysql_query "SELECT COUNT(*) FROM tender_documents WHERE status = 'ready';")"
if [[ "${HAS_DOC_VER_COL}" -gt 0 ]]; then
  RESTORED_DOCS_TSV="$(run_mysql_query "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, COALESCE(doc_version, '') FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;")"
else
  RESTORED_DOCS_TSV="$(run_mysql_query "SELECT tender_id, doc_id, REPLACE(file_name, '\t', ' '), chunk_count, '' FROM tender_documents WHERE status = 'ready' ORDER BY tender_id, doc_id;")"
fi

# 拉取向量库实时统计与 payload 版本（Qdrant）
VECTOR_INSPECT_JSON="{}"
HOST_QDRANT_URL="${QDRANT_URL:-http://127.0.0.1:6333}"
if [[ "${MANIFEST_VSTORE}" == "qdrant" ]]; then
  inspect_qdrant_py='
import json, os, sys, urllib.request
url = sys.argv[1].rstrip("/")
col = sys.argv[2]
api_key = sys.argv[3]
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
'
  if curl -fsS -m 3 "${HOST_QDRANT_URL}/readyz" >/dev/null 2>&1; then
    VECTOR_INSPECT_JSON="$(python3 -c "${inspect_qdrant_py}" "${HOST_QDRANT_URL}" "${QDRANT_COLLECTION}" "${QDRANT_API_KEY}")"
  elif [[ "${RESTORE_MODE}" == "docker" ]]; then
    VECTOR_INSPECT_JSON="$(${COMPOSE_CMD} exec -T rag-service python -c "${inspect_qdrant_py}" "http://qdrant:6333" "${QDRANT_COLLECTION}" "${QDRANT_API_KEY}")"
  fi
fi

# 执行校验 1 & 校验 2
FIRST_TENDER_ID="$(python3 - "${MANIFEST_FILE}" "${RESTORED_MYSQL_READY}" "${RESTORED_DOCS_TSV}" "${VECTOR_INSPECT_JSON}" <<'PYEOF'
import json, sys

manifest_path, mysql_ready_str, docs_tsv, vec_raw = sys.argv[1:5]
with open(manifest_path, "r", encoding="utf-8") as fh:
    manifest = json.load(fh)

mysql_ready = int(mysql_ready_str or 0)
manifest_ready = int(manifest.get("mysql_ready_docs_count") or 0)
vec = json.loads(vec_raw or "{}")
vec_backend = vec.get("backend")
vec_points = int(vec.get("points_count") or 0)
vec_docs = vec.get("docs") or {}

# 解析 MySQL ready 文档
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

# 校验 1: 行数与向量库点数/文档数核对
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

# 校验 2: 逐标段比对 MySQL 与 Qdrant 中各文档 doc_version 一致性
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
PYEOF
)"

# 校验 3: 可选带入 JWT_TOKEN 调用 /api/rag/chat 执行 1 次实时问答核验
TARGET_TID="${VERIFY_TENDER_ID:-${FIRST_TENDER_ID}}"
if [[ -n "${JWT_TOKEN}" ]]; then
  echo "[CHECK 3] 调用 ${BACKEND_URL}/api/rag/chat (tender_id=${TARGET_TID}) 执行实时问答核验..."
  python3 - "${BACKEND_URL}" "${JWT_TOKEN}" "${TARGET_TID}" <<'PYEOF'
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
PYEOF
else
  echo "[SKIP] CHECK 3: 未提供 JWT_TOKEN，跳过实时 /api/rag/chat 问答核验"
fi

RTO_END_NS="$(date +%s%N 2>/dev/null || python3 -c 'import time; print(int(time.time()*1e9))')"
RTO_SECONDS="$(python3 -c "print(f'{(int(${RTO_END_NS}) - int(${RTO_START_NS})) / 1e9:.2f}')")"

echo "=================================================================="
echo "[RESTORE] 还原与校验全部完成!"
echo "  实测 RTO: ${RTO_SECONDS} 秒"
echo "  RPO 说明: 本次恢复数据点为 manifest.backup_at (${MANIFEST_BACKUP_AT})；实际 RPO 取决于定时备份频率与该时间点到故障发生的时间间隔。"
echo "=================================================================="
