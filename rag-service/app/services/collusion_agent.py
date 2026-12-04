# -*- coding: utf-8 -*-
"""P0: 围标串标与雷同性排查引擎（规则与统计检索引擎，保持 CollusionAgent 兼容类名）。

实现说明（诚实定位）：
本模块为确定性规则与统计检索引擎（非大模型 Agent 推理），通过四层可解释算法输出审计线索：
1. 文件元数据同源性排查（带 UPLOAD_ROOT 白名单 + realpath 防目录穿越与任意文件读取）；
2. 正文异常雷同性排查：
   - 招标文件公共模板剔除（Template Stripping）：剔除与招标文件公共条款重合的 shingle，杜绝因引用招标要求导致的误报；
   - Shingling + MinHash 签名 + LSH 分桶召回（64 维签名、16 bands × 4 rows），替代 O(B^2 * C^2) 暴力全对全比对；
   - 跨容器数据打通：当投标条目提供 bid_doc_id 时，直接通过注入的 RAGService 按 (tender_id, bid_doc_id) 拉取已入库文本块，
     彻底摆脱跨容器本地磁盘依赖；
3. 报价规律性统计分析（总价雷同/整数比例阶梯 + 分项单价比例标准差检验）；
4. 综合风险定级（HIGH / MEDIUM / LOW / NORMAL）与审计监察建议生成。
"""

import hashlib
import logging
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from app.core.config import Config

logger = logging.getLogger("collusion_agent")

# 忽略的通用默认作者名（避免误报）
_GENERIC_AUTHORS = {
    "", "none", "null", "unknown", "未知", "admin", "administrator", "user",
    "microsoft office user", "wps", "wps office", "pc", "desktop", "lenovo",
    "hp", "dell", "author", "windows 用户", "system",
}

# MinHash + LSH 参数（64 维签名，16 bands × 4 rows：s=0.80 召回概率 99.98%，s=0.10 误撞率 0.16%）
_MINHASH_NUM_PERM = 64
_LSH_BANDS = 16
_LSH_ROWS = 4
_MERSENNE_PRIME = (1 << 61) - 1
_SHINGLE_K = 4

# 确定性通用哈希系数 (a_i, b_i)，保证跨进程/单测结果完全可复现
_MINHASH_PARAMS: List[Tuple[int, int]] = []
for _idx in range(_MINHASH_NUM_PERM):
    _digest = hashlib.sha256(f"bidding-rag-minhash-perm-{_idx}".encode("utf-8")).digest()
    _a = (int.from_bytes(_digest[:8], "little") % (_MERSENNE_PRIME - 1)) + 1
    _b = int.from_bytes(_digest[8:16], "little") % _MERSENNE_PRIME
    _MINHASH_PARAMS.append((_a, _b))


def _normalize_for_shingle(text: str) -> str:
    """归一化文本：去除空白及常见中英文标点，聚焦实质语义字符序列。"""
    return re.sub(r"[\s\r\n\t，。；：、！？,.;:!?\"'“”‘’（）()【】\[\]《》<>—\-_]+", "", text or "").lower()


def extract_shingles(text: str, k: int = _SHINGLE_K) -> Set[str]:
    """提取归一化文本的字符级 k-shingles 集合。"""
    cleaned = _normalize_for_shingle(text)
    if not cleaned:
        return set()
    if len(cleaned) < k:
        return {cleaned}
    return {cleaned[i : i + k] for i in range(len(cleaned) - k + 1)}


def _hash_shingle_64(shingle: str) -> int:
    return int.from_bytes(
        hashlib.blake2b(shingle.encode("utf-8"), digest_size=8).digest(),
        "little",
    ) % _MERSENNE_PRIME


def compute_minhash_signature(shingles: Set[str]) -> Tuple[int, ...]:
    """基于 64 组确定性通用线性哈希计算 MinHash 签名。"""
    if not shingles:
        return tuple(_MERSENNE_PRIME for _ in range(_MINHASH_NUM_PERM))
    hashed = [_hash_shingle_64(s) for s in shingles]
    sig: List[int] = []
    p = _MERSENNE_PRIME
    for a, b in _MINHASH_PARAMS:
        min_val = p
        for h in hashed:
            val = (a * h + b) % p
            if val < min_val:
                min_val = val
        sig.append(min_val)
    return tuple(sig)


def estimate_minhash_jaccard(sig_a: Sequence[int], sig_b: Sequence[int]) -> float:
    """使用两条 MinHash 签名的逐位一致率估算 Jaccard 相似度。"""
    if not sig_a or not sig_b or len(sig_a) != len(sig_b):
        return 0.0
    matches = sum(1 for x, y in zip(sig_a, sig_b) if x == y)
    return matches / len(sig_a)


