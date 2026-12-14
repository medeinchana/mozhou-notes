"""Global CLI shim & Antigravity/Codex Skill installer for 墨舟笔记 (`mozhou`)."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def get_repo_root() -> Path:
    """Resolve 墨舟笔记 repository root regardless of caller CWD."""
    env_root = os.getenv("SHIZHI_REPO_ROOT")
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if (candidate / "backend").is_dir():
            return candidate
    # backend/app/cli/installer.py -> parents[3] == repo root
    return Path(__file__).resolve().parents[3]


def get_backend_dir(repo_root: Optional[Path] = None) -> Path:
    root = Path(repo_root).resolve() if repo_root is not None else get_repo_root()
    return root / "backend"


def get_python_executable(repo_root: Optional[Path] = None) -> Path:
    """Prefer the project's dedicated backend .venv Python."""
    backend_dir = get_backend_dir(repo_root)
    candidates = [
        backend_dir / ".venv" / "Scripts" / "python.exe",
        backend_dir / ".venv" / "bin" / "python",
        backend_dir / ".venv" / "bin" / "python3",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return Path(sys.executable).resolve()


def get_skill_source(repo_root: Optional[Path] = None) -> Path:
    root = Path(repo_root).resolve() if repo_root is not None else get_repo_root()
    return root / "skills" / "mozhou-notes" / "SKILL.md"


def get_install_targets(home_dir: Optional[Path] = None) -> Dict[str, Path]:
    """Return all global install target paths (never touches ~/.gemini/config/skills/)."""
    home = Path(home_dir).expanduser().resolve() if home_dir is not None else Path.home().resolve()
    bin_dir = home / ".local" / "bin"
    cli_cmd = bin_dir / "mozhou.cmd"
    cli_sh = bin_dir / "mozhou"
    cli_primary = cli_cmd if os.name == "nt" else cli_sh
    agy_skill = home / ".agents" / "skills" / "mozhou-notes" / "SKILL.md"
    codex_skill = home / ".codex" / "skills" / "mozhou-notes" / "SKILL.md"
    return {
        "home": home,
        "bin_dir": bin_dir,
        "cli_cmd": cli_cmd,
        "cli_sh": cli_sh,
        "cli_primary": cli_primary,
        "agy_skill": agy_skill,
        "codex_skill": codex_skill,
    }


def _render_cmd_shim(repo_root: Path, backend_dir: Path, python_exe: Path) -> str:
    # `chcp 65001 >nul 2>&1` ensures UTF-8 paths
    # and UTF-8 Chinese CLI arguments work reliably in CP936, CP65001, PowerShell,
    # and headless MCP stdio pipes without leaking anything to stdout.
    # Invoking `__main__.py` directly lets it silence import-time `app/__init__.py`
    # chatter before `app` is imported, keeping `--json` and MCP stdio 100% pure.
    entry_script = backend_dir / "app" / "cli" / "__main__.py"
    lines = [
        "@echo off",
        "setlocal",
        "chcp 65001 >nul 2>&1",
        'set "PYTHONUTF8=1"',
        'set "PYTHONIOENCODING=utf-8"',
        f'set "SHIZHI_REPO_ROOT={repo_root}"',
        f'set "SHIZHI_BACKEND_DIR={backend_dir}"',
        f'set "PYTHONPATH={backend_dir};%PYTHONPATH%"',
        f'"{python_exe}" "{entry_script}" %*',
        'set "EXIT_CODE=%ERRORLEVEL%"',
        "exit /b %EXIT_CODE%",
    ]
    return "\r\n".join(lines) + "\r\n"


def _render_posix_shim(repo_root: Path, backend_dir: Path, python_exe: Path) -> str:
    repo_posix = repo_root.as_posix()
    backend_posix = backend_dir.as_posix()
    py_posix = python_exe.as_posix()
    entry_posix = (backend_dir / "app" / "cli" / "__main__.py").as_posix()
    lines = [
        "#!/usr/bin/env sh",
        "export PYTHONUTF8=1",
        "export PYTHONIOENCODING=utf-8",
        f'export SHIZHI_REPO_ROOT="{repo_posix}"',
        f'export SHIZHI_BACKEND_DIR="{backend_posix}"',
        f'exec "{py_posix}" "{entry_posix}" "$@"',
    ]
    return "\n".join(lines) + "\n"


def _write_text_atomic(target: Path, content: str, *, newline: Optional[str] = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline=newline) as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def install_cli_shims(
    *,
    home_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
    python_exe: Optional[Path] = None,
) -> Dict[str, Any]:
    """Write both Windows (`mozhou.cmd`) and POSIX/Git Bash (`mozhou`) global shims."""
    root = Path(repo_root).resolve() if repo_root is not None else get_repo_root()
    backend_dir = get_backend_dir(root)
    py_exe = Path(python_exe).resolve() if python_exe is not None else get_python_executable(root)
    targets = get_install_targets(home_dir)

    cmd_content = _render_cmd_shim(root, backend_dir, py_exe)
    sh_content = _render_posix_shim(root, backend_dir, py_exe)

    # 保留旧命令供已经接入的 MCP 客户端和脚本使用。
    for name in ("mozhou", "shizhi"):
        cmd = targets["bin_dir"] / f"{name}.cmd"
        script = targets["bin_dir"] / name
        _write_text_atomic(cmd, cmd_content, newline="")
        _write_text_atomic(script, sh_content, newline="")
        try:
            script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass

    return {
        "cli_cmd": str(targets["cli_cmd"]),
        "cli_sh": str(targets["cli_sh"]),
        "cli_primary": str(targets["cli_primary"]),
        "python": str(py_exe),
        "repo_root": str(root),
        "installed": targets["cli_cmd"].is_file() and targets["cli_sh"].is_file(),
    }


def install_skills(
    *,
    home_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Copy `skills/mozhou-notes/SKILL.md` to Antigravity (`~/.agents/skills`) and Codex (`~/.codex/skills`)."""
    root = Path(repo_root).resolve() if repo_root is not None else get_repo_root()
    source = get_skill_source(root)
    if not source.is_file():
        raise FileNotFoundError(f"找不到全局 Skill 源文件：{source}")

    content = source.read_text(encoding="utf-8")
    metadata = (source.parent / "agents" / "openai.yaml").read_text(encoding="utf-8")
    targets = get_install_targets(home_dir)

    for target in (targets["agy_skill"], targets["codex_skill"]):
        _write_text_atomic(target, content)
        _write_text_atomic(target.parent / "agents" / "openai.yaml", metadata)

    return {
        "source": str(source),
        "agy_skill_path": str(targets["agy_skill"]),
        "agy_skill_installed": targets["agy_skill"].is_file(),
        "codex_skill_path": str(targets["codex_skill"]),
        "codex_skill_installed": targets["codex_skill"].is_file(),
    }


def install_all(
    *,
    home_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
    python_exe: Optional[Path] = None,
) -> Dict[str, Any]:
    """Install both global CLI shims and Antigravity/Codex skills."""
    cli_res = install_cli_shims(home_dir=home_dir, repo_root=repo_root, python_exe=python_exe)
    skill_res = install_skills(home_dir=home_dir, repo_root=repo_root)
    return {
        "cli_command": "mozhou",
        "cli_installed": cli_res["installed"],
        "cli_path": cli_res["cli_primary"],
        "cli_cmd_path": cli_res["cli_cmd"],
        "cli_sh_path": cli_res["cli_sh"],
        "python": cli_res["python"],
        "repo_root": cli_res["repo_root"],
        "skill_source": skill_res["source"],
        "agy_skill_installed": skill_res["agy_skill_installed"],
        "agy_skill_path": skill_res["agy_skill_path"],
        "codex_skill_installed": skill_res["codex_skill_installed"],
        "codex_skill_path": skill_res["codex_skill_path"],
    }


def check_install_status(home_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Inspect global CLI & Skill installation status on disk."""
    targets = get_install_targets(home_dir)
    return {
        "cli_command": "mozhou",
        "cli_installed": targets["cli_primary"].is_file(),
        "cli_path": str(targets["cli_primary"]),
        "agy_skill_installed": targets["agy_skill"].is_file(),
        "agy_skill_path": str(targets["agy_skill"]),
        "codex_skill_installed": targets["codex_skill"].is_file(),
        "codex_skill_path": str(targets["codex_skill"]),
    }
