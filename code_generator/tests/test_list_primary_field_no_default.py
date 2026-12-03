"""
Shared list components no longer default `primaryField` to 'name' (Issue #837).

A list component receives the primary column the entity declares, never an
implicit 'name' column.
"""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / 'code_generator'))


def test_shared_list_components_have_no_name_default():
    for name in ('DataGridClient', 'CardListClient'):
        src = (REPO_ROOT / 'components' / '_standard' / f'{name}.tsx').read_text()
        assert "primaryField = 'name'" not in src, name
