#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Full-Stack E2E Smoke & Negative Security/Idempotency Suite.

Run against a live stack (e.g. docker compose -f docker-compose.yml -f docker-compose.e2e.yml up -d):
    E2E_BASE_URL=http://127.0.0.1:8080 pytest tests/e2e/test_e2e_smoke.py -v
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import io
import json
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid
import zipfile

import httpx
import pytest

try:
    import fitz  # PyMuPDF
except ImportError:  # pragma: no cover
    fitz = None

try:
    from docx import Document as DocxDocument
except ImportError:  # pragma: no cover
    DocxDocument = None


E2E_BASE_URL = os.getenv("E2E_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
TENDER01_USER = os.getenv("E2E_TENDER01_USER", "tender01")
TENDER02_USER = os.getenv("E2E_TENDER02_USER", "tender02")
EXPERT02_USER = os.getenv("E2E_EXPERT02_USER", "expert02")
E2E_PASSWORD = os.getenv("E2E_PASSWORD", "123456")


def build_minimal_pdf_bytes(lines: List[str]) -> bytes:
    """Generate a valid in-memory PDF containing extractable UTF-8/CJK text."""
    text = "\n".join(lines)
    if fitz is not None:
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_textbox(
            fitz.Rect(40, 40, 555, 800),
            text,
            fontname="china-s",
            fontsize=11,
            lineheight=1.4,
        )
        data = doc.tobytes()
        doc.close()
        return data

    # Minimal ASCII PDF fallback if PyMuPDF is not installed
    escaped = text.encode("ascii", errors="ignore").decode("ascii").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 11 Tf 40 760 Td ({escaped}) Tj ET".encode("ascii")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: List[int] = []
    for obj in objs:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return buf.getvalue()


def build_minimal_docx_bytes(lines: List[str]) -> bytes:
    """Generate a valid in-memory DOCX containing the given paragraphs."""
    if DocxDocument is not None:
        doc = DocxDocument()
        for line in lines:
            doc.add_paragraph(line)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    # Pure-stdlib OpenXML DOCX fallback
    paras_xml = "".join(
        f"<w:p><w:r><w:t>{_xml_escape(line)}</w:t></w:r></w:p>" for line in lines
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{paras_xml}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _new_client(token: Optional[str] = None) -> httpx.Client:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(
        base_url=E2E_BASE_URL,
        headers=headers,
        timeout=120.0,
        trust_env=False,
    )


def _login(username: str, password: str = E2E_PASSWORD) -> str:
    with _new_client() as client:
        resp = client.post("/api/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, f"Login failed for {username}: {resp.status_code} {resp.text}"
        body = resp.json()
        assert body.get("code") == 200, body
        token = (body.get("data") or {}).get("token")
        assert token, f"Missing JWT token in login response: {body}"
        return str(token)


def _parse_json_maybe(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        return json.loads(s)
    return val


def _poll_tender_doc_ready(
    client: httpx.Client,
    tender_id: int,
    doc_id: int,
    timeout_s: float = 90.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_doc: Optional[Dict[str, Any]] = None
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tenders/{tender_id}/documents")
        assert resp.status_code == 200, resp.text
        docs = resp.json().get("data") or []
        for doc in docs:
            if doc.get("doc_id") == doc_id or doc.get("id") == doc_id:
                last_doc = doc
                status = str(doc.get("status") or "").lower()
                if status == "ready":
                    return doc
                if status in ("failed", "quarantined"):
                    raise AssertionError(f"Document ingestion failed: {doc}")
        time.sleep(1.0)
    raise AssertionError(f"Timed out waiting for doc {doc_id} ready; last={last_doc}")


def _poll_task_done(client: httpx.Client, task_id: str, timeout_s: float = 90.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_task: Optional[Dict[str, Any]] = None
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tasks/{task_id}/progress")
        assert resp.status_code == 200, resp.text
        task = resp.json().get("data") or {}
        last_task = task
        status = str(task.get("status") or "").upper()
        if status == "COMPLETED":
            return task
        if status == "FAILED":
            raise AssertionError(f"Async task {task_id} failed: {task}")
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for task {task_id}; last={last_task}")


@pytest.fixture(scope="module")
def tokens() -> Dict[str, str]:
    return {
        "tender01": _login(TENDER01_USER),
        "tender02": _login(TENDER02_USER),
        "expert02": _login(EXPERT02_USER),
    }


@pytest.fixture(scope="module")
def e2e_project(tokens: Dict[str, str]) -> Dict[str, Any]:
    """Create a tender project with budget_limit, upload tender PDF + 2 bid documents, and poll ready."""
    token1 = tokens["tender01"]
    project_no = f"TP-E2E-{uuid.uuid4().hex[:8].upper()}"
    deadline_str = (date.today() + timedelta(days=30)).isoformat()

    with _new_client(token1) as client:
        create_resp = client.post(
            "/api/tenders",
            json={
                "project_number": project_no,
                "equipment_name": "E2E智慧政务算力与运维平台采购项目",
                "model": "E2E-CLOUD-V1",
                "quantity": 1,
                "deadline": deadline_str,
                "deposit": 50000.00,
                "budget_limit": 5000000.00,
                "delivery_period": "合同签订后60日历天",
                "warranty_period": "验收合格后36个月",
                "payment_terms": "验收合格后支付全款",
                "description": (
                    "★质保期不少于36个月；★交货期不超过60日历天；"
                    "★电源冗余功率>=2kW；投标保证金人民币5万元。"
                ),
            },
        )
        assert create_resp.status_code == 200, f"Create tender failed: {create_resp.text}"
        tender = create_resp.json()["data"]
        tender_id = int(tender["id"])
        assert float(tender["budget_limit"]) == pytest.approx(5000000.00)

        # 1) Upload tender PDF (async=true -> poll until status == 'ready')
        tender_pdf = build_minimal_pdf_bytes(
            [
                f"项目编号：{project_no} E2E智慧政务算力与运维平台采购项目招标文件",
                "第1章 招标公告与投标人须知",
                "投标保证金：人民币 5 万元。",
                "最高投标限价：5000000.00 元（500万元）。",
                "第2章 实质性商务与废标条款",
                "★质保期：免费质保期 >= 36个月，低于36个月作废标处理。",
                "★交货期：合同签订后 <= 60日历天完成到货安装。",
                "第3章 实质性技术参数要求",
                "★电源冗余功率：服务器配置冗余电源模块 >= 2kW。",
                "★等保认证：须具备国家信息安全等级保护三级备案证明。",
            ]
        )
        up_tender = client.post(
            "/api/rag/upload",
            data={"tender_id": str(tender_id), "async": "true"},
            files={"file": ("e2e_tender.pdf", tender_pdf, "application/pdf")},
        )
        assert up_tender.status_code == 200, f"Upload tender PDF failed: {up_tender.text}"
        tender_doc = up_tender.json()["data"]
        tender_doc_id = int(tender_doc["doc_id"])
        ready_tender_doc = _poll_tender_doc_ready(client, tender_id, tender_doc_id)
        assert ready_tender_doc["status"] == "ready"

        # 2) Create Bid 1 (contains '弹性' / '浮动' to trigger NEEDS_REVIEW) & upload DOCX
        bid1_resp = client.post(
            "/api/bids",
            json={
                "tender_project_id": tender_id,
                "company_name": f"E2E青禾弹性测试公司-{project_no}",
                "total_amount": 4500000.00,
                "warranty_period": "36个月",
                "delivery_period": "45至75天弹性排期",
            },
        )
        assert bid1_resp.status_code == 200, f"Create bid1 failed: {bid1_resp.text}"
        bid1_id = int(bid1_resp.json()["data"])

        bid1_docx = build_minimal_docx_bytes(
            [
                "投标响应文件 - E2E青禾弹性测试公司",
                "第2章 商务条款偏离响应",
                "质保期响应：提供验收合格后 36 个月原厂免费质保，完全满足招标文件要求。",
                "交货期响应：常规供货周期约 45 至 75 天弹性排期，具体进度可随现场条件浮动调整。",
                "第3章 技术参数偏离响应",
                "电源冗余功率响应：配置双路 2200W 白金冗余电源，完全满足 >= 2kW 要求。",
                "等保认证响应：已提供有效三级等保备案证明，完全满足要求。",
            ]
        )
        up_bid1 = client.post(
            f"/api/bids/{bid1_id}/document",
            data={"async": "false"},
            files={
                "file": (
                    "e2e_bid1.docx",
                    bid1_docx,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert up_bid1.status_code == 200, f"Upload bid1 failed: {up_bid1.text}"
        bid1_doc_info = up_bid1.json()["data"]
        assert bid1_doc_info["status"] == "ready"

        # 3) Create Bid 2 (contains '12个月' warranty -> NEGATIVE_DEVIATION) & upload PDF
        bid2_resp = client.post(
            "/api/bids",
            json={
                "tender_project_id": tender_id,
                "company_name": f"E2E岚川对照测试公司-{project_no}",
                "total_amount": 4700000.00,
                "warranty_period": "12个月",
                "delivery_period": "50天",
            },
        )
        assert bid2_resp.status_code == 200, f"Create bid2 failed: {bid2_resp.text}"
        bid2_id = int(bid2_resp.json()["data"])

        bid2_pdf = build_minimal_pdf_bytes(
            [
                "投标响应文件 - E2E岚川对照测试公司",
                "第2章 商务条款偏离响应",
                "质保期响应：免费质保期仅提供 12个月，不满足36个月要求。",
                "交货期响应：承诺 50 日历天内完成到货安装，完全满足要求。",
                "第3章 技术参数偏离响应",
                "电源冗余功率响应：配置 2200W 冗余电源，完全满足要求。",
                "等保认证响应：已提供有效三级等保备案证明，完全满足要求。",
            ]
        )
        up_bid2 = client.post(
            f"/api/bids/{bid2_id}/document",
            data={"async": "false"},
            files={"file": ("e2e_bid2.pdf", bid2_pdf, "application/pdf")},
        )
        assert up_bid2.status_code == 200, f"Upload bid2 failed: {up_bid2.text}"
        bid2_doc_info = up_bid2.json()["data"]
        assert bid2_doc_info["status"] == "ready"

    return {
        "tender_id": tender_id,
        "project_number": project_no,
        "tender_doc_id": tender_doc_id,
        "bid1_id": bid1_id,
        "bid2_id": bid2_id,
    }


def _find_needs_review_item(report: Dict[str, Any]) -> Tuple[str, int, Dict[str, Any]]:
    for table_key, table_type in (
        ("business_deviation_table", "business"),
        ("technical_deviation_table", "technical"),
    ):
        rows = _parse_json_maybe(report.get(table_key)) or []
        for idx, row in enumerate(rows):
            if isinstance(row, dict) and str(row.get("status") or "").upper() == "NEEDS_REVIEW":
                return table_type, idx, row
    raise AssertionError(f"Expected at least one NEEDS_REVIEW item in report: {report}")


def test_e2e_positive_full_workflow(
    tokens: Dict[str, str],
    e2e_project: Dict[str, Any],
) -> None:
    """Positive E2E flow: SSE chat -> compliance check -> human decision & audit -> collusion -> evaluation & docx."""
    token1 = tokens["tender01"]
    tender_id = e2e_project["tender_id"]
    bid1_id = e2e_project["bid1_id"]
    bid2_id = e2e_project["bid2_id"]

    with _new_client(token1) as client:
        # 1. Streaming SSE /api/rag/chat: assert sources -> token -> done
        events: List[Dict[str, Any]] = []
        with client.stream(
            "POST",
            "/api/rag/chat",
            json={
                "tender_id": tender_id,
                "query": "本项目的质保期、交货期和投标保证金要求是什么？",
                "chat_history": [],
            },
        ) as resp:
            assert resp.status_code == 200
            for raw_line in resp.iter_lines():
                if not raw_line or not raw_line.startswith("data:"):
                    continue
                payload_str = raw_line[5:].strip()
                if payload_str == "[DONE]":
                    continue
                if payload_str.startswith("{"):
                    events.append(json.loads(payload_str))

        event_types = [ev.get("type") for ev in events]
        assert "sources" in event_types, f"Missing sources event in SSE: {events}"
        assert "token" in event_types, f"Missing token event in SSE: {events}"
        assert "done" in event_types, f"Missing done event in SSE: {events}"

        first_sources_idx = event_types.index("sources")
        first_token_idx = event_types.index("token")
        last_done_idx = len(event_types) - 1 - event_types[::-1].index("done")
        assert first_sources_idx < first_token_idx < last_done_idx, f"Unexpected SSE order: {event_types}"

        sources_ev = events[first_sources_idx]
        assert len(sources_ev.get("items") or []) >= 1, f"Empty sources items: {sources_ev}"
        answer_text = "".join(ev.get("text") or "" for ev in events if ev.get("type") == "token")
        assert "[S1]" in answer_text, f"Expected [S1] citation in streamed answer: {answer_text}"
        done_ev = events[last_done_idx]
        assert done_ev.get("finish_reason") == "stop"

        # 2. Trigger compliance check on both bids
        c1_resp = client.post(f"/api/bids/{bid1_id}/compliance-check", json={})
        assert c1_resp.status_code == 200, f"Bid1 compliance check failed: {c1_resp.text}"
        c1_report = c1_resp.json()["data"]
        table_type, item_index, _nr_item = _find_needs_review_item(c1_report)

        c2_resp = client.post(f"/api/bids/{bid2_id}/compliance-check", json={})
        assert c2_resp.status_code == 200, f"Bid2 compliance check failed: {c2_resp.text}"
        c2_report = c2_resp.json()["data"]
        assert str(c2_report.get("overall_status") or "").upper() in ("FAIL", "RISK")

        # 3. Human decision on NEEDS_REVIEW item & verify persisted audit trail
        expected_version = int(c1_report.get("version") or 0)
        decision_payload = {
            "table_type": table_type,
            "item_index": item_index,
            "decision": "COMPLIANT",
            "reason": "经E2E人工复核，确认投标人可满足60日历天内交付",
            "expected_version": expected_version,
        }
        dec_resp = client.patch(
            f"/api/bids/{bid1_id}/compliance-items/decision",
            json=decision_payload,
        )
        assert dec_resp.status_code == 200, (
            f"PATCH compliance decision failed: {dec_resp.status_code} {dec_resp.text}"
        )
        assert dec_resp.json().get("code") == 200
        dec_data = dec_resp.json().get("data") or {}
        assert int(dec_data.get("version") or 0) == expected_version + 1

        audits_resp = client.get(f"/api/bids/{bid1_id}/compliance-audits")
        assert audits_resp.status_code == 200, (
            f"GET compliance audits failed: {audits_resp.status_code} {audits_resp.text}"
        )
        audits_data = audits_resp.json().get("data") or []
        assert isinstance(audits_data, list) and len(audits_data) >= 1, (
            f"Expected persisted compliance audit records, got: {audits_data}"
        )
        latest_audit = audits_data[0]
        assert latest_audit.get("previous_status") == "NEEDS_REVIEW"
        assert latest_audit.get("new_status") == "COMPLIANT"
        assert latest_audit.get("decision_reason")
        assert latest_audit.get("reviewer_username") == TENDER01_USER
        assert latest_audit.get("decided_at")

        # 4. Trigger collusion detection
        col_resp = client.post(f"/api/tenders/{tender_id}/collusion/analyze", json={})
        assert col_resp.status_code == 200, f"Collusion analyze failed: {col_resp.text}"
        col_data = col_resp.json()["data"]
        assert col_data.get("overall_risk_level") in ("NORMAL", "LOW", "MEDIUM", "HIGH")

        # 5. Trigger evaluation & export Word (.docx starts with PK)
        eval_resp = client.post(f"/api/tenders/{tender_id}/evaluation/calculate", json={})
        assert eval_resp.status_code == 200, f"Evaluation calculate failed: {eval_resp.text}"
        eval_data = eval_resp.json()["data"]
        assert eval_data.get("report_title")

        docx_resp = client.get(f"/api/tenders/{tender_id}/evaluation/export-docx")
        assert docx_resp.status_code == 200, f"Export docx failed: {docx_resp.status_code} {docx_resp.text}"
        assert docx_resp.content[:2] == b"PK", f"Expected DOCX PK header, got {docx_resp.content[:16]!r}"
        assert len(docx_resp.content) > 2000


def test_e2e_negative_cross_tenant_forbidden(
    tokens: Dict[str, str],
    e2e_project: Dict[str, Any],
) -> None:
    """Negative test 1: tender02 accessing tender01's project must receive 403."""
    tender_id = e2e_project["tender_id"]
    bid1_id = e2e_project["bid1_id"]

    with _new_client(tokens["tender02"]) as client:
        for method, path in (
            ("GET", f"/api/tenders/{tender_id}"),
            ("GET", f"/api/tenders/{tender_id}/bids"),
            ("GET", f"/api/tenders/{tender_id}/documents"),
            ("POST", f"/api/bids/{bid1_id}/compliance-check"),
            ("GET", f"/api/tenders/{tender_id}/evaluation/export-docx"),
        ):
            resp = client.request(method, path)
            assert resp.status_code == 403, f"Expected 403 for tender02 on {method} {path}, got {resp.status_code}"


def test_e2e_negative_non_leader_expert_summary_forbidden(
    tokens: Dict[str, str],
    e2e_project: Dict[str, Any],
) -> None:
    """Negative test 2: non-leader expert02 viewing score summary matrix must receive 403."""
    with _new_client(tokens["expert02"]) as client:
        # Seeded tender_id=1 has expert02 assigned as role='tech' (non-leader)
        resp_seeded = client.get("/api/tenders/1/experts/scores/summary")
        assert resp_seeded.status_code == 403, (
            f"Expected 403 for non-leader expert02 on seeded tender 1, got {resp_seeded.status_code}"
        )
        # Newly created project also must forbid expert02
        resp_new = client.get(f"/api/tenders/{e2e_project['tender_id']}/experts/scores/summary")
        assert resp_new.status_code == 403, (
            f"Expected 403 for expert02 on E2E tender, got {resp_new.status_code}"
        )


def test_e2e_negative_concurrent_async_task_idempotency(
    tokens: Dict[str, str],
    e2e_project: Dict[str, Any],
) -> None:
    """Negative test 3: concurrent duplicate evaluation/collusion async triggers return the same task_id."""
    token1 = tokens["tender01"]
    tender_id = e2e_project["tender_id"]

    for endpoint in (
        f"/api/tenders/{tender_id}/evaluation/calculate?async=true",
        f"/api/tenders/{tender_id}/collusion/analyze?async=true",
    ):
        workers = 5
        barrier = threading.Barrier(workers)

        def _fire(_idx: int) -> str:
            with _new_client(token1) as client:
                barrier.wait(timeout=15.0)
                resp = client.post(endpoint, json={})
                assert resp.status_code == 200, f"{endpoint} failed: {resp.status_code} {resp.text}"
                body = resp.json()
                assert body.get("code") == 200, body
                task_id = (body.get("data") or {}).get("task_id")
                assert task_id, f"Missing task_id: {body}"
                return str(task_id)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            task_ids = list(pool.map(_fire, range(workers)))

        unique_ids = set(task_ids)
        assert len(unique_ids) == 1, f"Expected idempotent single task_id on {endpoint}, got {task_ids}"

        with _new_client(token1) as client:
            completed = _poll_task_done(client, task_ids[0])
            assert completed.get("status") == "COMPLETED"
