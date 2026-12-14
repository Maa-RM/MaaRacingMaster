# -*- coding: utf-8 -*-
"""扫出测试里的所有跳过点，生成可复算的「跳过清单」。

为什么要有这一份：跳过不写进日志，就等于那层门禁不存在。CI 侧已经用 `pytest -ra`
把每次运行的跳过清单打到日志里；本工具补的是**静态视图**——不跑测试也能看出
「哪些文件会跳过、跳的触发条件是什么、跳过期间缺的是哪一块覆盖」，用来核对
台账里的「当前真实覆盖边界」有没有过期。

用法::

    python tools/skip_inventory.py            # Markdown 表格（默认按文件聚合）
    python tools/skip_inventory.py --json     # 机器可读，便于比对两年后的漂移
    python tools/skip_inventory.py --all      # 连归档区（_archive/retired）也列

口径：只认三种写法——`@pytest.mark.skipif(...)`、`pytestmark = pytest.mark.skipif(...)`、
函数体里的 `pytest.skip(...)`。`skipif` 的参数取源码原文（不执行条件），reason 取字符串
字面量的首个可读片段。判据是「写了跳过」，不是「这次真的跳了」；后者看 `pytest -ra`。
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import TypeGuard

REPO = Path(__file__).resolve().parent.parent
TEST_ROOTS = (
    REPO / "tests",
    REPO / "maaracing_master" / "plugins",
)

# 触发条件的归因：靠 reason 里的关键词，把「缺什么」归到可行动的几类上。
# 顺序即优先级：先判精确短语，别让「手柄导航契约需要完整运行时依赖」被归成「无手柄」。
CATEGORIES = (
    ("完整运行时依赖", "缺完整运行时依赖（maa / windows-capture / cv2 等）"),
    ("无手柄连接", "本机无手柄"),
    ("无头浏览器", "缺无头浏览器（或缺 --dump-dom 能力）"),
    ("node", "缺 node"),
    ("dotnet", "缺 .NET SDK／运行时"),
    ("模型", "归档模型不在树内"),
    ("真源", "缺真源文件"),
    ("导入失败", "可选模块导入失败（依赖缺失）"),
)


def _classify(reason: str) -> str:
    for keyword, label in CATEGORIES:
        if keyword in reason:
            return label
    return "其他（见 reason 原文）"


def _string_literals(node: ast.AST) -> str:
    """从 reason= 的实参里抠出可读文本；拿不到就退化成源码片段。"""
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            text = " ".join(child.value.split())
            if text:
                return text
    return ast.unparse(node)[:120]


def _is_skipif_decorator(node: ast.AST) -> TypeGuard[ast.Call]:
    """既是判据也是类型窄化：命中后调用方拿到的就是 ast.Call，不必再断言。"""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "skipif"
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "mark"
    )


def _reason_of(call: ast.Call) -> str:
    for kw in call.keywords:
        if kw.arg == "reason":
            return _string_literals(kw.value)
    return "（未写 reason：违反 CONTRIBUTING「跳过必须写清缺什么」）"


def _condition_of(call: ast.Call) -> str:
    return ast.unparse(call.args[0]) if call.args else "?"


def scan_file(path: Path) -> list[dict]:
    """返回该文件里的跳过点：行号 / 条件 / 原因 / 归类。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    hits: list[dict] = []

    def add(line: int, cond: str, reason: str) -> None:
        hits.append({
            "line": line,
            "condition": " ".join(cond.split()),
            "reason": reason,
            "category": _classify(reason),
        })

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                if _is_skipif_decorator(dec):
                    add(dec.lineno, _condition_of(dec), _reason_of(dec))
        # 模块级 pytestmark = [pytest.mark.skipif(...)] / pytest.mark.skipif(...)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
                if node.value is not None:
                    for child in ast.walk(node.value):
                        if _is_skipif_decorator(child):
                            add(node.lineno, _condition_of(child), _reason_of(child))
        # 函数体里的 pytest.skip(...)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "skip":
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest":
                reason = _string_literals(node.args[0]) if node.args else "（未给 reason）"
                add(node.lineno, "函数体内条件跳", reason)
    return hits


def collect(include_archive: bool) -> list[dict]:
    rows: list[dict] = []
    for root in TEST_ROOTS:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if not include_archive and "_archive" in rel:
                continue
            hits = scan_file(path)
            if hits:
                rows.append({"file": rel, "hits": hits})
    return rows


def as_table(rows: list[dict]) -> str:
    total = sum(len(r["hits"]) for r in rows)
    lines = [f"{len(rows)} 个测试文件有跳过点，共 {total} 处。", "", "| 文件 | 处 | 触发条件 | 原因 | 归因 |", "| --- | --- | --- | --- | --- |"]
    for row in rows:
        conds = sorted({h["condition"] for h in row["hits"] if h["condition"] != "函数体内条件跳"})
        cats = sorted({h["category"] for h in row["hits"]})
        reason = " / ".join(sorted({h["reason"] for h in row["hits"]}))[:160]
        lines.append(
            f"| `{row['file']}` | {len(row['hits'])} | {' / '.join(conds)[:80] or '函数体内条件'} | {reason} | {' / '.join(cats)} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="列出测试里的跳过点（静态视图）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 而不是 Markdown 表")
    ap.add_argument("--all", action="store_true", help="连归档区（_archive）也列")
    args = ap.parse_args(argv)

    rows = collect(args.all)
    if args.json:
        payload = {
            "files": len(rows),
            "sites": sum(len(r["hits"]) for r in rows),
            "details": rows,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(as_table(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
