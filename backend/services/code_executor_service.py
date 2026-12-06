import ast
import logging
import os
import subprocess
import sys
import tempfile
from typing import Any

logger = logging.getLogger(__name__)

MAX_EXECUTION_SECONDS = 5
MAX_OUTPUT_CHARS = 3000
MAX_MEMORY_BYTES = 128 * 1024 * 1024  # 128 MB cap on POSIX targets

BLOCKED_MODULES = {
    "os", "sys", "subprocess", "shutil", "socket", "http", "urllib", "requests",
    "httpx", "ctypes", "importlib", "multiprocessing", "threading", "pty", "fcntl",
    "pathlib", "glob", "signal", "pickle", "builtins", "inspect", "gc", "marshal",
}

BLOCKED_CALLS = {
    "open", "eval", "exec", "compile", "__import__", "input", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars", "dir",
}

def is_python_execution_enabled() -> bool:
    """
    Python code execution is disabled by default unless explicitly enabled in an
    isolated container/sandbox via ENABLE_PYTHON_EXECUTION=true.
    """
    return os.getenv("ENABLE_PYTHON_EXECUTION", "false").strip().lower() in ("true", "1", "yes")

def _apply_posix_limits() -> None:
    """Apply resource limits on POSIX systems before exec inside child process."""
    if os.name != "posix":
        return
    try:
        import resource

        setrlimit = resource.__dict__.get("setrlimit")
        if setrlimit is None:
            return
        rlimit_cpu = resource.__dict__.get("RLIMIT_CPU")
        rlimit_as = resource.__dict__.get("RLIMIT_AS")
        rlimit_fsize = resource.__dict__.get("RLIMIT_FSIZE")
        if rlimit_cpu is not None:
            setrlimit(rlimit_cpu, (MAX_EXECUTION_SECONDS, MAX_EXECUTION_SECONDS))
        if rlimit_as is not None:
            setrlimit(rlimit_as, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
        if rlimit_fsize is not None:
            setrlimit(rlimit_fsize, (1024 * 1024, 1024 * 1024))
    except Exception:
        pass

def _validate_python_ast(code: str) -> None:
    """Reject unsafe imports, dunder attribute escapes, and built-in calls before spawning subprocess."""
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in BLOCKED_MODULES:
                    raise SecurityError(f"Import of '{root_mod}' is restricted in sandbox.")
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root_mod = node.module.split(".")[0]
                if root_mod in BLOCKED_MODULES:
                    raise SecurityError(f"Import from '{root_mod}' is restricted in sandbox.")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise SecurityError("Access to dunder attributes is restricted in sandbox.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALLS:
                raise SecurityError(f"Call to '{node.func.id}()' is restricted in sandbox.")

class SecurityError(Exception):
    pass

def execute_python_code(code: str) -> dict[str, Any]:
    """
    Execute Python code only when ENABLE_PYTHON_EXECUTION=true in an isolated environment.
    NOTE: AST filtering and subprocess execution alone are NOT a complete OS sandbox;
    keep disabled on shared/untrusted hosting environments.
    """
    if not is_python_execution_enabled():
        return {
            "success": False,
            "disabled": True,
            "error": (
                "Public Python code execution is disabled in this environment because "
                "container-level sandbox isolation is unavailable. Use the safe math calculator "
                "for arithmetic and numeric problems."
            ),
        }

    if not code or not isinstance(code, str) or not code.strip():
        return {"error": "No Python code provided."}

    try:
        _validate_python_ast(code)
    except SyntaxError as e:
        return {"error": f"SyntaxError: {e.msg} (line {e.lineno})"}
    except SecurityError as e:
        return {"error": f"Sandbox restriction: {str(e)}"}

    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            script_path = os.path.join(tmp_dir, "sandbox_script.py")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(code)

            safe_env = {
                "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            }

            run_kwargs: dict[str, Any] = {
                "cwd": tmp_dir,
                "env": safe_env,
                "capture_output": True,
                "text": True,
                "timeout": MAX_EXECUTION_SECONDS,
            }
            if os.name == "posix":
                run_kwargs["preexec_fn"] = _apply_posix_limits

            proc = subprocess.run([sys.executable, "-I", script_path], **run_kwargs)

            stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
            stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS]

            return {
                "exit_code": proc.returncode,
                "stdout": stdout.strip(),
                "stderr": stderr.strip(),
                "success": proc.returncode == 0,
            }
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "error": f"Execution timed out after {MAX_EXECUTION_SECONDS} seconds.",
        }
    except Exception as e:
        logger.error("Sandbox execution failure: %s", str(e))
        return {"success": False, "error": f"Execution error: {str(e)}"}
