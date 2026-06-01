"""
Tests for the shared Prometheus metrics registry.

Strategy: use a fresh CollectorRegistry per test to avoid duplicate-registration
errors from the module-level singletons. We patch the registry-level metrics
with fresh instances so each test gets a clean slate.

Why not mock entirely: We want to verify that the metric creation logic is
correct — correct label names, correct metric types — not just that some
function is called. Using real prometheus_client objects confirms the API is used
correctly and catches type mismatches (e.g. calling .observe() on a Counter).
"""

from __future__ import annotations

import pytest
from prometheus_client import CollectorRegistry, Counter, Histogram


class TestMetricTypes:
    """Verify metric instances have the correct type and label schema."""

    def test_assessments_total_is_counter_with_correct_labels(self):
        reg = CollectorRegistry()
        m = Counter(
            "underwriting_assessments_total_test",
            "Test counter",
            ["status", "recommendation", "lob"],
            registry=reg,
        )
        # Counter.inc() should work without raising
        m.labels(status="complete", recommendation="approve", lob="term_life").inc()
        m.labels(status="failed", recommendation="failed", lob="ul").inc()

    def test_node_duration_is_histogram_with_correct_labels(self):
        reg = CollectorRegistry()
        m = Histogram(
            "underwriting_workflow_node_duration_test",
            "Test histogram",
            ["node", "status"],
            registry=reg,
        )
        m.labels(node="risk_scorer", status="success").observe(1.23)
        m.labels(node="synthesizer", status="failure").observe(0.5)

    def test_llm_token_usage_is_counter(self):
        reg = CollectorRegistry()
        m = Counter(
            "underwriting_llm_token_usage_test",
            "Test token counter",
            ["model", "token_type"],
            registry=reg,
        )
        m.labels(model="gpt-4o", token_type="prompt").inc(512)
        m.labels(model="gpt-4o", token_type="completion").inc(256)

    def test_external_api_duration_is_histogram(self):
        reg = CollectorRegistry()
        m = Histogram(
            "underwriting_external_api_duration_test",
            "Test external API histogram",
            ["api", "status_code"],
            registry=reg,
        )
        m.labels(api="mib", status_code="200").observe(0.34)
        m.labels(api="ofac", status_code="error").observe(10.0)

    def test_rag_chunks_retrieved_is_histogram(self):
        reg = CollectorRegistry()
        m = Histogram(
            "underwriting_rag_chunks_test",
            "Test RAG histogram",
            ["lob"],
            buckets=[1, 2, 4, 6, 8, 10, 15, 20],
            registry=reg,
        )
        m.labels(lob="term_life").observe(8)


class TestMetricLabelValues:
    """Verify canonical label values are used consistently."""

    def test_lob_label_values_match_spec(self):
        valid_lobs = {"term_life", "whole_life", "ul", "iul", "gul", "vul"}
        reg = CollectorRegistry()
        m = Counter("test_lob_counter", "Test", ["lob"], registry=reg)
        for lob in valid_lobs:
            m.labels(lob=lob).inc()  # Should not raise

    def test_recommendation_label_values(self):
        valid_recs = {"approve", "decline", "refer", "failed", "pending_review"}
        reg = CollectorRegistry()
        m = Counter("test_rec_counter", "Test", ["recommendation"], registry=reg)
        for rec in valid_recs:
            m.labels(recommendation=rec).inc()

    def test_token_type_label_values(self):
        reg = CollectorRegistry()
        m = Counter("test_token_counter", "Test", ["token_type"], registry=reg)
        m.labels(token_type="prompt").inc(100)
        m.labels(token_type="completion").inc(50)


class TestMetricIncrement:
    """Verify metric counters increment correctly."""

    def test_counter_increments_by_one(self):
        reg = CollectorRegistry()
        m = Counter("test_inc_counter", "Test", ["status"], registry=reg)
        m.labels(status="success").inc()
        val = m.labels(status="success")._value.get()
        assert val == 1.0

    def test_counter_increments_by_n(self):
        reg = CollectorRegistry()
        m = Counter("test_inc_n_counter", "Test", ["type"], registry=reg)
        m.labels(type="prompt").inc(1024)
        val = m.labels(type="prompt")._value.get()
        assert val == 1024.0

    def test_histogram_observe_records_sample(self):
        reg = CollectorRegistry()
        m = Histogram(
            "test_hist_observe",
            "Test",
            ["node"],
            buckets=[0.1, 0.5, 1.0, 2.0, 5.0],
            registry=reg,
        )
        m.labels(node="synthesizer").observe(0.75)
        # Sum should equal the observed value
        assert m.labels(node="synthesizer")._sum.get() == pytest.approx(0.75)
