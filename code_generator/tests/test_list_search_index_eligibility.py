"""Issue #901: a list sorts and filters only by a column with an index of its
own, or an enum / boolean column (searched under a statement timeout).

Covers the Prisma index facts (schema_deriver.PrismaModel.indexed_columns),
the eligibility rule (build_context._searchable_columns) and what the
generated getters_internal.ts carries for it, end to end on a small schema.
"""
from pathlib import Path

import pytest

import build_context
from build_context import _searchable_columns, set_prisma_models
from schema_deriver import parse_prisma_schema

_PRISMA = """
enum Stage {
  draft
  done
}

model ticket {
  id          String   @id @default(cuid())
  code        String   @unique
  title       String
  summary     String
  stage       Stage
  is_open     Boolean
  priority    Int
  region      String
  city        String
  body        String
  created_at  DateTime @default(now()) @db.Timestamptz(0)
  updated_at  DateTime @updatedAt @db.Timestamptz(0)
  creator_id  String

  @@unique([region, city])
  @@index([title])
  @@index([creator_id, created_at])
  @@index([body(ops: raw("gin_trgm_ops"))], type: Gin)
}
"""


@pytest.fixture
def ticket_model(tmp_path: Path):
    path = tmp_path / 'schema.prisma'
    path.write_text(_PRISMA)
    return parse_prisma_schema(path)['ticket']


@pytest.fixture
def registered(ticket_model):
    set_prisma_models({'ticket': ticket_model})
    yield
    set_prisma_models({})


def test_indexed_columns_are_id_unique_and_leftmost_btree_index_columns(ticket_model):
    assert ticket_model.indexed_columns() == {'id', 'code', 'region', 'title', 'creator_id'}


def test_a_trailing_composite_column_and_a_gin_index_do_not_count(ticket_model):
    cols = ticket_model.indexed_columns()
    assert 'created_at' not in cols  # second entry of @@index([creator_id, created_at])
    assert 'city' not in cols        # second entry of @@unique([region, city])
    assert 'body' not in cols        # a Gin index serves no equality / ORDER BY


_PROPS = {
    'code': {'type': 'string'},
    'title': {'type': 'string'},
    'summary': {'type': 'string'},
    'stage': {'type': 'string', '_prisma_native_enum_type': 'Stage'},
    'is_open': {'type': 'boolean'},
    'priority': {'type': 'integer'},
    'body': {'type': 'string'},
}


def test_only_indexed_columns_and_enum_boolean_columns_stay_searchable(registered):
    columns = list(_PROPS) + ['id', 'created_at', 'updated_at', 'creator_id']
    assert _searchable_columns('ticket', columns, _PROPS) == [
        'code', 'title', 'stage', 'is_open', 'id', 'creator_id',
    ]


def test_nothing_is_narrowed_without_a_registered_prisma_model():
    set_prisma_models({})
    assert _searchable_columns('ticket', ['summary', 'priority'], _PROPS) == ['summary', 'priority']


def test_unindexed_enum_boolean_columns_are_reported_for_the_statement_timeout(registered):
    indexed = build_context._prisma_indexed_columns('ticket')
    searchable = _searchable_columns('ticket', list(_PROPS), _PROPS)
    assert [c for c in searchable if c not in indexed] == ['stage', 'is_open']


# ---------------------------------------------------------------------------
# End to end: the default schema through the real pipeline
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope='module')
def generated_default(tmp_path_factory):
    import shutil
    from build_user_schema import build_user_schema
    from generate import generate

    out = tmp_path_factory.mktemp('default')
    (out / 'prisma').mkdir()
    shutil.copy(REPO_ROOT / 'prisma' / 'schema.prisma', out / 'prisma' / 'schema.prisma')
    intermediate = out / 'generated_json_schema.yaml'
    build_user_schema(REPO_ROOT / 'code_generator' / 'json_schema.yaml', out / 'prisma' / 'schema.prisma', intermediate)
    generate(str(intermediate), str(out))
    return out


def _allow_list(text: str, name: str) -> list[str]:
    line = next(l for l in text.splitlines() if l.startswith(f'const {name} = new Set<string>(['))
    inner = line.split('([', 1)[1].rsplit('])', 1)[0]
    return [c.strip().strip("'") for c in inner.split(',') if c.strip()]


def test_default_schema_allow_list_holds_only_indexed_or_exempt_columns(generated_default):
    models = parse_prisma_schema(generated_default / 'prisma' / 'schema.prisma')
    getters = (generated_default / 'lib' / 'role' / 'getters_internal.ts').read_text()
    allowed = _allow_list(getters, 'FILTERABLE_FIELDS')
    assert allowed == _allow_list(getters, 'SORTABLE_FIELDS')
    indexed = models['role'].indexed_columns()
    assert 'name' in allowed and 'id' in allowed
    assert all(c in indexed for c in allowed), allowed


def test_page_query_takes_the_timed_path_only_where_an_unindexed_exempt_column_exists(generated_default):
    for getters in sorted((generated_default / 'lib').glob('*/getters_internal.ts')):
        text = getters.read_text()
        if 'const UNINDEXED_SEARCH_FIELDS' in text:
            assert 'searchesUnindexed(opts, UNINDEXED_SEARCH_FIELDS)' in text
            assert "from '@/lib/_list_query_timeout'" in text
        else:
            assert '_list_query_timeout' not in text
