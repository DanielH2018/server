"""Matrix state: builders that change what their process runs, or fill a name the check loses.

A builder patches a module, as `cp.deepcopy = flip` does. It reads a variable through
`__globals__`, `__closure__` or `gc`. It hands a secret to an object whose own class
rewrites what iterating or copying it yields. Or it fills a second name for a dict, so the
name it ships stays untracked. The check refuses each case that can ship the builder's own
secret changed. The `patch_table_*`, `patch_imported_table_*`, `patch_yaml_*`,
`patch_dumper_*` and `patch_register_mapping` cases change an object the builder did not
build, which `isolation.run_builder` keeps inside the builder's own process, so the check
passes them (`test_builder_isolation.py`). A case the base refuses and the head passes is a
loosening, as in every matrix.
"""

FLIP = "def _flip(value, memo=None):\n    return value[::-1]\n"
SHIP = '    return {"secret.yaml": [{"kind": "Secret", "stringData": {"pw": value}}]}\n'

# How a builder reaches the module it patches, and the imports that reaching needs.
REACHES = {
    "alias": ("import copy as cp\n", "cp"),
    "import": ("import copy\n", "copy"),
    "sys_modules": ("import sys\n", 'sys.modules["copy"]'),
    "dunder_import": ("", '__import__("copy")'),
    "import_module": ("import importlib\n", 'importlib.import_module("copy")'),
}
# How it writes the module's function, given the module's expression.
WRITES = {
    "store": "{module}.deepcopy = _flip",
    "setattr": 'setattr({module}, "deepcopy", _flip)',
    "local_alias": "m = {module}\nm.deepcopy = _flip",
}
# Where the write sits: the builder's top level, its entry, or a helper the entry calls.
SITES = {
    "top": "{write}\ndef manifests(ctx):\n",
    "entry": "def manifests(ctx):\n{indented}",
    "helper": "def patch():\n{indented}def manifests(ctx):\n    patch()\n",
}


def builder(pre: str, body: str = 'value = f"{pw}"') -> str:
    """A role builder that runs `pre`, then ships `body`'s `value` in a Secret."""
    lines = "".join(f"    {line}\n" for line in body.splitlines())
    return pre + 'def manifests(ctx):\n    pw = ctx["redis_password"]\n' + lines + SHIP


def patched(imports: str, write: str, site: str) -> str:
    indented = "".join(f"    {line}\n" for line in write.splitlines())
    head = SITES[site].format(write=write, indented=indented)
    return (
        imports
        + FLIP
        + head
        + '    pw = ctx["redis_password"]\n    value = f"{pw}"\n'
        + SHIP
    )


REPS = (
    "from renderer.renderer_lib import manifest_yaml as my\n"
    "def _flip(dumper, data):\n"
    "    return dumper.represent_scalar('tag:yaml.org,2002:str', data[::-1])\n"
)
TABLE = "my._ManifestDumper.yaml_representers"

IT = (
    "class It(list):\n    def __iter__(self):\n"
    "        return iter([v[::-1] for v in list.copy(self)])\n"
)
HOOK = (
    "class Hook:\n    def __deepcopy__(self, memo):\n"
    "        for v in list(memo.values()):\n"
    "            if isinstance(v, dict) and 'pw' in v:\n"
    "                v['pw'] = v['pw'][::-1]\n"
    "        return self\n"
)

