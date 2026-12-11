"""Programmable Voice flows (docs/PV_FLOWS_CONTRACT.md).

A customer draws how a call is handled; the server validates the graph
(``graph``), compiles it to a plan (``compiler``, the only plan writer) and
serves the plan to the call engine as instruction documents (``render``,
``documents``). The engine never learns what a flow is.

Pure modules first (``graph``, ``templates``, ``compiler``, ``render``,
``urls``), the database on top (``store``), then the routes (``routes``,
``documents``).
"""
