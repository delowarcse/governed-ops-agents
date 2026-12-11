"""Governed agentic workflows for company operations.

Every agent is declared in a YAML spec with a trigger, a named owner, an explicit tool
allow-list and human approval points. The runtime enforces the spec on every tool call,
whatever the model asks for.
"""

__version__ = "0.1.0"
