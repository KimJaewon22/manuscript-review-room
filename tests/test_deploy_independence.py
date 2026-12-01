"""Deployment independence: only the media_paper_review folder ships, so the
package must not reach outside it (no absolute or parent paths, no office
hive, no sibling project, no undeclared third-party import)."""

import ast
import importlib.util
import re
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "media_review"
SHIPPED = sorted(PACKAGE.rglob("*.py")) + [ROOT / "실행.bat", ROOT / "pyproject.toml"]
# Declared in requirements.txt.
THIRD_PARTY = {"opendataloader_pdf", "pypdf"}
FORBIDDEN = [
    (re.compile(r"\b[A-Za-z]:[\\/]"), "absolute Windows path"),
    (re.compile(r"(?<![\w.])/(?:Users|home|mnt|tmp|var|opt)/"), "absolute POSIX path"),
    (re.compile(r"\bhive\b|\bmunder|\bside_project\b|\bmpr-v2|MD_BROKER|AGENT_DIR|HIVE_ROOT", re.I),
     "office hive / workspace reference"),
    (re.compile(r"parents\[(?:[2-9]|\d{2,})\]"), "path above the project folder"),
    (re.compile(r"""["']\.\.[\\/]|Path\(\s*["']\.\.["']\s*\)"""), "parent-relative path"),
]


def _code_only(path: Path) -> str:
    """Source without comments and docstrings (they may name other projects
    in prose, e.g. the AgentReview reference design)."""
    text = path.read_text(encoding="utf-8")
    if path.suffix != ".py":
        return text
    tree = ast.parse(text)
    lines = text.splitlines()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and \
                isinstance(getattr(body[0], "value", None), ast.Constant) and \
                isinstance(body[0].value.value, str):
            for index in range(body[0].lineno - 1, body[0].end_lineno):
                lines[index] = ""
    return "\n".join(re.sub(r"#.*$", "", line) for line in lines)


def test_shipped_files_reference_nothing_outside_the_folder():
    problems = []
    for path in SHIPPED:
        code = _code_only(path)
        for pattern, label in FORBIDDEN:
            for match in pattern.finditer(code):
                problems.append("%s: %s (%r)" % (path.relative_to(ROOT), label, match.group(0)))
    assert not problems, "\n".join(problems)


def _is_stdlib(name: str) -> bool:
    if name in sys.builtin_module_names:
        return True
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.origin or spec.origin in {"built-in", "frozen"}:
        return spec is not None
    stdlib = Path(sysconfig.get_paths()["stdlib"]).resolve()
    origin = Path(spec.origin).resolve()
    # Windows puts standard native modules such as unicodedata alongside Lib.
    if sys.platform == "win32" and origin.suffix == ".pyd":
        if origin.parent == Path(sys.base_exec_prefix).resolve() / "DLLs":
            return True
    return stdlib in origin.parents and "site-packages" not in origin.parts


def test_imports_are_package_stdlib_or_declared():
    unknown = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                if top != "media_review" and top not in THIRD_PARTY and not _is_stdlib(top):
                    unknown.add("%s: %s" % (path.relative_to(ROOT), top))
    assert not unknown, "\n".join(sorted(unknown))


def test_default_data_paths_stay_inside_the_folder():
    from media_review.config import ReviewConfig
    config = ReviewConfig()
    for path in (config.output_root, config.library_root, config.journal_catalog):
        assert ROOT in Path(path).resolve().parents
