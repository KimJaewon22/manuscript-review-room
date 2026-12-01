"""Load the optional graph runtime only after disabling tracing."""

import os
import sys

from ..user_messages import GRAPH_UNAVAILABLE

TRACING_VARS = (
    "LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING", "LANGSMITH_TRACING_V2",
)


def harden():
    for name in TRACING_VARS:
        os.environ[name] = "false"


def load_runtime():
    if sys.version_info < (3, 10):
        raise ValueError(GRAPH_UNAVAILABLE)
    harden()
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError as exc:
        raise ValueError(GRAPH_UNAVAILABLE) from exc
    return END, START, StateGraph


def available():
    try:
        load_runtime()
    except ValueError:
        return False
    return True