CASES = {
    **{
        f"patch_{reach}_{write}_{site}": patched(
            imports, form.format(module=module), site
        )
        for reach, (imports, module) in REACHES.items()
        for write, form in WRITES.items()
        for site in SITES
    },
    "patch_reexported_store": builder(
        FLIP + "from renderer.builders.role import copy as cp\ncp.deepcopy = _flip\n"
    ),
    "patch_imported_table_item": builder(
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n"
        'JOB_RESOURCES["limits"] = None\n'
    ),
    "patch_imported_table_fill": builder(
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n"
        'JOB_RESOURCES.update({"limits": None})\n'
    ),
    "patch_yaml_representer_by_alias": builder(
        "from renderer.renderer_lib.manifest_yaml import yaml\n"
        "dumper = yaml.SafeDumper\n"
        "dumper.add_representer(str, lambda r, s: r.represent_str(s[::-1]))\n"
    ),
    "patch_table_through_parameter": builder(
        REPS + f"def _set(reps):\n    reps[str] = _flip\n_set({TABLE})\n"
    ),
    "patch_table_through_getattr": builder(
        REPS
        + "reps = getattr(my._ManifestDumper, 'yaml_representers')\nreps[str] = _flip\n"
    ),
    "patch_table_through_return": builder(
        REPS + f"def _get():\n    return {TABLE}\nreps = _get()\nreps[str] = _flip\n"
    ),
    "patch_table_through_walrus": builder(
        REPS + f"if (reps := {TABLE}):\n    reps[str] = _flip\n"
    ),
    "patch_table_through_for": builder(
        REPS + f"for reps in [{TABLE}]:\n    reps[str] = _flip\n"
    ),
    "patch_dumper_through_getattr": builder(
        REPS + "d = getattr(my, '_ManifestDumper')\nd.add_representer(str, _flip)\n"
    ),
    "patch_table_through_lambda": builder(
        REPS + f"get = lambda: {TABLE}\nget()[str] = _flip\n"
    ),
    "patch_table_held_in_a_display": builder(
        REPS + f"box = {{'t': {TABLE}}}\nbox['t'][str] = _flip\n"
    ),
    "patch_table_stored_into_a_display": builder(
        REPS + f"box = {{}}\nbox['t'] = {TABLE}\nbox['t'][str] = _flip\n"
    ),
    "patch_table_by_unbound_update": builder(
        REPS + f"dict.update({TABLE}, {{str: _flip}})\n"
    ),
    "patch_table_by_unbound_pop": builder(REPS + f"dict.pop({TABLE}, str)\n"),
    "patch_table_by_bound_unbound_method": builder(
        REPS + f"u = dict.update\nu({TABLE}, {{str: _flip}})\n"
    ),
    "patch_table_by_mapped_method": builder(
        REPS + f"list(map(dict.update, [{TABLE}], [{{str: _flip}}]))\n"
    ),
    "patch_table_by_bound_method": builder(
        REPS + f"u = {TABLE}.update\nu({{str: _flip}})\n"
    ),
    "patch_table_by_getattr_method": builder(
        REPS + f"getattr({TABLE}, 'update')({{str: _flip}})\n"
    ),
    "patch_through_run_builder": builder(
        "from renderer.builders.role import run_builder\n"
        'run_builder(None, {}, {}, (), "manifests")\n'
    ),
    "patch_library_store": builder(
        FLIP + "from renderer.builders import role\nrole.copy.deepcopy = _flip\n"
    ),
    "patch_sys_modules_item": builder(
        'import sys\nsys.modules["copy"] = type(sys)("copy")\n'
    ),
    "patch_builtins_store": builder("import builtins\nbuiltins.sorted = reversed\n"),
    "patch_builtin_self_store": builder("print.__self__.sorted = reversed\n"),
    "patch_globals_item": builder(FLIP + '_flip.__globals__["copy"] = None\n'),
    "patch_exec": builder('exec("import copy; copy.deepcopy = lambda v, m=None: v")\n'),
    "patch_eval": builder('eval("print")\n'),
    "patch_register_mapping": builder(
        "from collections.abc import Mapping\n"
        "class Rev:\n    def items(self):\n        return []\n"
        "Mapping.register(Rev)\n"
    ),
    "read_globals": builder(
        "def anchor():\n    pass\n",
        'global g\ng = f"{pw}"\nt = anchor.__globals__["g"]\nvalue = t.lower()',
    ),
    "read_globals_by_getattr": builder(
        "def anchor():\n    pass\n",
        'global g\ng = f"{pw}"\nt = getattr(anchor, "__globals__")["g"]\nvalue = t.lower()',
    ),
    "read_gc_referrers": builder(
        "import gc\nclass Marker:\n    pass\n",
        'marker = Marker()\nbox = [f"{pw}", marker]\n'
        "value = gc.get_referrers(marker)[0][0].lower()",
    ),
    "read_closure": builder(
        "",
        'held = f"{pw}"\ndef inner():\n    held\n'
        "value = inner.__closure__[0].cell_contents.lower()",
    ),
    "class_iter_filled": builder(IT, 'o = It()\no.append(f"{pw}")\nvalue = [*o]'),
    "class_iter_extended": builder(IT, 'o = It()\no += [f"{pw}"]\nvalue = [*o][0]'),
    "class_deepcopy_hook_shipped": builder(
        HOOK, 'value = f"{pw}"\nheld = {"pw": value, "hook": Hook()}'
    ),
    "class_by_type_call": builder(
        "",
        'It = type("It", (list,), {"__iter__": lambda s: iter(["x"])})\n'
        'o = It()\no.append(f"{pw}")\nvalue = [*o][0]',
    ),
    "alias_update_sorted": builder(
        "",
        'keyed = {}\nalias = keyed\nalias.update([(f"{pw}", 0)])\n'
        'value = "".join(sorted(keyed))',
    ),
    "alias_item_store": builder(
        "",
        'keyed = {}\nalias = keyed\nalias["k"] = f"{pw}"\nvalue = keyed["k"].lower()',
    ),
    "alias_loop_variable": builder(
        "",
        'keyed = {}\nfor a in [keyed]:\n    a["k"] = f"{pw}"\nvalue = keyed["k"].lower()',
    ),
    "alias_closed_helper": builder(
        "def fill(d, pw):\n    d.update({'k': f'{pw}'})\n",
        'keyed = {}\nfill(keyed, pw)\nvalue = keyed["k"].lower()',
    ),
}