class CollusionAgent:
    """围标串标与雷同性排查引擎（规则与统计检索引擎；保持历史类名兼容）。"""

    def __init__(
        self,
        rag_service: Any = None,
        upload_root: Optional[str] = None,
        rag_service_provider: Optional[Callable[[], Any]] = None,
    ):
        self.rag_service = rag_service
        self._rag_service_provider = rag_service_provider
        self._upload_root = upload_root

    def _get_upload_root(self) -> str:
        raw = self._upload_root or os.getenv("UPLOAD_ROOT") or Config.UPLOAD_ROOT
        return os.path.realpath(raw)

    def _validate_safe_path(self, file_path: str) -> Optional[str]:
        """校验 file_path 必须严格位于白名单 UPLOAD_ROOT 目录内（realpath 防符号链接与 ../ 目录穿越）。"""
        if not file_path or not isinstance(file_path, str):
            return None
        root_real = self._get_upload_root()
        try:
            target_real = os.path.realpath(file_path)
            common = os.path.commonpath([os.path.normcase(root_real), os.path.normcase(target_real)])
        except ValueError:
            # Windows 跨盘符（如 C:\ vs E:\）触发 ValueError，直接判定越界
            logger.warning("拦截越界文件路径访问（跨盘符）path=%s upload_root=%s", file_path, root_real)
            return None

        if common != os.path.normcase(root_real) or os.path.normcase(target_real) == os.path.normcase(root_real):
            logger.warning("拦截越界文件路径访问（目录穿越/白名单外）path=%s resolved=%s upload_root=%s",
                           file_path, target_real, root_real)
            return None
        return target_real

    def _resolve_rag_service(self) -> Any:
        if self.rag_service is not None:
            return self.rag_service
        if self._rag_service_provider is not None:
            try:
                self.rag_service = self._rag_service_provider()
                return self.rag_service
            except Exception as exc:
                logger.warning("按需获取 RAGService 失败（跳过向量库拉取）: %s", exc)
        return None

    def extract_file_metadata(self, file_path: str) -> Dict[str, Any]:
        """安全提取白名单目录内 docx / pdf 文件的元数据属性（越界路径直接拒绝并告警）。"""
        result: Dict[str, Any] = {
            "file_path": file_path,
            "file_type": "",
            "author": "",
            "last_modified_by": "",
            "creator": "",
            "created_at": "",
            "modified_at": "",
            "software_version": "",
            "title": "",
            "revision": "",
        }

        safe_path = self._validate_safe_path(file_path)
        if not safe_path or not os.path.isfile(safe_path):
            return result

        ext = os.path.splitext(safe_path)[1].lower()
        result["file_type"] = ext.lstrip(".")

        if ext == ".docx":
            try:
                from docx import Document
                doc = Document(safe_path)
                core = doc.core_properties
                if core:
                    result["author"] = (core.author or "").strip()
                    result["last_modified_by"] = (core.last_modified_by or "").strip()
                    result["title"] = (core.title or "").strip()
                    result["revision"] = str(core.revision) if core.revision is not None else ""
                    if core.created:
                        result["created_at"] = core.created.strftime("%Y-%m-%d %H:%M:%S")
                    if core.modified:
                        result["modified_at"] = core.modified.strftime("%Y-%m-%d %H:%M:%S")
            except Exception as e:
                logger.warning("解析 docx 元数据异常 path=%s err=%s", safe_path, e)

        elif ext == ".pdf":
            try:
                import fitz
                with fitz.open(safe_path) as doc:
                    meta = doc.metadata or {}
                    result["author"] = (meta.get("author") or "").strip()
                    result["creator"] = (meta.get("creator") or "").strip()
                    result["software_version"] = (meta.get("producer") or "").strip()
                    result["title"] = (meta.get("title") or "").strip()
                    result["last_modified_by"] = result["author"] or result["creator"]

                    c_date = meta.get("creationDate") or ""
                    m_date = meta.get("modDate") or ""
                    result["created_at"] = self._format_pdf_date(c_date)
                    result["modified_at"] = self._format_pdf_date(m_date)
            except Exception as e:
                logger.warning("解析 pdf 元数据异常 path=%s err=%s", safe_path, e)

        return result

    @staticmethod
    def _format_pdf_date(pdf_date: str) -> str:
        """解析并格式化 PDF 内部日期格式 (D:YYYYMMDDHHmmSS...)."""
        if not pdf_date:
            return ""
        clean = pdf_date.strip()
        if clean.startswith("D:"):
            clean = clean[2:]
        clean = re.sub(r"[^\d]", "", clean)
        if len(clean) >= 14:
            try:
                dt = datetime.strptime(clean[:14], "%Y%m%d%H%M%S")
                return dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
        return pdf_date

    @staticmethod
    def _extract_char_ngrams(text: str, n: int = 2) -> Set[str]:
        """提取文本字符级 N-gram 集合（过滤纯空格和无意义标点）."""
        cleaned = re.sub(r"[\s\r\n\t]+", "", text or "")
        if len(cleaned) < n:
            return {cleaned} if cleaned else set()
        return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}

    @classmethod
    def compute_jaccard_similarity(cls, text_a: str, text_b: str, n: int = 2) -> float:
        """计算两段文本的字符级 N-gram Jaccard 相似度."""
        set_a = cls._extract_char_ngrams(text_a, n)
        set_b = cls._extract_char_ngrams(text_b, n)
        if not set_a or not set_b:
            return 0.0
        intersection = len(set_a & set_b)
        union = len(set_a | set_b)
        return intersection / union if union > 0 else 0.0

    @classmethod
    def compute_cosine_similarity(cls, text_a: str, text_b: str, n: int = 2) -> float:
        """计算两段文本字符级 N-gram 词频向量的余弦相似度."""
        cleaned_a = re.sub(r"[\s\r\n\t]+", "", text_a or "")
        cleaned_b = re.sub(r"[\s\r\n\t]+", "", text_b or "")
        if len(cleaned_a) < n or len(cleaned_b) < n:
            return 1.0 if cleaned_a == cleaned_b and cleaned_a else 0.0

        vec_a = Counter(cleaned_a[i : i + n] for i in range(len(cleaned_a) - n + 1))
        vec_b = Counter(cleaned_b[i : i + n] for i in range(len(cleaned_b) - n + 1))

        all_keys = set(vec_a.keys()) | set(vec_b.keys())
        dot = sum(vec_a[k] * vec_b[k] for k in all_keys)
        norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
        norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    @staticmethod
    def _build_template_shingles(template_texts: Optional[Sequence[str]], k: int = _SHINGLE_K) -> Set[str]:
        """从招标文件公共模板文本中构建公共 shingle 集合，用于投标正文模板剔除。"""
        tpl_shingles: Set[str] = set()
        if not template_texts:
            return tpl_shingles
        for txt in template_texts:
            if txt and len(txt.strip()) >= k:
                tpl_shingles.update(extract_shingles(txt, k=k))
        return tpl_shingles

    def analyze_text_similarity(
        self,
        bid_docs_chunks: List[Dict[str, Any]],
        threshold: float = 0.8,
        template_texts: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """跨投标切片比对：招标模板剔除 + Shingling + MinHash LSH 候选召回 + 精确 Jaccard 复核。

        :param bid_docs_chunks: 投标切片列表或按投标方归组的数据
        :param threshold: 判定高危雷同的相似度阈值（默认 0.80）
        :param template_texts: 可选招标文件公共模板文本列表（剔除公共模板重合后仅比对投标人自写内容）
        :return: 雷同切片明细列表
        """
        # 1) 归组为 {bidder_name: [chunks]}
        bidders_chunks: Dict[str, List[Dict[str, Any]]] = {}
        for item in bid_docs_chunks:
            b_name = item.get("bidder_name") or item.get("company_name") or f"投标人-{item.get('bid_id', '未知')}"
            if "chunks" in item and isinstance(item["chunks"], list):
                bidders_chunks.setdefault(b_name, [])
                for c in item["chunks"]:
                    if isinstance(c, dict):
                        bidders_chunks[b_name].append(c)
                    elif isinstance(c, str):
                        bidders_chunks[b_name].append({"content": c, "page": 1})
            elif "content" in item:
                bidders_chunks.setdefault(b_name, []).append(item)

        bidder_names = list(bidders_chunks.keys())
        if len(bidder_names) < 2:
            return []

        # 2) 构建招标文件公共模板 shingle 集合
        template_shingles = self._build_template_shingles(template_texts, k=_SHINGLE_K)
        min_residual_shingles = 10

        # 3) 线性预处理全部切片：模板剔除 -> 残余 Shingling -> MinHash 签名 -> LSH 分桶
        records: List[Dict[str, Any]] = []
        lsh_buckets: Dict[Tuple[int, Tuple[int, ...]], List[int]] = defaultdict(list)
        bidder_unique_shingles: Dict[int, Set[str]] = defaultdict(set)

        for b_idx, b_name in enumerate(bidder_names):
            for c in bidders_chunks[b_name]:
                raw_text = (c.get("content") or "").strip()
                if len(raw_text) < 25:
                    continue
                raw_shingles = extract_shingles(raw_text, k=_SHINGLE_K)
                if not raw_shingles:
                    continue

                if template_shingles:
                    residual_shingles = raw_shingles - template_shingles
                    template_overlap = 1.0 - (len(residual_shingles) / len(raw_shingles))
                    # 若去除招标模板后残余独创 shingle 不足（如整段照搬招标条款），直接跳过防误报
                    if len(residual_shingles) < min_residual_shingles:
                        continue
                else:
                    residual_shingles = raw_shingles
                    template_overlap = 0.0

                bidder_unique_shingles[b_idx].update(residual_shingles)
                sig = compute_minhash_signature(residual_shingles)
                rec_idx = len(records)
                records.append({
                    "bidder_idx": b_idx,
                    "bidder_name": b_name,
                    "content": raw_text,
                    "page": c.get("page") or c.get("page_number") or 1,
                    "shingles": residual_shingles,
                    "signature": sig,
                    "template_overlap": round(template_overlap, 3),
                })

                # 写入 LSH 分桶（16 bands × 4 rows）
                for band_idx in range(_LSH_BANDS):
                    start = band_idx * _LSH_ROWS
                    band_key = (band_idx, sig[start : start + _LSH_ROWS])
                    lsh_buckets[band_key].append(rec_idx)

        # 4) 仅对 LSH 同桶碰撞的跨投标人候选对执行精确 Jaccard 复核（避免 O(B^2 * C^2) 暴力比对）
        candidate_pairs: Set[Tuple[int, int]] = set()
        for bucket in lsh_buckets.values():
            if len(bucket) < 2:
                continue
            for pos_a in range(len(bucket)):
                ra = bucket[pos_a]
                ba = records[ra]["bidder_idx"]
                for pos_b in range(pos_a + 1, len(bucket)):
                    rb = bucket[pos_b]
                    if records[rb]["bidder_idx"] == ba:
                        continue
                    pair = (ra, rb) if ra < rb else (rb, ra)
                    candidate_pairs.add(pair)

        # 5) 按投标人对聚合匹配片段，基于独创 shingle 覆盖率与匹配段数综合定级
        pair_matches: Dict[Tuple[int, int], List[Dict[str, Any]]] = defaultdict(list)
        pair_matched_shingles: Dict[Tuple[int, int], Set[str]] = defaultdict(set)
        for idx_a, idx_b in candidate_pairs:
            rec_a = records[idx_a]
            rec_b = records[idx_b]
            if rec_a["bidder_idx"] > rec_b["bidder_idx"]:
                rec_a, rec_b = rec_b, rec_a

            mh_sim = estimate_minhash_jaccard(rec_a["signature"], rec_b["signature"])
            # 精确残余 shingle Jaccard 复核，消除 MinHash 采样方差导致的假阳性
            sh_a = rec_a["shingles"]
            sh_b = rec_b["shingles"]
            inter = sh_a & sh_b
            union_len = len(sh_a | sh_b)
            exact_jaccard = (len(inter) / union_len) if union_len > 0 else 0.0

            if exact_jaccard >= threshold:
                pair_key = (rec_a["bidder_idx"], rec_b["bidder_idx"])
                pair_matched_shingles[pair_key].update(inter)
                pair_matches[pair_key].append({
                    "content_a": rec_a["content"],
                    "content_b": rec_b["content"],
                    "page_a": rec_a["page"],
                    "page_b": rec_b["page"],
                    "similarity": round(exact_jaccard, 3),
                    "minhash_jaccard": round(mh_sim, 3),
                    "template_stripped": bool(template_shingles),
                })

        similarity_alerts: List[Dict[str, Any]] = []
        for (bi, bj) in sorted(pair_matches.keys()):
            matched_snippets = pair_matches[(bi, bj)]
            matched_snippets.sort(key=lambda x: x["similarity"], reverse=True)
            top_snippets = matched_snippets[:10]
            max_snippet_sim = round(max(s["similarity"] for s in matched_snippets), 3)
            match_count = len(matched_snippets)

            denom = min(len(bidder_unique_shingles.get(bi, set())), len(bidder_unique_shingles.get(bj, set())))
            coverage_rate = (len(pair_matched_shingles[(bi, bj)]) / denom) if denom > 0 else 0.0
            coverage_rate = min(1.0, coverage_rate)

            if match_count <= 1:
                risk = "LOW"
            elif (coverage_rate >= 0.35 and match_count >= 3) or (coverage_rate >= 0.50 and match_count >= 2):
                risk = "HIGH"
            elif (coverage_rate >= 0.15 and match_count >= 2) or (match_count >= 3):
                risk = "MEDIUM"
            else:
                risk = "LOW"

            sim_rate = round(coverage_rate, 3)
            similarity_alerts.append({
                "bidder_a": bidder_names[bi],
                "bidder_b": bidder_names[bj],
                "similarity_rate": sim_rate,
                "coverage_rate": sim_rate,
                "max_snippet_sim": max_snippet_sim,
                "matched_snippets": top_snippets,
                "match_count": match_count,
                "risk": risk,
            })

        return similarity_alerts

    def analyze_quotation_patterns(self, bids_prices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """分析清单分项单价、总价是否存在规律性倍数、倒挂或异常趋同."""
        quotation_alerts: List[Dict[str, Any]] = []
        n = len(bids_prices)
        if n < 2:
            return quotation_alerts

        for i in range(n):
            for j in range(i + 1, n):
                ba = bids_prices[i]
                bb = bids_prices[j]
                name_a = ba.get("bidder_name") or f"投标人-{ba.get('bid_id', i)}"
                name_b = bb.get("bidder_name") or f"投标人-{bb.get('bid_id', j)}"

                # 1. 检查总价关系
                price_a = float(ba.get("total_price") or ba.get("bid_price") or ba.get("total_amount") or 0.0)
                price_b = float(bb.get("total_price") or bb.get("bid_price") or bb.get("total_amount") or 0.0)

                if price_a > 0 and price_b > 0:
                    if price_a == price_b:
                        quotation_alerts.append({
                            "bidders": [name_a, name_b],
                            "pattern": "投标总报价完全一致（100%相同）",
                            "ratio": 1.0,
                            "risk": "HIGH",
                            "details": f"两家投标总价完全相同（均为 {price_a:,.2f} 元），属于《招标投标法实施条例》重点关注的串标特征",
                        })
                    else:
                        ratio = price_b / price_a
                        pct = (ratio - 1.0) * 100
                        rounded_pct = round(pct)
                        if abs(pct - rounded_pct) < 0.02 and abs(rounded_pct) in [1, 2, 3, 5, 8, 10, 15, 20]:
                            direction = "上浮" if pct > 0 else "下浮"
                            quotation_alerts.append({
                                "bidders": [name_a, name_b],
                                "pattern": f"总报价规律性{direction} {abs(rounded_pct)}%",
                                "ratio": round(ratio, 4),
                                "risk": "MEDIUM",
                                "details": f"两家总报价比例为 {ratio:.4f}，呈现极其精确的整数百分比阶梯（{price_a:,.2f} 元 vs {price_b:,.2f} 元）",
                            })

                # 2. 检查分项单价规律性 (Itemized Unit Prices)
                items_a = ba.get("items") or []
                items_b = bb.get("items") or []
                if items_a and items_b:
                    map_a = {it.get("item_name", str(idx)): float(it.get("unit_price", 0.0)) for idx, it in enumerate(items_a)}
                    map_b = {it.get("item_name", str(idx)): float(it.get("unit_price", 0.0)) for idx, it in enumerate(items_b)}

                    common_keys = [k for k in map_a if k in map_b and map_a[k] > 0 and map_b[k] > 0]
                    if len(common_keys) >= 2:
                        ratios = [map_b[k] / map_a[k] for k in common_keys]
                        mean_ratio = sum(ratios) / len(ratios)
                        variance = sum((r - mean_ratio) ** 2 for r in ratios) / len(ratios)
                        std_dev = math.sqrt(variance)

                        if all(r == 1.0 for r in ratios):
                            quotation_alerts.append({
                                "bidders": [name_a, name_b],
                                "pattern": "所有清单分项单价完全一致（100%雷同）",
                                "ratio": 1.0,
                                "risk": "HIGH",
                                "details": f"对比 {len(common_keys)} 项工程量清单，全部各分项单价数值完全一致，高度疑似共用一套报价单",
                            })
                        elif std_dev < 0.008 and abs(mean_ratio - 1.0) > 0.005:
                            pct_diff = (mean_ratio - 1.0) * 100
                            direction = "上浮" if pct_diff > 0 else "下浮"
                            pattern_str = f"分项单价规律性{direction}{round(abs(pct_diff))}%"
                            quotation_alerts.append({
                                "bidders": [name_a, name_b],
                                "pattern": pattern_str,
                                "ratio": round(mean_ratio, 4),
                                "std_dev": round(std_dev, 6),
                                "risk": "MEDIUM",
                                "details": f"对比 {len(common_keys)} 项分项清单单价，呈现严格等比例{direction}（比例均值 {mean_ratio:.4f}，标准差 {std_dev:.6f} < 0.008），方差趋近于零，属于典型的人为系数乘算作价",
                            })
                        elif std_dev < 0.02 and abs(mean_ratio - 1.0) > 0.01:
                            pct_diff = (mean_ratio - 1.0) * 100
                            direction = "上浮" if pct_diff > 0 else "下浮"
                            quotation_alerts.append({
                                "bidders": [name_a, name_b],
                                "pattern": f"分项单价疑似等比例{direction}{abs(pct_diff):.1f}%",
                                "ratio": round(mean_ratio, 4),
                                "std_dev": round(std_dev, 4),
                                "risk": "MEDIUM",
                                "details": f"对比 {len(common_keys)} 项分项单价，比例变动波动极小（标准差 {std_dev:.4f}），疑似存在协同调价",
                            })

        return quotation_alerts

    def _fetch_chunks_from_rag(self, tender_id: int, doc_id: int) -> List[Dict[str, Any]]:
        """通过注入的 RAGService 按 (tender_id, doc_id) 拉取已入库文本块（跨容器无本地磁盘依赖）。"""
        rs = self._resolve_rag_service()
        if rs is None:
            return []
        if hasattr(rs, "get_document_chunks"):
            try:
                return rs.get_document_chunks(tender_id=tender_id, doc_id=int(doc_id))
            except Exception as exc:
                logger.warning("从 RAGService 拉取文档片段失败 tender_id=%s doc_id=%s: %s", tender_id, doc_id, exc)
                return []
        return []

    def detect_collusion(
        self,
        tender_id: int,
        bids_data: List[Dict[str, Any]],
        tender_doc_id: Optional[int] = None,
        template_texts: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """综合判定标段各投标企业围标串标风险等级并输出结构化审计分析报告。"""
        if not bids_data or len(bids_data) < 2:
            return {
                "tender_id": tender_id,
                "overall_risk_level": "NORMAL",
                "metadata_alerts": [],
                "text_similarity_alerts": [],
                "quotation_alerts": [],
                "summary": "【排查结论】标段当前有效投标方不足两家，无法开展横向跨企业同源性与雷同性排查。",
            }

        metadata_alerts: List[Dict[str, Any]] = []
        bids_meta: List[Dict[str, Any]] = []

        # 1. 元数据提取与同源性比对（严格校检 UPLOAD_ROOT 白名单）
        for b in bids_data:
            name = b.get("bidder_name") or b.get("company_name") or f"投标人-{b.get('bid_id')}"
            meta = b.get("metadata")
            if not meta or not isinstance(meta, dict):
                file_path = b.get("file_path") or b.get("bid_document") or ""
                # BidDocumentRef (doc:<docId>:<fileName>) 为向量库逻辑引用而非本地文件路径，跳过元数据文件读取
                if file_path and not str(file_path).strip().startswith("doc:"):
                    meta = self.extract_file_metadata(file_path)
                else:
                    meta = {}

            bids_meta.append({
                "bidder_name": name,
                "bid_id": b.get("bid_id"),
                "author": (meta.get("author") or "").strip(),
                "last_modified_by": (meta.get("last_modified_by") or "").strip(),
                "creator": (meta.get("creator") or "").strip(),
                "created_at": (meta.get("created_at") or "").strip(),
                "modified_at": (meta.get("modified_at") or "").strip(),
                "software_version": (meta.get("software_version") or "").strip(),
            })

        n = len(bids_meta)
        for i in range(n):
            for j in range(i + 1, n):
                ma = bids_meta[i]
                mb = bids_meta[j]
                na = ma["bidder_name"]
                nb = mb["bidder_name"]

                author_a = ma["author"].lower()
                author_b = mb["author"].lower()
                if author_a and author_b and author_a == author_b and author_a not in _GENERIC_AUTHORS:
                    metadata_alerts.append({
                        "bidders": [na, nb],
                        "field": "Author",
                        "value": ma["author"],
                        "risk": "HIGH",
                        "description": f"两家单位投标文件的创建者属性（Author）完全相同，均为「{ma['author']}」，高度疑似同一人员编制",
                    })

                mod_a = ma["last_modified_by"].lower()
                mod_b = mb["last_modified_by"].lower()
                if mod_a and mod_b and mod_a == mod_b and mod_a not in _GENERIC_AUTHORS:
                    metadata_alerts.append({
                        "bidders": [na, nb],
                        "field": "LastModifiedBy",
                        "value": ma["last_modified_by"],
                        "risk": "HIGH",
                        "description": f"两家单位投标文件的最后修改人属性（LastModifiedBy）完全相同，均为「{ma['last_modified_by']}」，存在明显协同修改痕迹",
                    })

                cat_a = ma["created_at"]
                cat_b = mb["created_at"]
                if cat_a and cat_b:
                    if cat_a == cat_b:
                        metadata_alerts.append({
                            "bidders": [na, nb],
                            "field": "CreateTime",
                            "value": cat_a,
                            "risk": "HIGH",
                            "description": f"两家单位投标文档创建时间精确到秒完全一致（{cat_a}），属于极罕见的机器复制或模板克隆现象",
                        })
                    else:
                        try:
                            dt_a = datetime.strptime(cat_a, "%Y-%m-%d %H:%M:%S")
                            dt_b = datetime.strptime(cat_b, "%Y-%m-%d %H:%M:%S")
                            diff_sec = abs((dt_a - dt_b).total_seconds())
                            if diff_sec <= 120:
                                metadata_alerts.append({
                                    "bidders": [na, nb],
                                    "field": "CreateTimeInterval",
                                    "value": f"间隔 {int(diff_sec)} 秒",
                                    "risk": "MEDIUM",
                                    "description": f"两家单位投标文档创建时间间隔仅 {int(diff_sec)} 秒，疑似同一人在同一台电脑上连续另存为生成",
                                })
                        except Exception:
                            pass

        # 2. 正文切片收集（支持直接传 chunks / content，或跨容器按 bid_doc_id 从 RAGService 拉取）
        all_chunks: List[Dict[str, Any]] = []
        for b in bids_data:
            name = b.get("bidder_name") or b.get("company_name") or f"投标人-{b.get('bid_id')}"
            bid_id = b.get("bid_id")
            if "chunks" in b and isinstance(b["chunks"], list) and b["chunks"]:
                for c in b["chunks"]:
                    if isinstance(c, dict):
                        entry = dict(c)
                        entry["bidder_name"] = name
                        entry["bid_id"] = bid_id
                        all_chunks.append(entry)
                    elif isinstance(c, str):
                        all_chunks.append({"bidder_name": name, "bid_id": bid_id, "content": c, "page": 1})
            elif b.get("content"):
                text = str(b["content"])
                step = 150
                for start in range(0, len(text), step):
                    slice_txt = text[start : start + 250]
                    if len(slice_txt.strip()) >= 25:
                        all_chunks.append({
                            "bidder_name": name,
                            "bid_id": bid_id,
                            "content": slice_txt,
                            "page": (start // step) + 1,
                        })
            elif b.get("bid_doc_id") is not None:
                rag_chunks = self._fetch_chunks_from_rag(tender_id=tender_id, doc_id=int(b["bid_doc_id"]))
                for rc in rag_chunks:
                    all_chunks.append({
                        "bidder_name": name,
                        "bid_id": bid_id,
                        "content": rc.get("content", ""),
                        "page": rc.get("page") or 1,
                    })

        # 收集招标文件公共模板文本（用于 Template Stripping 防误报）
        effective_templates: List[str] = list(template_texts or [])
        if tender_doc_id is not None:
            tpl_chunks = self._fetch_chunks_from_rag(tender_id=tender_id, doc_id=int(tender_doc_id))
            effective_templates.extend(c.get("content", "") for c in tpl_chunks if c.get("content"))

        text_similarity_alerts = self.analyze_text_similarity(
            all_chunks,
            threshold=0.8,
            template_texts=effective_templates or None,
        )

        # 3. 报价规律性分析
        bids_prices: List[Dict[str, Any]] = []
        for b in bids_data:
            bids_prices.append({
                "bidder_name": b.get("bidder_name") or b.get("company_name") or f"投标人-{b.get('bid_id')}",
                "bid_id": b.get("bid_id"),
                "total_price": b.get("total_price") or b.get("bid_price") or b.get("total_amount") or 0.0,
                "items": b.get("items") or b.get("quotation_items") or [],
            })
        quotation_alerts = self.analyze_quotation_patterns(bids_prices)

        # 4. 综合风险判定 (HIGH, MEDIUM, LOW, NORMAL)
        high_alerts = (
            [a for a in metadata_alerts if a.get("risk") == "HIGH"]
            + [a for a in text_similarity_alerts if a.get("risk") == "HIGH"]
            + [a for a in quotation_alerts if a.get("risk") == "HIGH"]
        )
        med_alerts = (
            [a for a in metadata_alerts if a.get("risk") == "MEDIUM"]
            + [a for a in text_similarity_alerts if a.get("risk") == "MEDIUM"]
            + [a for a in quotation_alerts if a.get("risk") == "MEDIUM"]
        )
        low_alerts = (
            [a for a in metadata_alerts if a.get("risk") == "LOW"]
            + [a for a in text_similarity_alerts if a.get("risk") == "LOW"]
            + [a for a in quotation_alerts if a.get("risk") == "LOW"]
        )

        if high_alerts:
            overall_risk = "HIGH"
        elif med_alerts:
            overall_risk = "MEDIUM"
        elif low_alerts:
            overall_risk = "LOW"
        else:
            overall_risk = "NORMAL"

        summary = self._generate_audit_summary(
            tender_id=tender_id,
            bids_count=len(bids_data),
            overall_risk=overall_risk,
            high_alerts=high_alerts,
            med_alerts=med_alerts,
            low_alerts=low_alerts,
            metadata_alerts=metadata_alerts,
            text_similarity_alerts=text_similarity_alerts,
            quotation_alerts=quotation_alerts,
        )

        return {
            "tender_id": tender_id,
            "overall_risk_level": overall_risk,
            "metadata_alerts": metadata_alerts,
            "text_similarity_alerts": text_similarity_alerts,
            "quotation_alerts": quotation_alerts,
            "summary": summary,
        }

    @staticmethod
    def _generate_audit_summary(
        tender_id: int,
        bids_count: int,
        overall_risk: str,
        high_alerts: List[Dict[str, Any]],
        med_alerts: List[Dict[str, Any]],
        low_alerts: List[Dict[str, Any]],
        metadata_alerts: List[Dict[str, Any]],
        text_similarity_alerts: List[Dict[str, Any]],
        quotation_alerts: List[Dict[str, Any]],
    ) -> str:
        """生成符合纪检监察与招投标法律规范的审计结论报告."""
        lines: List[str] = []
        lines.append(
            f"【排查结论】针对标段 #{tender_id} 的 {bids_count} 家投标企业，系统已完成跨文件同源性、正文雷同度（模板剔除+MinHash）与报价规律性穿透排查。"
        )

        if overall_risk == "HIGH":
            lines.append("【总体风险定级】★ 高危（HIGH）- 触发重大围标串标疑点预警。")
            lines.append(f"排查共命中 {len(high_alerts)} 项高危违规线索：")
            idx = 1
            for ma in metadata_alerts:
                if ma.get("risk") == "HIGH":
                    bidders_str = " 与 ".join(ma.get("bidders", []))
                    lines.append(f"  {idx}. [元数据同源] {bidders_str}：{ma.get('description')}")
                    idx += 1
            for ta in text_similarity_alerts:
                if ta.get("risk") == "HIGH":
                    lines.append(
                        f"  {idx}. [正文高度雷同] {ta.get('bidder_a')} 与 {ta.get('bidder_b')}：独创内容覆盖率达 {ta.get('similarity_rate') * 100:.1f}%（最高单段相似度 {(ta.get('max_snippet_sim') or ta.get('similarity_rate')) * 100:.1f}%），检出 {ta.get('match_count', len(ta.get('matched_snippets', [])))} 处高危雷同段落。"
                    )
                    idx += 1
            for qa in quotation_alerts:
                if qa.get("risk") == "HIGH":
                    bidders_str = " 与 ".join(qa.get("bidders", []))
                    lines.append(f"  {idx}. [报价规律性协同] {bidders_str}：{qa.get('details')}")
                    idx += 1

            lines.append("\n【审计与纪检监察建议】")
            lines.append("1. 依据《中华人民共和国招标投标法实施条例》第四十条之规定（视为投标人相互串通投标情形），建议评标委员会依法对涉嫌串标单位的投标予以否决；")
            lines.append("2. 暂缓本项目定标及中标通知书发放，向招投标行政监督部门与纪检监察机构报送排查线索；")
            lines.append("3. 调取招投标电子交易平台各家上传 IP 地址、MAC 地址、CA 证书序列号及服务器端传输日志，固定电子证据链。")

        elif overall_risk == "MEDIUM":
            lines.append("【总体风险定级】▲ 中度风险（MEDIUM）- 存在局部雷同或规律性调价疑点。")
            lines.append(f"排查发现 {len(med_alerts)} 项中度关注指标，请评标委员会专家在技术和商务评审过程中重点复核相关章节与单价测算依据。")
            lines.append("\n【审计与监察建议】")
            lines.append("1. 要求相关投标人在评标现场就异常雷同章节或规律性调价出具书面澄清说明；")
            lines.append("2. 核验投标单位编制人员社保缴纳记录，排查是否存在聘用同一中介机构代写投标文件的违规行为。")

        elif overall_risk == "LOW":
            lines.append("【总体风险定级】▼ 低度风险（LOW）- 仅存在极微弱的格式或词句重合。")
            lines.append("经比对未发现实质性串标痕迹，属于行业通用标准规范或公开格式条款引发的正常文本重合。")
            lines.append("\n【审计建议】正常推进后续评标与定标程序。")

        else:
            lines.append("【总体风险定级】● 正常（NORMAL）- 未发现任何围标串标异常特征。")
            lines.append("各投标方文件创建人、最后修改时间、正文技术方案独立性良好，报价分布合理无协同痕迹。")
            lines.append("\n【审计建议】标段合规风险受控，建议按既定流程开展专家打分与推荐中标候选人工作。")

        return "\n".join(lines)
