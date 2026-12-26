"""Loguru remplace « {} », pas « %s » : un message au mauvais format perd ses valeurs."""

import ast
import re
from pathlib import Path

SRC = Path(__file__).parents[2] / "src"
_PERCENT = re.compile(r"%[-0-9.]*[sdrf]")


def _percent_calls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "loguru"
        for alias in node.names
    }
    return [
        f"{path.relative_to(SRC)}:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in names
        and len(node.args) > 1
        and isinstance(node.args[0], ast.Constant)
        and _PERCENT.search(str(node.args[0].value))
    ]


def test_aucun_message_loguru_au_format_pourcent():
    assert [call for p in SRC.rglob("*.py") for call in _percent_calls(p)] == []
