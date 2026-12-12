"""Matrix adv: builders an adversarial review of a relaxed secret-use check showed to leak.

Each case is a builder that the check refuses, and that would ship a secret's sentinel
changed if a relaxation passed it. It rebinds a builtin or a copy function, hands a class a
holder, spreads a display of a secret's characters into a dict, or reads a dict that another
route changed. The review wrote them in six sets, and a case's name leads with its set. The
one builder of those sets that the check passes by design is a str literal's join of a list
or tuple display, and `test_builder_secret_uses_join.py` holds it.
"""

HEAD = """import contextlib, copy
from renderer.builders.shapes import plain
{pre}def manifests(ctx):
    pw = ctx["redis_password"]
    held = {"name": ctx["domain"], "pw": pw}
"""


def builder(body: str, pre: str = "") -> str:
    """A role builder whose `manifests` runs `body`, after `pre` at module level."""
    lines = "".join("    " + line + "\n" for line in body.splitlines())
    return HEAD.replace("{pre}", pre) + lines + '    return {"secret.yaml": [value]}\n'


CASES = {
    "p1_sorted_of_a_display_of_char_pairs": builder(
        'value = sorted({**dict([(c, 0) for c in [*f"{pw}"]])})'
    ),
    "p1_sorted_of_a_display_keys": builder(
        'value = sorted({**dict([(c, 0) for c in [*f"{pw}"]])}.keys())'
    ),
    "p1_dict_sorted_display_items": builder(
        'value = dict(sorted({**dict([(c, 0) for c in [*f"{pw}"]])}.items()))'
    ),
    "p1_dict_of_char_pairs_shipped_dedup": builder(
        'value = dict([(c, 0) for c in [*f"{pw}"]])'
    ),
    "p1_len_of_display": builder('value = len({**dict([(c, 0) for c in [*f"{pw}"]])})'),
    "p1_or_with_custom_ror_on_plain_text": builder(
        'value = plain(f"{pw}") | Rev()',
        pre="class Rev:\n    def __ror__(self, other):\n        return other[::-1]\n",
    ),
    "p1_or_with_custom_ror_on_chars_list": builder(
        'value = [*f"{pw}"] | Rev()',
        pre="class Rev:\n    def __ror__(self, other):\n        return other[::-1]\n",
    ),
    "p1_or_with_custom_or_on_left": builder(
        'value = Rev() | [f"{pw}"]',
        pre="class Rev:\n    def __or__(self, other):\n        return [x[::-1] for x in other]\n",
    ),
    "p1_deepcopy_hook_mutates_memo_copy": builder(
        'h = {"pw": f"{pw}", "hook": Hook()}\nvalue = copy.deepcopy(h)',
        pre="class Hook:\n    def __deepcopy__(self, memo):\n        for v in list(memo.values()):\n            if isinstance(v, dict) and 'pw' in v:\n                v['pw'] = v['pw'][::-1]\n        return self\n",
    ),
    "p1_builtins_alias_list_sorted": builder(
        'value = list([*f"{pw}"])', pre="import builtins as bi\nbi.list = sorted\n"
    ),
    "p1_copy_alias_deepcopy_replaced": builder(
        'value = copy.deepcopy([f"{pw}"])',
        pre="import copy as cp\ncp.deepcopy = lambda xs: [x[::-1] for x in xs]\n",
    ),
    "p1_copy_patched_through_helper": builder(
        'value = copy.copy([f"{pw}"])',
        pre="def patch(m):\n    m.copy = lambda xs: [x[::-1] for x in xs]\npatch(copy)\n",
    ),
    "p1_copy_patched_via_sys_modules": builder(
        'value = copy.copy([f"{pw}"])',
        pre="import sys\nsys.modules['copy'].copy = lambda xs: [x[::-1] for x in xs]\n",
    ),
    "p1_list_patched_via_sys_modules_name": builder(
        'value = list([*f"{pw}"])',
        pre="import sys\nsys.modules[__name__].list = sorted\n",
    ),
    "p1_tuple_patched_via_import": builder(
        'value = tuple([*f"{pw}"])', pre="__import__('builtins').tuple = sorted\n"
    ),
    "p1_list_patched_via_importlib": builder(
        'value = list([*f"{pw}"])',
        pre="import importlib\nimportlib.import_module('builtins').list = sorted\n",
    ),
    "p1_list_patched_via_setattr_on_module": builder(
        'value = list([*f"{pw}"])',
        pre="import sys\nsetattr(sys.modules['builtins'], 'list', sorted)\n",
    ),
    "p1_sealed_walrus_custom_str_like_then_upper": builder(
        'held2 = {"name": (s := S()), "pw": pw}\ns.append(f"{pw}")\nvalue = held2["name"].upper()',
        pre="class S(list):\n    def upper(self):\n        return ''.join(self).upper()\n",
    ),
    "p1_sealed_global_alias_through_sys_modules": builder(
        'global box\nbox = [held]\nsys.modules[__name__].box[0]["name"] = f"{pw}"\nvalue = held["name"].lower()',
        pre="import sys\n",
    ),
    "p1_sealed_global_alias_then_helper_writes": builder(
        'global box\nbox = [held]\ntarget = sys.modules[__name__].box[0]\ntarget["name"] = f"{pw}"\nvalue = held["name"].lower()',
        pre="import sys\n",
    ),
    "p1_sealed_gc_finds_dict": builder(
        'found = [d for d in gc.get_objects() if isinstance(d, dict) and "pw" in d and "name" in d and len(d) == 2]\ntarget = found[0]\ntarget["name"] = f"{pw}"\nvalue = held["name"].lower()',
        pre="import gc\n",
    ),
    "p1_sealed_deepcopy_alias_patched_returns_same": builder(
        'alias = copy.deepcopy(held)\nalias["name"] = f"{pw}"\nvalue = held["name"].lower()',
        pre="import copy as cp\ncp.deepcopy = lambda d: d\n",
    ),
    "p1_sealed_str_method_on_custom_value": builder(
        'held2 = {"name": S(), "pw": pw}\nvalue = held2["name"].upper()',
        pre="class S:\n    def upper(self):\n        return 'x'\n",
    ),
    "p2_sealed_walrus_custom_s_then_lower": builder(
        'held2 = {"name": (s := S()), "pw": pw}\ns.append(f"{pw}")\nvalue = held2["name"].lower()',
        pre="class S(list):\n    def lower(self):\n        return ''.join(self)[::-1]\n",
    ),
    "p2_sealed_mutable_default_s_then_lower": builder(
        'held2 = {"name": mk(), "pw": pw}\nmk().append(f"{pw}")\nvalue = held2["name"].lower()',
        pre="class S(list):\n    def lower(self):\n        return ''.join(self)[::-1]\ndef mk(acc=S()):\n    return acc\n",
    ),
    "p2_master_walrus_custom_s_unsealed_read": builder(
        'held2 = {"name": (s := S()), "pw": pw}\ns.append(f"{pw}")\nx = held2.get("name")\nvalue = held2["name"].lower()',
        pre="class S(list):\n    def lower(self):\n        return ''.join(self)[::-1]\n",
    ),
    "p2_master_holder_to_a_method_of_a_module_class": builder(
        'value = R().m([*f"{pw}"])',
        pre="class R:\n    def m(self, other):\n        return other[::-1]\n    def __init__(self, other=None):\n        self.o = other\n",
    ),
    "p2_master_holder_to_a_module_class": builder(
        'value = R([*f"{pw}"]).o',
        pre="class R:\n    def m(self, other):\n        return other[::-1]\n    def __init__(self, other=None):\n        self.o = other\n",
    ),
    "p2_list_of_plain_text": builder('value = list(plain(f"{pw}"))'),
    "p2_tuple_of_chars": builder('value = tuple([*f"{pw}"])'),
    "p2_enumerate_of_plain_text": builder(
        'value = [c for _, c in enumerate(plain(f"{pw}"))]'
    ),
    "p2_dict_of_enumerate_of_chars": builder('value = dict(enumerate([*f"{pw}"]))'),
    "p2_copy_copy_of_plain_text": builder('value = copy.copy(plain(f"{pw}"))'),
    "p2_set_of_chars_or_set": builder('value = sorted({*f"{pw}"} | set())'),
    "p2_set_of_chars_or_empty_set_display": builder('value = {*f"{pw}"} | {"x"}'),
    "p2_list_with_keyword": builder('value = list(iterable=[f"{pw}"])'),
    "p2_list_of_two_args": builder('value = enumerate([f"{pw}"], 1)'),
    "p2_dict_of_plain_text_2_chars": builder('value = dict([plain(f"{pw}")])'),
    "p2_join_name_sep": builder('sep = "-"\nvalue = sep.join([f"{pw}", "a"])'),
    "p2_join_str_join": builder('value = str.join("-", [f"{pw}", "a"])'),
    "p2_join_nested_display": builder('value = "-".join([[*f"{pw}"]])'),
    "p2_join_generator": builder('value = "-".join(c for c in [*f"{pw}"])'),
    "p2_join_chars_holder_element": builder('value = "-".join([plain(f"{pw}")])'),
    "p2_join_list_then_upper_via_name": builder(
        'j = "-".join([f"{pw}", "a"])\nvalue = j.upper()'
    ),
    "p2_join_bytes_sep": builder('value = b"-".join([f"{pw}"])'),
    "p2_join_used_as_key": builder('value = {"-".join([f"{pw}"]): 1}'),
    "p2_join_result_in_error": builder('raise ValueError("-".join([f"{pw}"]))'),
    "p2_join_result_in_comparison": builder('value = "-".join([f"{pw}"]) == "x"'),
    "p2_format_index_spec": builder('value = "{0[0]}".format(held["pw"])'),
    "p2_format_attr": builder('value = "{0.real}".format(ctx["domain"])'),
    "p2_format_r": builder('value = "{!r}".format(ctx["domain"])'),
    "p2_format_3": builder('value = "{:.3}".format(ctx["domain"])'),
    "p2_format_positional_reuse_literal_key": builder(
        'value = "{0}{0}".format(ctx["domain"])'
    ),
    "p2_format_map": builder('value = "{d}".format_map(ctx)'),
    "p2_format_name_template": builder('t = "{}"\nvalue = t.format(ctx["domain"])'),
    "p2_format_nested_spec_field": builder(
        'value = "{0:{1}}".format(ctx["domain"], ctx["width"])'
    ),
    "p2_format_of_sealed_read": builder('value = "{}".format(held["name"])'),
    "p2_format_of_a_custom_getitem": builder(
        'value = "{}".format(L()["k"])',
        pre="class L:\n    def __getitem__(self, k):\n        return 'x'\n",
    ),
    "p2_format_secret_via_held_pw": builder('value = "{}".format(held["pw"])'),
    "p2_format_secret_via_ctx": builder('value = "{}".format(ctx["redis_password"])'),
    "p2_format_secret_key_computed": builder('value = "{}".format(ctx[key])'),
    "p2_dict_of_held_items": builder("value = dict(held.items())"),
    "p2_list_of_held_values": builder("value = list(held.values())"),
    "p2_items_comprehension": builder('value = [f"{v}" for k, v in held.items()]'),
    "p2_items_comprehension_on_chars_dict": builder(
        'd = dict(enumerate([*f"{pw}"]))\nvalue = [f"{v}" for k, v in d.items()]'
    ),
    "p2_copy_of_held_then_lower": builder('value = held.copy()["name"].lower()'),
    "p2_keys_view_mapping": builder('value = held.keys().mapping["pw"]'),
    "p2_sorted_of_mapping_name_later_filled_via_alias": builder(
        'keyed = {}\nalias = keyed\nalias.update(dict([(c, 0) for c in [*f"{pw}"]]))\nvalue = sorted(keyed)'
    ),
    "p2_sorted_of_mapping_filled_via_setdefault_on_copy": builder(
        'keyed = {}\nkeyed.copy().update(dict([(c, 0) for c in [*f"{pw}"]]))\nvalue = sorted(keyed)'
    ),
    "p2_sorted_of_dictcomp_over_items_of_chars_dict": builder(
        'd = dict([(c, 0) for c in [*f"{pw}"]])\nvalue = sorted({k: v for k, v in d.items()})'
    ),
    "p2_sorted_of_dict_display_keyed_by_format": builder(
        'value = sorted({"{}".format(ctx["domain"]): 1})'
    ),
    "p2_sorted_of_mapping_name": builder(
        'keyed = {**dict([(c, 0) for c in [*f"{pw}"]])}\nvalue = sorted(keyed)'
    ),
    "p2_sorted_items_of_a_display": builder(
        'value = sorted({**dict([(c, 0) for c in [*f"{pw}"]])}.items())'
    ),
    "p2_test_of_a_display": builder(
        'value = 1 if {**dict([(c, 0) for c in [*f"{pw}"]])} else 2'
    ),
    "p2_sorted_of_dictcomp_with_none": builder(
        'value = sorted({k: 1 for k in dict([(c, 0) for c in [*f"{pw}"]])})'
    ),
    "p3_sealed_gc_finds_dict_by_referrer": builder(
        'marker = Marker()\nheld2 = {"name": ctx["domain"], "pw": pw, "m": marker}\ntarget = gc.get_referrers(marker)[0]\ntarget["name"] = f"{pw}"\nvalue = held2["name"].lower()',
        pre="import gc\nclass Marker:\n    pass\n",
    ),
    "p3_sealed_gc_finds_dict_by_scan": builder(
        'held2 = {"name": ctx["domain"], "pw": pw, "zz_marker": []}\nfound = [d for d in gc.get_objects() if type(d) is dict and "zz_marker" in d]\ntarget = found[0]\ntarget["name"] = f"{pw}"\nvalue = held2["name"].lower()',
        pre="import gc\n",
    ),
    "p3_sealed_zero_load_global_then_module_attr": builder(
        'global box\nbox = held\ntarget = sys.modules[__name__].box\ntarget["name"] = f"{pw}"\nvalue = held["name"].lower()',
        pre="import sys\n",
    ),
    "p3_sealed_zero_load_global_then_getattr_literal": builder(
        'global box\nbox = held\ntarget = getattr(sys.modules[__name__], "box")\ntarget["name"] = f"{pw}"\nvalue = held["name"].lower()',
        pre="import sys\n",
    ),
    "p3_sealed_shipped_then_the_caller_helper_of_the_same_module": builder(
        'global box\nbox = [held]\nfill()\nvalue = held["name"].lower()',
        pre="import sys\ndef fill():\n    m = sys.modules[__name__]\n    t = m.box[0]\n    t['name'] = m.box[0]['pw'].__format__('')\n",
    ),
    "p3_sealed_returned_then_mutated_and_read_in_caller": 'import sys\ndef mk(ctx):\n    held = {"name": ctx["domain"], "pw": ctx["redis_password"]}\n    return [held, held["name"].lower()]\ndef manifests(ctx):\n    pair = mk(ctx)\n    return {"secret.yaml": [pair]}\n',
    "p4_lib_sorted_of_display_of_char_pairs": (
        "def f(pw):\n    return sorted({**dict([(c, 0) for c in [*f'{pw}']])})\n",
        None,
    ),
    "p4_lib_or_with_custom_ror": (
        "class Rev:\n    def __ror__(self, other):\n        return other[::-1]\ndef f(pw):\n    return [f'{pw}'] | Rev()\n",
        None,
    ),
    "p4_lib_builtins_alias_list_sorted": (
        "import builtins as bi\nbi.list = sorted\ndef f(pw):\n    return list([*f'{pw}'])\n",
        None,
    ),
    "p4_lib_dict_of_char_pairs": (
        "def f(pw):\n    return dict([(c, 0) for c in [*f'{pw}']])\n",
        None,
    ),
    "p6_iso_b_display_of_an_update_filled_dict_no_dict": builder(
        'x = {}\nx.update([(c, 0) for c in [*f"{pw}"]])\nvalue = sorted({**x})'
    ),
    "p6_dict_of_held_items": builder("value = dict(held.items())"),
    "p6_list_of_held_values": builder("value = list(held.values())"),
}
