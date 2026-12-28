"""Project-level cross-language test path rules, language detection, and standard resolution."""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from workflow_loop.core.atomic_io import read_json_object
from workflow_loop.core.errors import WorkflowError
from workflow_loop.core.models import QualityGateSpec
from workflow_loop.core.path_guard import normalize_rel_path

SOURCE_CODE_EXTENSIONS: tuple[str, ...] = (
    "py",
    "ts",
    "tsx",
    "js",
    "jsx",
    "mjs",
    "cjs",
    "go",
    "rs",
    "cpp",
    "cc",
    "cxx",
    "c",
    "h",
    "hpp",
    "hh",
    "hxx",
    "qml",
    "java",
    "kt",
    "kts",
    "swift",
    "cs",
    "rb",
    "php",
)

ROLE_STATIC_STANDARDS: dict[str, tuple[str, ...]] = {
    "role.spec_challenger.audit": ("spec_templates", "writing_plain"),
    "role.doc_sync.update": ("writing_plain",),
}

_CODE_AND_PROMPT_ROLES = frozenset(
    {
        "role.implementer.build",
        "role.implementer.repair",
        "role.reviewer.audit",
    }
)

_DEFAULT_TEST_DIR_NAMES = frozenset({"tests", "test", "__tests__", "autotests"})

_DEFAULT_TEST_FILENAME_GLOBS: tuple[str, ...] = (
    "*_test.go",
    "*.test.js",
    "*.test.ts",
    "*.test.jsx",
    "*.test.tsx",
    "*.test.mjs",
    "*.test.cjs",
    "*.spec.js",
    "*.spec.ts",
    "*.spec.jsx",
    "*.spec.tsx",
    "*.spec.mjs",
    "*.spec.cjs",
    "tst_*.cpp",
    "tst_*.cc",
    "tst_*.cxx",
    "tst_*.c",
    "*_test.cpp",
    "*_test.cc",
    "*_test.cxx",
    "*_test.c",
    "*_tests.cpp",
    "*_tests.cc",
    "*_test.rs",
    "*Test.java",
    "*Tests.java",
    "*Test.kt",
    "*Tests.kt",
)

_PYTHON_TEST_FILENAME_GLOBS: tuple[str, ...] = ("test_*.py", "*_test.py")
_PYTHON_SOURCE_ROOTS = frozenset({"src"})

_PYTHON_MARKER_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "Pipfile",
    "uv.lock",
    "poetry.lock",
)

_SCAN_SKIP_DIRS = frozenset(
    {
        ".git",
        ".workflow_loop",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "build",
        "dist",
        "target",
        "out",
        ".next",
        ".gradle",
    }
)


@dataclass(frozen=True, slots=True)
class TestPathPolicy:
    """Custom project test directories and glob patterns parsed from `project.json`."""

    test_paths: tuple[str, ...] = ()
    test_globs: tuple[str, ...] = ()


def _clean_rel_path(raw_path: str) -> str:
    try:
        normalized = normalize_rel_path(raw_path)
    except WorkflowError:
        return ""
    if not PurePosixPath(normalized).parts:
        return ""
    return normalized


def _clean_rel_entries(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        cleaned for item in raw if isinstance(item, str) and (cleaned := _clean_rel_path(item))
    )


def _read_project_json_safe(project_root: Path) -> dict[str, object]:
    proj_path = project_root / ".workflow_loop/project.json"
    if not proj_path.is_file():
        return {}
    return read_json_object(proj_path)


def load_test_path_policy(project_root: Path) -> TestPathPolicy:
    """Load custom `test_paths` and `test_globs` from `.workflow_loop/project.json`."""
    data = _read_project_json_safe(project_root)
    return TestPathPolicy(
        test_paths=_clean_rel_entries(data.get("test_paths")),
        test_globs=_clean_rel_entries(data.get("test_globs")),
    )


def _matches_prefix(norm_path: str, prefixes: tuple[str, ...]) -> bool:
    for raw_prefix in prefixes:
        prefix = _clean_rel_path(raw_prefix)
        if not prefix:
            continue
        if norm_path == prefix or norm_path.startswith(f"{prefix}/"):
            return True
    return False


def _matches_glob(norm_path: str, globs: tuple[str, ...]) -> bool:
    posix = PurePosixPath(norm_path)
    for pattern in globs:
        pat = _clean_rel_path(pattern)
        if not pat:
            continue
        if fnmatch.fnmatchcase(norm_path, pat) or posix.match(pat):
            return True
        if "/**/" in pat and fnmatch.fnmatchcase(norm_path, pat.replace("/**/", "/")):
            return True
    return False


