"""Pure Native Linux Mount & Blade: Warband AutoQA package (Stage 1 + Stage 2 + Stage 3).

Stage 1:
- Launcher-free silent config generation (`autoqa.config_gen`)
- Python 3 AST Sourcemap generation and `rgl_log.txt` reverse lookup (`autoqa.sourcemap`)
- Static BRF/DDS/case-sensitivity/font/GLShader pre-flight audit (`autoqa.static_audit`)
- Unified CLI entry point (`autoqa.cli`)

Stage 2:
- Local HTTP bidirectional IPC controller & 365-day planner (`autoqa.ipc_controller`)
- 32-bit `VmSize` (> 2.6 GiB) & 30-day cold-restart circuit breaker (`autoqa.memory_guard`)
- `sg00.sav`–`sg08.sav` 9-slot ring rotator & X11 F12 quicksave (`autoqa.save_rotator`)
- `gdb --batch` crash forensics & 30s heartbeat watchdog (`autoqa.watchdog`)

Stage 3:
- MIT-SHM screen capture & `mt_autotest_studio` 4-view contact sheet (`autoqa.studio_capture`)
- Three-stage hybrid visual bug detection funnel: CV / OCR / VLM (`autoqa.visual_funnel`)
- Two-stage structured JSON Bug Ticket synthesizer (`autoqa.bug_ticket`)
"""

__all__ = [
    "bug_ticket",
    "config_gen",
    "ipc_controller",
    "memory_guard",
    "save_rotator",
    "sourcemap",
    "static_audit",
    "studio_capture",
    "visual_funnel",
    "watchdog",
]
