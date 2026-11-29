"""把"不跨包 import"变成断言，而不是写进文档靠记性。

为什么用**子进程**：pytest 会话里 `rag` / `web` 早就被 notes-qa 的测试导入过了，
在同一个进程里查 `sys.modules` 只会看到别人的痕迹，永远绿。换个干净的解释器才验得准。

为什么要在意：`process_ai` 将来要进 CI 与别人的机器，而 `rag` / `web` 依赖
`fastembed`、`jieba` 这些重依赖；一旦反向依赖，检查器就再也装不到"只有 Python"的地方了。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1]

_SCRIPT = """
import sys

import process_ai

forbidden = {"rag", "web", "config", "tools", "agent", "mcp_server", "notes_qa"}
found = sorted(forbidden & set(sys.modules))
print("FORBIDDEN=" + ",".join(found))
print("OK=" + str(process_ai.check_program("G21\\nG0 X50 Z2\\nM30\\n").ok))
"""


def test_importing_process_ai_pulls_in_no_notes_qa_modules():
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _SCRIPT],
        cwd=PACKAGE_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr[-1000:]
    assert "FORBIDDEN=" in proc.stdout, proc.stdout + proc.stderr[-1000:]
    forbidden = proc.stdout.split("FORBIDDEN=")[1].splitlines()[0]
    assert forbidden == "", (
        f"process_ai 不许依赖 notes-qa 的模块，实际导入了：{forbidden}"
    )
    assert "OK=True" in proc.stdout
