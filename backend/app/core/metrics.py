"""Process-local Prometheus metrics without an external client dependency.

Metric names and label sets are fixed and small. Callers must only use bounded
label values (route templates, methods, status classes, fixed enum strings);
never user IDs, monitor IDs, tokens, emails, or raw request paths.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

MetricType = Literal["counter", "gauge", "histogram"]

_DEFAULT_HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)
_KNOWN_HTTP_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


@dataclass(frozen=True, slots=True)
class _MetricSpec:
    name: str
    help: str
    metric_type: MetricType
    labels: tuple[str, ...] = ()
    buckets: tuple[float, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.name}:{self.metric_type}"


@dataclass(slots=True)
class _HistogramState:
    bucket_counts: list[int] = field(default_factory=list)
    count: int = 0
    total: float = 0.0


LabelValues = Mapping[str, str]


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_number(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value == 0:
        return "0"
    if float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


def _format_bucket_bound(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    return f"{value:g}"


class MetricsRegistry:
    """Thread-safe collector supporting counters, gauges, and histograms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._specs: dict[str, _MetricSpec] = {}
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._histograms: dict[tuple[str, tuple[tuple[str, str], ...]], _HistogramState] = {}

    def define_counter(self, name: str, help_text: str, labels: tuple[str, ...] = ()) -> None:
        self._define(_MetricSpec(name, help_text, "counter", labels))

    def define_gauge(self, name: str, help_text: str, labels: tuple[str, ...] = ()) -> None:
        self._define(_MetricSpec(name, help_text, "gauge", labels))

    def define_histogram(
        self,
        name: str,
        help_text: str,
        labels: tuple[str, ...] = (),
        buckets: tuple[float, ...] = _DEFAULT_HISTOGRAM_BUCKETS,
    ) -> None:
        if not buckets or list(buckets) != sorted(set(buckets)):
            raise ValueError("Histogram buckets must be strictly increasing")
        self._define(_MetricSpec(name, help_text, "histogram", labels, buckets))

    def _define(self, spec: _MetricSpec) -> None:
        with self._lock:
            existing = self._specs.get(spec.name)
            if existing is not None:
                if existing != spec:
                    raise ValueError(f"Metric {spec.name} already defined differently")
                return
            self._specs[spec.name] = spec

    def _labels_key(
        self, spec: _MetricSpec, labels: LabelValues | None
    ) -> tuple[tuple[str, str], ...]:
        values = labels or {}
        if set(values) != set(spec.labels):
            raise ValueError(
                f"Metric {spec.name} expects labels {spec.labels}, got {tuple(sorted(values))}"
            )
        return tuple((label, str(values[label])) for label in spec.labels)

    def inc(self, name: str, labels: LabelValues | None = None, amount: float = 1.0) -> None:
        spec = self._require(name, "counter")
        with self._lock:
            key = (name, self._labels_key(spec, labels))
            self._counters[key] = self._counters.get(key, 0.0) + amount

    def set(self, name: str, value: float, labels: LabelValues | None = None) -> None:
        spec = self._require(name, "gauge")
        with self._lock:
            key = (name, self._labels_key(spec, labels))
            self._gauges[key] = float(value)

    def observe(self, name: str, value: float, labels: LabelValues | None = None) -> None:
        spec = self._require(name, "histogram")
        with self._lock:
            key = (name, self._labels_key(spec, labels))
            state = self._histograms.get(key)
            if state is None:
                state = _HistogramState(bucket_counts=[0] * len(spec.buckets))
                self._histograms[key] = state
            state.count += 1
            state.total += value
            for index, bound in enumerate(spec.buckets):
                if value <= bound:
                    state.bucket_counts[index] += 1

    def reset(self) -> None:
        """Clear recorded samples while keeping metric definitions."""

        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._histograms.clear()

    def _require(self, name: str, metric_type: MetricType) -> _MetricSpec:
        spec = self._specs.get(name)
        if spec is None or spec.metric_type != metric_type:
            raise ValueError(f"Unknown {metric_type} metric: {name}")
        return spec

    def render(self) -> str:
        with self._lock:
            specs = list(self._specs.values())
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            histograms = {
                key: (
                    list(state.bucket_counts),
                    state.count,
                    state.total,
                )
                for key, state in self._histograms.items()
            }

        lines: list[str] = []
        for spec in specs:
            lines.append(f"# HELP {spec.name} {spec.help}")
            lines.append(f"# TYPE {spec.name} {spec.metric_type}")
            if spec.metric_type == "counter":
                for (name, labels), value in sorted(counters.items()):
                    if name == spec.name:
                        lines.append(self._sample_line(spec.name, labels, value))
            elif spec.metric_type == "gauge":
                for (name, labels), value in sorted(gauges.items()):
                    if name == spec.name:
                        lines.append(self._sample_line(spec.name, labels, value))
            else:
                for (name, labels), (bucket_counts, count, total) in sorted(histograms.items()):
                    if name != spec.name:
                        continue
                    for bound, bucket_count in zip(spec.buckets, bucket_counts, strict=True):
                        hist_labels = (*labels, ("le", _format_bucket_bound(bound)))
                        lines.append(
                            self._sample_line(f"{spec.name}_bucket", hist_labels, bucket_count)
                        )
                    inf_labels = (*labels, ("le", "+Inf"))
                    lines.append(self._sample_line(f"{spec.name}_bucket", inf_labels, count))
                    lines.append(self._sample_line(f"{spec.name}_sum", labels, total))
                    lines.append(self._sample_line(f"{spec.name}_count", labels, count))
        if not lines:
            return ""
        return "\n".join(lines) + "\n"

    @staticmethod
    def _sample_line(
        name: str,
        labels: tuple[tuple[str, str], ...],
        value: float | int,
    ) -> str:
        if not labels:
            return f"{name} {_format_number(float(value))}"
        rendered = ",".join(
            f'{label}="{_escape_label_value(label_value)}"' for label, label_value in labels
        )
        return f"{name}{{{rendered}}} {_format_number(float(value))}"


