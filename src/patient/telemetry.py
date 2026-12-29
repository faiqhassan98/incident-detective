"""OpenTelemetry setup shared by both services. Off unless an OTLP endpoint is set."""

import json
import logging
import os

from opentelemetry import metrics, trace
from opentelemetry.logs import SeverityNumber, get_logger, set_logger_provider
from opentelemetry.sdk.resources import Resource

from .components import LOG_FORMATS

SEVERITY = {
    "info": SeverityNumber.INFO,
    "warning": SeverityNumber.WARN,
    "error": SeverityNumber.ERROR,
}


def setup(service: str) -> None:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create({"service.name": service})
    tracers = TracerProvider(resource=resource)
    tracers.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracers)
    reader = PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=5000)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))
    loggers = LoggerProvider(resource=resource)
    loggers.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(loggers)


def instrument(app) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,lab/.*")


def log(level: str, message: str, release=None, **fields) -> None:
    """One structured log line. Loki links it to the active trace. The release's log format
    changes only the text of the line; the attributes Grafana filters on stay the same."""
    attributes = {k: str(v) for k, v in fields.items()}
    if release is None or LOG_FORMATS[release.log_format]["format"] == "text":
        text = f"{message} {fields}"
        body = message
    else:
        text = body = json.dumps({"level": level, "message": message, **attributes})
    logging.getLogger("incident").log(getattr(logging, level.upper()), "%s", text)
    get_logger("incident").emit(
        severity_number=SEVERITY[level],
        severity_text=level.upper(),
        body=body,
        attributes=attributes,
    )


def trace_id() -> str:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else ""
