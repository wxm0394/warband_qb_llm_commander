"""Pure Native Linux Mount & Blade: Warband AutoQA Stage 1 package.

Provides:
- Launcher-free silent config generation (`autoqa.config_gen`)
- Python 3 AST Sourcemap generation and `rgl_log.txt` reverse lookup (`autoqa.sourcemap`)
- Static BRF/DDS/case-sensitivity/font/GLShader pre-flight audit (`autoqa.static_audit`)
- Unified CLI entry point (`autoqa.cli`)
"""

__all__ = ["config_gen", "sourcemap", "static_audit"]
