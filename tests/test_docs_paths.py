"""The files that guide contributors and coding agents must not send them to files that are gone."""

import re
from pathlib import Path

FOLDERS = "app|docs|evals|installer|netops_suite|qa|release-notes|scripts|tests"


def test_paths_named_in_the_developer_documents_exist():
    documents = [path for path in map(Path, ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md")) if path.is_file()]
    documents += sorted(Path(".claude").rglob("*.md"))
    missing = [
        f"{document}: {path}"
        for document in documents
        for span in re.findall(r"`([^`\n]+)`", document.read_text(encoding="utf-8"))
        for path in re.findall(rf"(?:{FOLDERS})/[\w./-]*\w", span)
        if "path/to" not in path and "X.Y.Z" not in path and not Path(path).exists()
    ]
    assert missing == []
