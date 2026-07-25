"""Kafka transport adapter for case ingestion (optional, not on the live HTTP path)."""

from backend.app.ps2_correlation.correlation_engine.kafka_ingestion import (
    KafkaAssessmentConsumer,
    KafkaIngestionConfig,
)

__all__ = ["KafkaAssessmentConsumer", "KafkaIngestionConfig"]
