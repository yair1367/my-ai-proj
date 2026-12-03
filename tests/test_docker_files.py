"""The Docker image must contain every local module the server imports at runtime (Docker itself is not run here)."""
import ast
import fnmatch
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY_FILES = ["rag_core.py", "resources.py", "mongodb_rag.py", "config.py"]
ENTRY_DIRS = ["server", "tools"]


def _copied() -> set[str]:
    """Source paths named by the app stage's `COPY <src>... <dest>` lines (not `--from=` copies)."""
    copied = set()
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[0] == "COPY" and not parts[1].startswith("--from"):
            copied.update(p.rstrip("/") for p in parts[1:-1])
    return copied


def _ignored(path: str) -> bool:
    patterns = [l.strip() for l in (ROOT / ".dockerignore").read_text().splitlines() if l.strip() and not l.startswith("#")]
    return any(fnmatch.fnmatch(path, p.rstrip("/")) for p in patterns)


def _local_top_level_imports() -> set[str]:
    """Top-level names imported (anywhere, including inside functions) by the runtime code that are our own modules."""
    files = [ROOT / f for f in ENTRY_FILES]
    for d in ENTRY_DIRS:
        files += sorted((ROOT / d).rglob("*.py"))
    found = set()
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for n in names:
                if (ROOT / f"{n}.py").exists():
                    found.add(f"{n}.py")
                elif (ROOT / n / "__init__.py").exists():
                    found.add(n)
    return found


def test_every_imported_local_module_is_copied_and_not_ignored():
    copied = _copied()
    needed = _local_top_level_imports() | set(ENTRY_FILES) | set(ENTRY_DIRS)
    for item in sorted(needed):
        assert item in copied, f"{item} is imported by the app but the Dockerfile does not COPY it"
        assert not _ignored(item), f"{item} is copied but .dockerignore excludes it"


def test_dependency_files_are_copied_and_not_ignored():
    for item in ("pyproject.toml", "uv.lock"):
        assert item in _copied() and not _ignored(item)


def test_dockerfile_has_no_volume_instruction_and_bakes_the_model():
    text = (ROOT / "Dockerfile").read_text()
    assert not re.search(r"^\s*VOLUME\b", text, re.M), "Railway does not support the VOLUME instruction"
    assert "fastembed" in text and "FASTEMBED_CACHE_DIR" in text


def test_railway_config_points_at_the_dockerfile_and_health_endpoint():
    text = (ROOT / "railway.toml").read_text()
    assert 'dockerfilePath = "Dockerfile"' in text and 'healthcheckPath = "/api/health"' in text
