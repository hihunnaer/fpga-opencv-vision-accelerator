"""Keep README links and the independent RTL file sets usable in an exported tree."""
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_rtl  # noqa: E402


@pytest.mark.parametrize("name", check_rtl.CORES)
def test_core_is_self_contained(name):
    directory = ROOT / "cores" / name
    for rel in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "Makefile"):
        assert (directory / rel).is_file(), f"{name} is missing {rel}"
    for top, extra, globs in check_rtl.targets(name):
        sources = check_rtl.sources(directory, globs)
        module = re.compile(r"^\s*module\s+" + re.escape(top) + r"\b", re.M)
        definitions = [f for f in sources if module.search((directory / f).read_text())]
        assert len(definitions) == 1, (top, definitions)
        for arg in extra:
            if arg.endswith(".vlt"):
                assert (directory / arg).is_file()


def test_catalog_and_docs():
    index = (ROOT / "README.md").read_text()
    chinese = (ROOT / "README.zh-TW.md").read_text()
    for name in check_rtl.CORES:
        assert f"(cores/{name}/" in index and f"(cores/{name}/" in chinese
    for doc in [*ROOT.glob("README*.md"), *ROOT.glob("cores/*/README*.md"),
                ROOT / "integration/README.md", ROOT / "THIRD_PARTY_NOTICES.md",
                *ROOT.glob("docs/*.md"), *ROOT.glob("pipelines/*/README.md"),
                *(ROOT / d / "README.md" for d in ("common", "sdk", "boards", "drivers"))]:
        for link in re.findall(r"\]\(([^\s)]+)", doc.read_text()):
            if link.startswith(("#", "https://", "http://", "mailto:")):
                continue
            target = unquote(link.partition("#")[0])
            assert (doc.parent / target).exists(), f"{doc.name}: {link}"


def test_unknown_core_does_not_start_a_build():
    result = subprocess.run([sys.executable, ROOT / "scripts/check_rtl.py", "unknown"],
                            capture_output=True, text=True)
    assert result.returncode == 2 and "unknown core" in result.stderr