METRICS = MetricsRegistry()
METRICS.define_counter(
    "cronpulse_http_requests_total",
    "HTTP requests processed by the API.",
    ("method", "route", "status"),
)
METRICS.define_histogram(
    "cronpulse_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ("method", "route"),
)
METRICS.define_counter(
    "cronpulse_heartbeats_total",
    "Heartbeat requests by signal and outcome.",
    ("signal", "result"),
)
METRICS.define_gauge(
    "cronpulse_monitors_due_backlog",
    "Active monitors whose deadline had passed when the worker sweep began.",
)
METRICS.define_gauge(
    "cronpulse_detection_lag_seconds",
    "Seconds between the oldest due monitor deadline and the sweep start.",
)
METRICS.define_counter(
    "cronpulse_notifications_enqueued_total",
    "Outbox notifications enqueued by kind.",
    ("kind",),
)
METRICS.define_counter(
    "cronpulse_notifications_delivery_total",
    "Outbox delivery outcomes.",
    ("result",),
)
METRICS.define_gauge(
    "cronpulse_outbox_pending",
    "Notifications currently waiting for delivery.",
)
METRICS.define_gauge(
    "cronpulse_outbox_oldest_pending_age_seconds",
    "Age in seconds of the oldest pending notification, or 0 when empty.",
)
METRICS.define_gauge(
    "cronpulse_db_pool_connections",
    "SQLAlchemy connection pool state for this process.",
    ("state",),
)
METRICS.define_counter(
    "cronpulse_retention_deleted_total",
    "Rows deleted by the retention worker, by resource.",
    ("resource",),
)


def record_http_request(
    *,
    method: str,
    route: str,
    status: int,
    duration_seconds: float,
) -> None:
    normalized_method = method.upper() if method.upper() in _KNOWN_HTTP_METHODS else "OTHER"
    safe_route = route if route.startswith("/") else "unmatched"
    METRICS.inc(
        "cronpulse_http_requests_total",
        {"method": normalized_method, "route": safe_route, "status": str(status)},
    )
    METRICS.observe(
        "cronpulse_http_request_duration_seconds",
        max(duration_seconds, 0.0),
        {"method": normalized_method, "route": safe_route},
    )


def record_heartbeat_outcome(*, signal: str, result: str) -> None:
    METRICS.inc(
        "cronpulse_heartbeats_total",
        {"signal": signal, "result": result},
    )


def set_due_backlog(*, count: int, lag_seconds: float) -> None:
    METRICS.set("cronpulse_monitors_due_backlog", float(count))
    METRICS.set("cronpulse_detection_lag_seconds", max(lag_seconds, 0.0))


def record_notification_enqueued(*, kind: str) -> None:
    METRICS.inc("cronpulse_notifications_enqueued_total", {"kind": kind})


def record_notification_delivery(*, result: str) -> None:
    METRICS.inc("cronpulse_notifications_delivery_total", {"result": result})


def set_outbox_pending(*, count: int, oldest_age_seconds: float) -> None:
    METRICS.set("cronpulse_outbox_pending", float(count))
    METRICS.set(
        "cronpulse_outbox_oldest_pending_age_seconds",
        max(oldest_age_seconds, 0.0),
    )


def record_retention_deleted(*, resource: str, count: int) -> None:
    if count > 0:
        METRICS.inc("cronpulse_retention_deleted_total", {"resource": resource}, amount=count)


def update_db_pool_metrics(engine: Any) -> None:
    """Best-effort refresh of SQLAlchemy pool gauges at scrape time."""

    pool = getattr(engine, "pool", None)
    if pool is None:
        return
    try:
        samples = {
            "checked_out": pool.checkedout(),
            "checked_in": pool.checkedin(),
            "overflow": max(pool.overflow(), 0),
            "size": pool.size(),
        }
    except Exception:  # noqa: BLE001 - metrics must never break scraping
        return
    for state, value in samples.items():
        METRICS.set("cronpulse_db_pool_connections", float(value), {"state": state})
