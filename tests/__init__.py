"""Test package.

Marking ``tests`` as a real package (instead of a namespace package) makes the
``from tests.fakes import ...`` absolute imports resolve to this directory even
when another top-level ``tests`` package is installed in site-packages.
"""
