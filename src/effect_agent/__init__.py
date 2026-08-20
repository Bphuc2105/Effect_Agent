"""Effect Agent — giám sát React effect và hướng dẫn refactor thành dynamic component.

Phân tích tĩnh bằng tree-sitter (AST), không dùng LLM.
"""

from .cli import main

__all__ = ["main"]
__version__ = "0.1.0"
