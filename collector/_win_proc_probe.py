"""Read-only Windows `tasklist` CLI process liveness probe with CREATE_NO_WINDOW and GBK fallback."""
from __future__ import annotations

import csv, io, locale, math, os, posixpath, re, subprocess
from collector.liveness import _unpack_runner_result

TASKLIST_COMMAND = ("tasklist", "/FO", "CSV", "/NH")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_INFO_PREFIXES = ("info:", "信息:", "信息：", "資訊:", "資訊：", "情報:", "情報：")
_INTERPRETER_IMAGE = re.compile(r"(?:node(?:js)?|pythonw?(?:[0-9.]+)?|pyw?|pypy(?:[0-9.]+)?|bun|deno)")
_WIN_IMAGE_ALIASES = {
    "dsh": "deepseek_harness", "deepseek-harness": "deepseek_harness",
    "deepseek_harness": "deepseek_harness", "dsh-desktop": "deepseek_harness",
    "deepseekharness": "deepseek_harness", "claude": "claude_code",
    "claude-code": "claude_code", "claudecode": "claude_code",
    "qwen": "qwen_code", "qwen-code": "qwen_code", "qwen_code": "qwen_code",
    "qwencode": "qwen_code", "qcode": "qwen_code", "qoder": "qoder",
    "qodercli": "qoder", "qoder-cli": "qoder", "qoder-cn": "qoder",
    "qodercn": "qoder", "qoderclicn": "qoder", "zcode": "zcode",
    "zcode-cli": "zcode", "workbuddy": "workbuddy", "codebuddy": "codebuddy", "cbc": "codebuddy",
}


def decode_windows_output(raw: bytes | None, *, fallback_encoding: str | None = None) -> str:
    """Decode Windows console bytes: strict UTF-8 first, then active locale/CP936/GB18030."""
    if not raw:
        return ""
    for enc in ("utf-8", fallback_encoding, locale.getpreferredencoding(False), "mbcs", "gb18030"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _normalize_image_name(raw_image: str) -> str:
    cleaned = raw_image.strip().strip("\"'")
    if not cleaned:
        return ""
    base = posixpath.basename(cleaned.replace("\\", "/")).lower()
    return base[:-4] if base.endswith(".exe") and len(base) > 4 else base


def _parse_tasklist_csv(output: str) -> tuple[set[str], int, bool, bool]:
    if not isinstance(output, str) or not output.strip():
        return set(), 0, False, False
    live: set[str] = set()
    valid_rows = 0
    saw_info = saw_interpreter = False
    for row in csv.reader(io.StringIO(output)):
        if not row or not any(cell.strip() for cell in row):
            continue
        first = row[0].strip()
        if first.lower().startswith(_INFO_PREFIXES):
            saw_info = True
            continue
        if len(row) < 2 or not first or not row[1].strip().isdigit():
            continue
        valid_rows += 1
        stem = _normalize_image_name(first)
        if not stem:
            continue
        saw_interpreter |= _INTERPRETER_IMAGE.fullmatch(stem) is not None
        mapped = _WIN_IMAGE_ALIASES.get(stem) or _WIN_IMAGE_ALIASES.get(re.sub(r"[\s_-]+", "", stem))
        if mapped is not None:
            live.add(mapped)
    return live, valid_rows, saw_info, saw_interpreter


def parse_windows_tasklist_live_sources(output: str) -> set[str]:
    """Parse `tasklist /FO CSV /NH` stdout into active V1 CLI/Desktop agent source names."""
    return _parse_tasklist_csv(output)[0]


def _run_tasklist_default(cmd: list[str], timeout: float) -> tuple[int, str, str] | None:
    kwargs: dict = {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE, "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except OSError:
        return None
    try:
        out_b, err_b = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        return None
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
        return None
    return proc.returncode, decode_windows_output(out_b), decode_windows_output(err_b)


def probe_windows_live_cli_sources(timeout: float = 1.5, *, runner=None) -> set[str] | None:
    """Return active agent sources on Windows via windowless `tasklist`, or None on failure."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        return None
    cmd = list(TASKLIST_COMMAND)
    if runner is None:
        if os.name != "nt":
            return None
        outcome = _run_tasklist_default(cmd, float(timeout))
    else:
        try:
            outcome = _unpack_runner_result(runner(cmd, timeout=float(timeout)))
        except (subprocess.TimeoutExpired, TimeoutError, OSError):
            return None
    if outcome is None:
        return None
    rc, stdout, stderr = outcome
    if rc != 0 or stderr.strip() or not stdout.strip():
        return None
    live, valid_rows, saw_info, saw_interpreter = _parse_tasklist_csv(stdout)
    # Image names alone cannot identify the CLI running inside an interpreter.
    return None if (saw_info or valid_rows == 0 or saw_interpreter) else live