def _matches_default_test_filename(parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    filename = parts[-1]
    if any(fnmatch.fnmatchcase(filename, pat) for pat in _DEFAULT_TEST_FILENAME_GLOBS):
        return True
    if parts[0] in _PYTHON_SOURCE_ROOTS:
        return False
    return any(fnmatch.fnmatchcase(filename, pat) for pat in _PYTHON_TEST_FILENAME_GLOBS)


def is_test_path(
    rel_path: str,
    policy: TestPathPolicy | None = None,
    *,
    project_root: Path | None = None,
) -> bool:
    """Return True when rel_path is a cross-language or project-configured test file path."""
    norm = _clean_rel_path(rel_path)
    if not norm:
        return False
    effective = policy
    if effective is None:
        effective = (
            load_test_path_policy(project_root) if project_root is not None else TestPathPolicy()
        )
    if _matches_prefix(norm, effective.test_paths) or _matches_glob(norm, effective.test_globs):
        return True
    parts = PurePosixPath(norm).parts
    if not parts:
        return False
    if any(segment in _DEFAULT_TEST_DIR_NAMES for segment in parts[:-1]):
        return True
    return _matches_default_test_filename(parts)


def parse_quality_gates(raw: object) -> tuple[QualityGateSpec, ...]:
    """Validate and parse raw `quality_gates` config into immutable `QualityGateSpec` entries."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise WorkflowError("QUALITY_GATES_INVALID", "quality_gates 必须是 JSON 数组")
    specs: list[QualityGateSpec] = []
    seen_names: set[str] = set()
    for item in raw:
        spec = _validate_quality_gate_entry(item)
        if spec.name in seen_names:
            raise WorkflowError("QUALITY_GATES_INVALID", f"存在重复的质量门禁名称：{spec.name}")
        seen_names.add(spec.name)
        specs.append(spec)
    return tuple(specs)


def _validate_quality_gate_entry(item: object) -> QualityGateSpec:
    if not isinstance(item, dict):
        raise WorkflowError("QUALITY_GATES_INVALID", "每条质量门禁必须是包含 name 与 argv 的对象")
    raw_name = item.get("name")
    raw_argv = item.get("argv")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise WorkflowError("QUALITY_GATES_INVALID", "质量门禁必须提供非空字符串 name")
    if not isinstance(raw_argv, list) or not raw_argv:
        raise WorkflowError("QUALITY_GATES_INVALID", "质量门禁必须提供非空 argv 数组")
    name = raw_name.strip()
    argv: list[str] = []
    for tok in raw_argv:
        if not isinstance(tok, str) or not tok.strip():
            raise WorkflowError(
                "QUALITY_GATES_INVALID", f"质量门禁 {name} 的 argv 必须全为非空字符串"
            )
        argv.append(tok)
    return QualityGateSpec(name=name, argv=tuple(argv))


def load_quality_gates(project_root: Path) -> tuple[QualityGateSpec, ...]:
    """Read and strictly validate `quality_gates` from `.workflow_loop/project.json`."""
    data = _read_project_json_safe(project_root)
    return parse_quality_gates(data.get("quality_gates"))


def describe_test_dirs(project_root: Path) -> str:
    """Return readable existing or configured test directory hints for QA work orders."""
    policy = load_test_path_policy(project_root)
    dirs: list[str] = [f"{p}/" for p in policy.test_paths]
    for name in ("tests", "test", "__tests__", "autotests"):
        if (project_root / name).is_dir() and f"{name}/" not in dirs:
            dirs.append(f"{name}/")
    return ", ".join(dirs) if dirs else "tests/"


def _test_entry_uses_pytest(project_data: dict[str, object]) -> bool:
    raw_entry = project_data.get("test_entry")
    if not isinstance(raw_entry, dict):
        return False
    for argv in cast(dict[str, object], raw_entry).values():
        if not isinstance(argv, list):
            continue
        if any(_token_is_pytest(str(tok)) for tok in argv):
            return True
    return False


def _token_is_pytest(token: str) -> bool:
    leaf = token.strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    return leaf in {"pytest", "pytest.exe"}


def _contains_python_source(root: Path) -> bool:
    for _, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d
            for d in sorted(dirnames)
            if d not in _SCAN_SKIP_DIRS and not d.startswith("cmake-build-")
        ]
        if any(name.endswith(".py") for name in filenames):
            return True
    return False


def is_python_project(project_root: Path) -> bool:
    """Detect read-only whether a repository uses Python tooling or source files."""
    root = project_root.resolve()
    if any((root / marker).is_file() for marker in _PYTHON_MARKER_FILES):
        return True
    if _test_entry_uses_pytest(_read_project_json_safe(root)):
        return True
    return _contains_python_source(root)


def _touches_prompt_assets(paths: tuple[str, ...]) -> bool:
    for raw in paths:
        norm = _clean_rel_path(raw)
        if norm.startswith("prompts/") or "/prompts/" in norm:
            return True
    return False


def resolve_role_standards(
    prompt_id: str,
    project_root: Path,
    *,
    slice_files: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Resolve built-in standards to inject based on role, project language, and slice files."""
    if prompt_id in ROLE_STATIC_STANDARDS:
        return ROLE_STATIC_STANDARDS[prompt_id]
    if prompt_id == "role.qa.write_tests":
        return (
            ("code_general", "code_python")
            if is_python_project(project_root)
            else ("code_general",)
        )
    if prompt_id not in _CODE_AND_PROMPT_ROLES:
        return ()
    standards: list[str] = ["code_general"]
    has_py_slice = any(_clean_rel_path(path).endswith(".py") for path in slice_files)
    if is_python_project(project_root) or has_py_slice:
        standards.append("code_python")
    if _touches_prompt_assets(slice_files):
        standards.append("prompt_engineering")
    return tuple(standards)
