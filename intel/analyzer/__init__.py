"""Análise determinística e extração de evidências candidatas."""

from intel.analyzer.core import (
    AnalyzerError,
    CLASSIFIER_NAME,
    CLASSIFIER_VERSION,
    analyze_investigation,
    classify_document,
    get_evidence,
    list_analysis_runs,
    list_investigation_evidence,
)

__all__ = [
    "AnalyzerError", "CLASSIFIER_NAME", "CLASSIFIER_VERSION",
    "analyze_investigation", "classify_document", "get_evidence",
    "list_analysis_runs", "list_investigation_evidence",
]
