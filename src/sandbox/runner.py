"""Pluggable sandbox execution runner for BoxLite, Sandcovery, and local isolated execution."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from src.config import Settings, get_settings

try:
    import boxlite  # type: ignore
except ImportError:  # pragma: no cover
    boxlite = None


@dataclass(frozen=True)
class SandboxResult:
    """Outcome of running a verification script inside an isolated sandbox."""

    ok: bool
    backend_used: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: float
    output_json: dict[str, Any] | None = None
    fallback_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "backend_used": self.backend_used,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "output_json": self.output_json,
            "fallback_reason": self.fallback_reason,
        }


def _parse_json_stdout(stdout: str) -> dict[str, Any] | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"result": parsed}
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    continue
    return None


def _run_local_isolated(
    script_code: str,
    input_files: dict[str, str],
    timeout_sec: int,
    fallback_reason: str | None = None,
) -> SandboxResult:
    """Execute Python verification in an isolated temp directory with stripped env (`python -I`)."""
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="auditstack_sandbox_") as tmp:
        workdir = Path(tmp)
        for rel_name, content in input_files.items():
            safe_name = Path(rel_name).name
            (workdir / safe_name).write_text(content, encoding="utf-8")
        script_path = workdir / "verify_task.py"
        script_path.write_text(script_code, encoding="utf-8")

        safe_env = {
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(script_path)],
                cwd=str(workdir),
                env=safe_env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return SandboxResult(
                ok=proc.returncode == 0,
                backend_used="local-isolated",
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                duration_ms=elapsed,
                output_json=_parse_json_stdout(proc.stdout),
                fallback_reason=fallback_reason,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return SandboxResult(
                ok=False,
                backend_used="local-isolated",
                exit_code=-1,
                stdout=exc.stdout or "",
                stderr=f"Sandbox execution timed out after {timeout_sec}s",
                duration_ms=elapsed,
                fallback_reason=fallback_reason,
            )


def _run_boxlite_sdk(script_code: str, input_files: dict[str, str], timeout_sec: int) -> SandboxResult:
    """Execute inside a BoxLite microVM when the `boxlite` SDK is installed."""
    start = time.perf_counter()

    async def _exec() -> tuple[int, str, str]:
        async with boxlite.SimpleBox(image="python:3.12-slim") as box:  # type: ignore[attr-defined]
            for rel_name, content in input_files.items():
                safe_name = Path(rel_name).name
                await box.write_file(f"/workspace/{safe_name}", content)
            await box.write_file("/workspace/verify_task.py", script_code)
            res = await box.exec("python", "/workspace/verify_task.py", cwd="/workspace", timeout=timeout_sec)
            return res.exit_code, res.stdout, res.stderr

    exit_code, stdout, stderr = asyncio.run(_exec())
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    return SandboxResult(
        ok=exit_code == 0,
        backend_used="boxlite-sdk",
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=elapsed,
        output_json=_parse_json_stdout(stdout),
    )


def _run_boxlite_cloud(
    script_code: str,
    input_files: dict[str, str],
    cfg: Settings,
    timeout_sec: int,
) -> SandboxResult:
    """Execute in BoxLite Cloud when BOXLITE_API_KEY is configured."""
    start = time.perf_counter()
    headers = {"Authorization": f"Bearer {cfg.boxlite_api_key}", "Content-Type": "application/json"}
    payload = {
        "runtime": "python3",
        "code": script_code,
        "files": {Path(k).name: v for k, v in input_files.items()},
        "timeout_seconds": timeout_sec,
    }
    with httpx.Client(timeout=float(timeout_sec + 10)) as client:
        resp = client.post(f"{cfg.boxlite_api_url}/boxes/execute", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    stdout = data.get("stdout", "")
    stderr = data.get("stderr", "")
    exit_code = int(data.get("exit_code", 0))
    return SandboxResult(
        ok=exit_code == 0,
        backend_used="boxlite-cloud",
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=elapsed,
        output_json=_parse_json_stdout(stdout),
    )


def _run_sandcovery(
    script_code: str,
    input_files: dict[str, str],
    cfg: Settings,
    timeout_sec: int,
) -> SandboxResult:
    """Execute inside an ephemeral Sandcovery cloud sandbox when SANDCOVERY_API_KEY is set."""
    start = time.perf_counter()
    headers = {"Authorization": f"Bearer {cfg.sandcovery_api_key}", "Content-Type": "application/json"}
    payload = {
        "language": "python",
        "code": script_code,
        "files": {Path(k).name: v for k, v in input_files.items()},
        "timeout": timeout_sec,
    }
    with httpx.Client(timeout=float(timeout_sec + 10)) as client:
        resp = client.post(f"{cfg.sandcovery_api_url}/sandboxes/run", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    stdout = data.get("stdout", "")
    stderr = data.get("stderr", "")
    exit_code = int(data.get("exit_code", 0))
    return SandboxResult(
        ok=exit_code == 0,
        backend_used="sandcovery",
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=elapsed,
        output_json=_parse_json_stdout(stdout),
    )


def available_sandbox_backends(settings: Settings | None = None) -> list[str]:
    """List currently available sandbox backends in priority order."""
    cfg = settings or get_settings()
    backends: list[str] = []
    if boxlite is not None:
        backends.append("boxlite-sdk")
    if cfg.boxlite_api_key:
        backends.append("boxlite-cloud")
    if cfg.sandcovery_api_key:
        backends.append("sandcovery")
    backends.append("local-isolated")
    return backends


def run_in_sandbox(
    script_code: str,
    *,
    input_files: dict[str, str] | None = None,
    preferred_backend: str | None = None,
    timeout_sec: int = 15,
) -> SandboxResult:
    """Run Python verification code inside BoxLite, Sandcovery, or an isolated local subprocess."""
    cfg = get_settings()
    files = input_files or {}
    mode = (preferred_backend or cfg.sandbox_mode or "auto").strip().lower()

    if mode in ("boxlite", "auto"):
        if boxlite is not None:
            try:
                return _run_boxlite_sdk(script_code, files, timeout_sec)
            except Exception as exc:  # noqa: BLE001
                if mode == "boxlite" and not cfg.boxlite_api_key:
                    return _run_local_isolated(script_code, files, timeout_sec, f"boxlite SDK failed: {exc}")
        if cfg.boxlite_api_key:
            try:
                return _run_boxlite_cloud(script_code, files, cfg, timeout_sec)
            except Exception as exc:  # noqa: BLE001
                if mode == "boxlite":
                    return _run_local_isolated(script_code, files, timeout_sec, f"boxlite Cloud failed: {exc}")

    if mode in ("sandcovery", "auto") and cfg.sandcovery_api_key:
        try:
            return _run_sandcovery(script_code, files, cfg, timeout_sec)
        except Exception as exc:  # noqa: BLE001
            return _run_local_isolated(script_code, files, timeout_sec, f"sandcovery failed: {exc}")

    return _run_local_isolated(script_code, files, timeout_sec)
