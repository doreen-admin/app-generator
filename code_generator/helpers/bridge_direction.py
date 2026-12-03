"""
bridge_direction.py — `x-bridge` (FK-on-parent bridge) helpers.

An `x-bridge` child has no screens or routes of its own and no organization:
it is shown and written as part of each parent listed in `x-bridge.parents`,
like a comment or an attachment (docs/knowledge/schema-yaml-configuration.md
§7.6). The data model is

    parent.<bridge>_id (required, @unique) -> <bridge> row -> many child rows

The `<bridge>` definition carries one array property whose items are the child
(the same shape as `commentable.comments`); that property name is how the
parent reads and writes the children through the bridge relation.

Declaration (on the child entity):

    x-bridge:
      name: memoable
      parents: [sx_order, sx_split]
"""


def _array_props_to(defn: dict, child: str) -> list[str]:
    props = defn.get('properties')
    if props is None:
        for item in defn.get('allOf', []) or []:
            if isinstance(item, dict) and 'properties' in item:
                props = item['properties']
                break
    return [
        name for name, prop in (props or {}).items()
        if isinstance(prop, dict) and prop.get('type') == 'array'
        and ((prop.get('items') or {}).get('$ref') or '').split('/')[-1] == child
    ]


def get_bridge(entity_def: dict) -> dict | None:
    """Parse `x-bridge` on a child entity definition.

    Returns {'name', 'fk', 'parents'} or None when the definition declares no
    object-form `x-bridge` (validate.py rejects every other form)."""
    x_bridge = entity_def.get('x-bridge') if isinstance(entity_def, dict) else None
    if not isinstance(x_bridge, dict) or not x_bridge.get('name'):
        return None
    parents = [p for p in (x_bridge.get('parents') or []) if isinstance(p, str) and p]
    return {
        'name': x_bridge['name'],
        'fk': f"{x_bridge['name']}_id",
        'parents': parents,
    }


def iter_bridges(schema: dict):
    """Yield (child_name, bridge) for every entity declaring `x-bridge`.

    The declaration sits on the raw definition (`__<child>`) when the child
    also has a view, and on the bare definition when it has none (the usual
    case: an x-bridge child has no x-generate)."""
    seen: set[str] = set()
    for key, defn in (schema.get('definitions') or {}).items():
        bridge = get_bridge(defn)
        if not bridge:
            continue
        child = key[2:] if key.startswith('__') else key
        if child in seen:
            continue
        seen.add(child)
        yield child, bridge


def bridge_names(schema: dict) -> set[str]:
    """Names of the bridge models declared by `x-bridge`."""
    return {b['name'] for _, b in iter_bridges(schema)}


def _bridge_child_prop(bridge_name: str, child: str, schema: dict) -> tuple[str, dict] | None:
    defs = schema.get('definitions') or {}
    for key in (f'__{bridge_name}', bridge_name):
        defn = defs.get(key) or {}
        found = _array_props_to(defn, child)
        if found:
            props = defn.get('properties')
            if props is None:
                props = next((i['properties'] for i in defn.get('allOf', []) or []
                              if isinstance(i, dict) and 'properties' in i), {})
            return found[0], props[found[0]]
    return None


def bridge_child_property(bridge_name: str, child: str, schema: dict) -> str | None:
    """The array property of the `<bridge>` definition that holds the child, or
    None when the definition is missing or names no such property."""
    found = _bridge_child_prop(bridge_name, child, schema)
    return found[0] if found else None


def collect_parent_bridge_fk_props(model: str, schema: dict) -> dict:
    """Synthetic `<bridge>_id` FK properties to inject into a parent entity.

    The injected FK is a `one-to-one_bridge` relation, so the existing machinery
    creates the bridge row with the parent, includes it in the parent getter,
    and deletes it with the parent (the child rows go with it by cascade)."""
    injected: dict = {}
    for _child, bridge in iter_bridges(schema):
        if model not in bridge['parents']:
            continue
        injected[bridge['fk']] = {
            'type': 'string',
            'pattern': '^c[a-z0-9]{24,}$',
            'x-relationship': {
                'type': 'one-to-one_bridge',
                'target': bridge['name'],
            },
        }
    return injected


def collect_parent_bridge_children(model: str, schema: dict) -> list[dict]:
    """Child entries (generate_types._extract_children shape) for every
    `x-bridge` child that lists `model` as a parent.

    `property_name` is the bridge's array property, so the parent's form,
    types, REST body and service parameters use the same key the parent reads
    through `<bridge>.<property_name>`. `parent_fk` names the child's bridge
    column, so the grid and the nested write treat it as the parent link.
    `bridge_via` tells the Prisma read/write paths to go through the bridge
    relation instead of a relation on the parent model."""
    out: list[dict] = []
    for child, bridge in iter_bridges(schema):
        if model not in bridge['parents']:
            continue
        found = _bridge_child_prop(bridge['name'], child, schema)
        if not found:
            # validate.py reports this; skip rather than emit a broken path.
            continue
        prop, prop_def = found
        out.append({
            'name': child,
            'property_name': prop,
            'output_type': None,
            'file_type': None,
            'relationship': None,
            'parent_fk': [bridge['fk']],
            'bridge_via': {
                'name': bridge['name'],
                'fk': bridge['fk'],
                'relation': bridge['name'],
            },
            # `x-custom-component` on the bridge's array property replaces the
            # generated grid on every parent, as on a parent's own child array.
            **({'custom_component': prop_def['x-custom-component']} if prop_def.get('x-custom-component') else {}),
        })
    return out
