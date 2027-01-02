"""Unified CLI for Stage 1 Native Linux Warband AutoQA gates."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .config_gen import SilentLaunchConfig, write_silent_launch_files
from .sourcemap import build_sourcemap, load_opcode_table, resolve_rgl_log
from .autoplay_session import AutoplaySessionRunner, SessionRecorder, XdotoolUiDriver
from .bug_ticket import BugTicket
from .orchestrator import AgentPatchProposal, AutoQARepairOrchestrator, CodingAgentClient
from .patch_verifier import SixGatePatchVerifier
from .static_audit import run_static_audit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autoqa", description="Native Linux Warband AutoQA Stage 1 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # gen-config
    p_cfg = sub.add_parser("gen-config", help="Generate silent $HOME/.mbwarband launch files.")
    p_cfg.add_argument("--home-dir", type=Path, required=True)
    p_cfg.add_argument("--module", required=True)
    p_cfg.add_argument("--lang", default="en")
    p_cfg.add_argument("--profile", choices=("logic_stress", "studio_visual"), default="logic_stress")
    p_cfg.add_argument("--width", type=int, default=1280)
    p_cfg.add_argument("--height", type=int, default=720)
    p_cfg.add_argument("--max-fps", type=int, default=60)

    # build-sourcemap
    p_sm = sub.add_parser("build-sourcemap", help="Build AST build_sourcemap.json from Module System.")
    p_sm.add_argument("--ms-dir", type=Path, required=True)
    p_sm.add_argument("--out", type=Path, required=True)

    # parse-log
    p_log = sub.add_parser("parse-log", help="Resolve rgl_log.txt errors via build_sourcemap.json.")
    p_log.add_argument("--log", type=Path, required=True)
    p_log.add_argument("--sourcemap", type=Path, default=None)
    p_log.add_argument("--header-operations", type=Path, default=None)

    # static-audit
    p_aud = sub.add_parser("static-audit", help="Run Stage 1 static BRF/DDS/case/font/GLShader audit.")
    p_aud.add_argument("--mod-dir", type=Path, required=True)
    p_aud.add_argument("--openbrf-dump", type=Path, default=None)
    p_aud.add_argument("--openbrf-bin", type=Path, default=None)
    p_aud.add_argument("--out", type=Path, default=None)

    # verify-patch (Stage 4 Gates 1 & 2 CLI check on a unified git diff)
    p_vp = sub.add_parser("verify-patch", help="Run Stage 4 Gate 1 & Gate 2 anti-tamper checks on a git diff.")
    p_vp.add_argument("--diff", type=Path, required=True)

    # run-repair-loop (End-to-end BugTicket -> Coding Agent -> Six-Gate Verifier)
    p_rl = sub.add_parser("run-repair-loop", help="Run closed-loop AI Coding Agent + Six-Gate repair cycle.")
    p_rl.add_argument("--ticket", type=Path, required=True)
    p_rl.add_argument(
        "--diff",
        "--diff-file",
        dest="diff",
        type=Path,
        default=None,
        help="Offline candidate diff file (bypasses HTTP agent, runs Gate 1/2 precheck).",
    )
    p_rl.add_argument("--repo-root", type=Path, default=None, help="Repository root for host-side diff source audit.")
    p_rl.add_argument("--agent-base-url", default="")
    p_rl.add_argument("--agent-api-key", default="")
    p_rl.add_argument("--agent-model", default="gpt-4o-mini")
    p_rl.add_argument("--max-attempts", type=int, default=3)

    # autoplay-session (Unattended UI bootstrap, recording & post-run report/BugTicket)
    p_ap = sub.add_parser("autoplay-session", help="Run unattended menu bootstrap, telemetry/visual recording, and report synthesis.")
    p_ap.add_argument("--mod", required=True)
    p_ap.add_argument("--session-dir", type=Path, required=True)
    p_ap.add_argument("--ipc-url", default="http://127.0.0.1:8090")
    p_ap.add_argument("--display", default=":99")
    p_ap.add_argument("--slot", type=int, default=0)
    p_ap.add_argument("--rgl-log", type=Path, default=None)
    p_ap.add_argument("--sourcemap", type=Path, default=None)
    p_ap.add_argument("--header-operations", type=Path, default=None)
    p_ap.add_argument("--finalize-only", action="store_true", help="Skip live loop and synthesize session_report.json + bug_ticket.json.")

    args = parser.parse_args(argv)

    if args.cmd == "gen-config":
        cfg = SilentLaunchConfig(
            module_name=args.module,
            language=args.lang,
            profile=args.profile,
            display_width=args.width,
            display_height=args.height,
            max_framerate=args.max_fps,
        )
        written = write_silent_launch_files(args.home_dir, cfg)
        print(json.dumps({k: str(v) for k, v in written.items()}, indent=2))
        return 0

    if args.cmd == "build-sourcemap":
        payload = build_sourcemap(args.ms_dir, out_path=args.out)
        counts = {k: len(v) for k, v in payload["blocks"].items()}
        print(json.dumps({"out": str(args.out), "blocks": counts}, indent=2))
        return 0

    if args.cmd == "parse-log":
        smap = json.loads(args.sourcemap.read_text(encoding="utf-8")) if args.sourcemap else None
        opcodes = load_opcode_table(args.header_operations)
        entries = resolve_rgl_log(args.log.read_text(encoding="utf-8", errors="replace"), smap, opcodes)
        print(json.dumps([asdict(e) for e in entries], indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "static-audit":
        report = run_static_audit(
            mod_dir=args.mod_dir,
            openbrf_dump_path=args.openbrf_dump,
            openbrf_bin=args.openbrf_bin,
        )
        text = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0 if report.passed else 1

    if args.cmd == "verify-patch":
        diff_text = args.diff.read_text(encoding="utf-8", errors="replace")
        summary = SixGatePatchVerifier().verify(diff_text=diff_text, require_all_gates=False)
        payload = summary.to_dict()
        payload["full_approval_required"] = True
        if summary.verdict == "APPROVED_FOR_PR":
            payload["verdict"] = "PRECHECK_PASSED"
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 1

    if args.cmd == "run-repair-loop":
        ticket = BugTicket.model_validate_json(args.ticket.read_text(encoding="utf-8"))
        orch = AutoQARepairOrchestrator(max_attempts=args.max_attempts)
        if args.diff is not None:
            diff_text = args.diff.read_text(encoding="utf-8", errors="replace")
            agent_fn = lambda _t, _fb: AgentPatchProposal(diff_text=diff_text, rationale="cli-diff")
            res = orch.run_repair_loop(
                ticket=ticket,
                agent_fn=agent_fn,
                repo_root=args.repo_root,
                require_all_gates=False,
            )
            payload = res.to_dict()
            payload["precheck_only"] = True
            if res.status == "APPROVED_FOR_PR":
                payload["status"] = "PRECHECK_PASSED"
                print(json.dumps(payload, indent=2, ensure_ascii=False))
                return 0
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 1
        elif args.agent_base_url:
            client = CodingAgentClient(args.agent_base_url, args.agent_api_key, args.agent_model)
            agent_fn = client.propose_patch
        else:
            raise SystemExit("Either --diff or --agent-base-url must be provided.")
        res = orch.run_repair_loop(ticket=ticket, agent_fn=agent_fn, repo_root=args.repo_root)
        print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
        return 0 if res.status == "APPROVED_FOR_PR" else 1

    if args.cmd == "autoplay-session":
        recorder = SessionRecorder(args.session_dir)
        if not args.finalize_only:
            driver = XdotoolUiDriver(display=args.display)
            runner = AutoplaySessionRunner(ipc_base_url=args.ipc_url, ui_driver=driver, recorder=recorder)
            runner.bootstrap_to_overworld(slot_index=args.slot)
            runner.step_once()
        report, _ticket = recorder.finalize_report(
            mod_name=args.mod,
            rgl_log_path=args.rgl_log,
            sourcemap_path=args.sourcemap,
            header_operations_path=args.header_operations,
        )
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
