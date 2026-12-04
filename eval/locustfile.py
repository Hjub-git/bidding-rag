# -*- coding: utf-8 -*-
"""招投标 RAG 智能问答与合规审查 Locust 并发压测脚本。

启动命令：
    locust -f eval/locustfile.py --host http://localhost:8080

环境变量：
    LOCUST_JWT_TOKEN   后端认证 JWT Token（默认空，可按需注入 Bearer 头）
    LOCUST_TENDER_ID   压测目标招标项目 ID（默认 1）
    LOCUST_BID_ID      合规比对任务使用的投标 ID（默认 1）

注意：
    若当前 Python 环境尚未安装 locust（如精简 CI 环境），脚本仍可通过
    ``python -m py_compile eval/locustfile.py`` 语法检查并安全导入。
"""

import json
import os
import random
import uuid

try:
    from locust import HttpUser, between, task
except ImportError:  # pragma: no cover - 允许在未安装 locust 的 CI 环境中通过导入与语法检查
    class HttpUser:  # type: ignore[no-redef]
        abstract = True
        wait_time = None

        def __init__(self, *args, **kwargs):
            self.client = None

    def between(min_wait: float, max_wait: float):  # type: ignore[misc]
        return lambda _self: random.uniform(min_wait, max_wait)

    def task(weight: int = 1):  # type: ignore[misc]
        def _decorator(fn):
            fn.locust_task_weight = weight
            return fn
        return _decorator


_REPEATED_QUESTIONS = [
    "本项目的投标保证金金额和缴纳截止时间是多少？",
    "招标文件对交货期和免费质保期有什么要求？",
    "实质性废标红线条款（★条款）有哪些？",
]

_NEW_QUESTION_TEMPLATES = [
    "第{n}批设备的技术参数精度和功率要求是什么？",
    "请核查第{n}章中关于售后响应时间及备品备件的具体规定。",
    "投标人资格审查第{n}项需要提供哪些证明文件？",
]


class BiddingRagUser(HttpUser):
    """模拟招投标业务并发用户：重复问答（验证缓存）、新问答与合规检查。"""

    wait_time = between(0.5, 2.0)

    def on_start(self) -> None:
        self.jwt_token = os.getenv("LOCUST_JWT_TOKEN", "").strip()
        self.tender_id = int(os.getenv("LOCUST_TENDER_ID", "1"))
        self.bid_id = int(os.getenv("LOCUST_BID_ID", "1"))

    def _auth_headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.jwt_token:
            headers["Authorization"] = f"Bearer {self.jwt_token}"
        return headers

    @task(3)
    def repeated_qa(self) -> None:
        """高频重复问答（权重 3）：验证 doc_version 问答缓存命中率与超低 TTFT。"""
        question = random.choice(_REPEATED_QUESTIONS)
        payload = {
            "tender_id": self.tender_id,
            "query": question,
            "chat_history": [],
        }
        with self.client.post(
            "/api/rag/chat",
            data=json.dumps(payload, ensure_ascii=False),
            headers=self._auth_headers(),
            name="qa_repeated_cached",
            catch_response=True,
        ) as resp:
            if resp.status_code >= 400:
                resp.failure(f"repeated_qa HTTP {resp.status_code}")

    @task(2)
    def fresh_qa(self) -> None:
        """随机新问答（权重 2）：压测真实检索与流式 LLM 生成链路。"""
        tpl = random.choice(_NEW_QUESTION_TEMPLATES)
        question = f"{tpl.format(n=random.randint(1, 50))}（压测批次 {uuid.uuid4().hex[:6]}）"
        payload = {
            "tender_id": self.tender_id,
            "query": question,
            "chat_history": [],
        }
        with self.client.post(
            "/api/rag/chat",
            data=json.dumps(payload, ensure_ascii=False),
            headers=self._auth_headers(),
            name="qa_fresh_stream",
            catch_response=True,
        ) as resp:
            if resp.status_code >= 400:
                resp.failure(f"fresh_qa HTTP {resp.status_code}")

    @task(1)
    def compliance_check(self) -> None:
        """跨文档合规检查（权重 1）：压测规则快路径与熔断降级保护。"""
        payload = {}
        with self.client.post(
            f"/api/bids/{self.bid_id}/compliance-check",
            data=json.dumps(payload, ensure_ascii=False),
            headers=self._auth_headers(),
            name="compliance_analyze",
            catch_response=True,
        ) as resp:
            if resp.status_code >= 400:
                resp.failure(f"compliance_check HTTP {resp.status_code}")
