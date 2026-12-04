package com.bidding.common;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 投标记录 {@code bids.bid_document} 与 RAG 向量库 {@code tender_documents.doc_id} 的绑定编解码工具。
 *
 * <p>格式约定：{@code doc:<docId>:<originalFileName>}（不超过 255 字符，兼容 {@code bids.bid_document VARCHAR(255)}
 * 且不破坏前端展示）；解析时同时兼容纯数字 {@code <docId>} 与历史纯文件名。
 */
public final class BidDocumentRef {

    private static final int MAX_LEN = 255;
    private static final Pattern DOC_REF_PATTERN = Pattern.compile("^doc:(\\d+)(?::(.*))?$");
    private static final Pattern PURE_DIGITS_PATTERN = Pattern.compile("^\\d+$");

    private BidDocumentRef() {
    }

    /** 构造可解析、对前端友好的绑定字符串 {@code doc:<docId>:<fileName>}。 */
    public static String format(Long docId, String fileName) {
        if (docId == null) {
            return fileName;
        }
        String prefix = "doc:" + docId + ":";
        String cleanName = fileName == null ? "" : fileName.trim().replace("\r", "").replace("\n", "");
        if (cleanName.isEmpty()) {
            return "doc:" + docId;
        }
        String full = prefix + cleanName;
        if (full.length() <= MAX_LEN) {
            return full;
        }
        int dotIdx = cleanName.lastIndexOf('.');
        String ext = (dotIdx > 0 && dotIdx >= cleanName.length() - 12) ? cleanName.substring(dotIdx) : "";
        int maxBaseLen = Math.max(1, MAX_LEN - prefix.length() - ext.length());
        String base = cleanName.substring(0, Math.min(cleanName.length(), maxBaseLen));
        return prefix + base + ext;
    }

    /** 从 {@code bids.bid_document} 提取绑定的 {@code docId}；未绑定或纯文件名时返回 {@code null}。 */
    public static Long extractDocId(String bidDocument) {
        if (bidDocument == null || bidDocument.isBlank()) {
            return null;
        }
        String trimmed = bidDocument.trim();
        Matcher m = DOC_REF_PATTERN.matcher(trimmed);
        if (m.matches()) {
            try {
                return Long.parseLong(m.group(1));
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        if (PURE_DIGITS_PATTERN.matcher(trimmed).matches()) {
            try {
                return Long.parseLong(trimmed);
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        return null;
    }

    /** 提取展示/匹配用的原始文件名（去除 {@code doc:<id>:} 前缀）。 */
    public static String extractFileName(String bidDocument) {
        if (bidDocument == null || bidDocument.isBlank()) {
            return null;
        }
        String trimmed = bidDocument.trim();
        Matcher m = DOC_REF_PATTERN.matcher(trimmed);
        if (m.matches()) {
            String name = m.group(2);
            return (name != null && !name.isBlank()) ? name.trim() : null;
        }
        return trimmed;
    }
}
