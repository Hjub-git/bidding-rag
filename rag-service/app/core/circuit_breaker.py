# -*- coding: utf-8 -*-
"""DeepSeek LLM 滑动窗口熔断器（线程与协程安全）。

状态机：
- CLOSED：正常放行请求，滑动窗口记录最近 window_size 次调用的成功/失败状态；
  当窗口内失败次数 >= failure_threshold 且失败率 >= failure_rate_threshold 时跳闸进入 OPEN。
- OPEN：拒绝远程请求并快速降级，持续 cooldown_seconds 秒后在下次 allow_request() 时进入 HALF_OPEN。
- HALF_OPEN：仅放行 1 次试探请求；成功则清零历史窗口并恢复 CLOSED，失败则重置冷却计时重回 OPEN。
"""

from collections import deque
import threading
import time
from typing import Any, Callable, Deque, Dict, Optional

from app.core.metrics import (
    LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL,
    LLM_CIRCUIT_BREAKER_STATE,
)


class LLMCircuitBreaker:
    """线程/协程安全的滑动窗口 LLM 熔断器。"""

    CLOSED = "CLOSED"
    HALF_OPEN = "HALF_OPEN"
    OPEN = "OPEN"

    _STATE_TO_METRIC = {
        CLOSED: 0,
        HALF_OPEN: 1,
        OPEN: 2,
    }

    def __init__(
        self,
        window_size: int = 10,
        failure_threshold: int = 3,
        failure_rate_threshold: float = 0.5,
        cooldown_seconds: float = 30.0,
        time_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.window_size = max(1, int(window_size))
        self.failure_threshold = max(1, int(failure_threshold))
        self.failure_rate_threshold = float(failure_rate_threshold)
        self.cooldown_seconds = float(cooldown_seconds)
        self._time_fn = time_fn

        self._lock = threading.RLock()
        self._state: str = self.CLOSED
        self._window: Deque[bool] = deque(maxlen=self.window_size)
        self._opened_at: Optional[float] = None
        self._half_open_probe_in_flight: bool = False
        self._trip_count: int = 0
        self._fallback_count: int = 0
        self._total_calls: int = 0

        self._sync_state_metric()

    def _now(self) -> float:
        if self._time_fn is not None:
            return float(self._time_fn())
        return time.monotonic()

    def _sync_state_metric(self) -> None:
        LLM_CIRCUIT_BREAKER_STATE.set(self._STATE_TO_METRIC.get(self._state, 0))

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def allow_request(self) -> bool:
        """判断是否放行本次 LLM 远程请求；OPEN 冷却到期自动转入 HALF_OPEN 并放行 1 次试探。"""
        with self._lock:
            if self._state == self.CLOSED:
                return True

            if self._state == self.OPEN:
                now = self._now()
                if self._opened_at is not None and (now - self._opened_at) >= self.cooldown_seconds:
                    self._state = self.HALF_OPEN
                    self._half_open_probe_in_flight = True
                    self._sync_state_metric()
                    return True
                return False

            # HALF_OPEN：仅允许单次试探并发放行，其余请求走降级直到试探出结果
            if not self._half_open_probe_in_flight:
                self._half_open_probe_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        """记录一次远程调用成功；若处于 HALF_OPEN 则恢复 CLOSED。"""
        with self._lock:
            self._total_calls += 1
            if self._state == self.HALF_OPEN:
                self._state = self.CLOSED
                self._opened_at = None
                self._half_open_probe_in_flight = False
                self._window.clear()
                self._window.append(True)
                self._sync_state_metric()
                return

            if self._state == self.OPEN:
                self._state = self.CLOSED
                self._opened_at = None
                self._half_open_probe_in_flight = False
                self._window.clear()
                self._window.append(True)
                self._sync_state_metric()
                return

            self._window.append(True)

    def record_failure(self) -> None:
        """记录一次远程调用失败；HALF_OPEN 失败重回 OPEN，CLOSED 达到阈值跳闸 OPEN。"""
        with self._lock:
            self._total_calls += 1
            now = self._now()

            if self._state == self.HALF_OPEN:
                self._state = self.OPEN
                self._opened_at = now
                self._half_open_probe_in_flight = False
                self._trip_count += 1
                self._window.append(False)
                self._sync_state_metric()
                return

            if self._state == self.OPEN:
                self._opened_at = now
                self._window.append(False)
                return

            self._window.append(False)
            failures = sum(1 for ok in self._window if not ok)
            rate = failures / len(self._window)
            if failures >= self.failure_threshold and rate >= self.failure_rate_threshold:
                self._state = self.OPEN
                self._opened_at = now
                self._half_open_probe_in_flight = False
                self._trip_count += 1
                self._sync_state_metric()

    def record_fallback(self) -> None:
        """记录一次因熔断开启触发的快速降级，并同步 Prometheus Counter。"""
        with self._lock:
            self._fallback_count += 1
        LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL.inc()

    def reset(self) -> None:
        """重置熔断器至初始 CLOSED 状态（供测试或运维手动复位使用）。"""
        with self._lock:
            self._state = self.CLOSED
            self._window.clear()
            self._opened_at = None
            self._half_open_probe_in_flight = False
            self._trip_count = 0
            self._fallback_count = 0
            self._total_calls = 0
            self._sync_state_metric()

    def get_stats(self) -> Dict[str, Any]:
        """返回当前熔断器可观测状态快照。"""
        with self._lock:
            win_len = len(self._window)
            failures = sum(1 for ok in self._window if not ok)
            failure_rate = round(failures / win_len, 4) if win_len > 0 else 0.0
            return {
                "state": self._state,
                "window_failure_rate": failure_rate,
                "trip_count": self._trip_count,
                "fallback_count": self._fallback_count,
                "total_calls": self._total_calls,
                "window_size": self.window_size,
                "window_count": win_len,
                "window_failures": failures,
                "cooldown_seconds": self.cooldown_seconds,
            }


# 全局 DeepSeek LLM 熔断器单例
deepseek_circuit_breaker = LLMCircuitBreaker()
