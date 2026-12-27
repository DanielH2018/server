"""A script another one imports and runs in process inherits that caller's kind.

`deploy_lib/run.py` calls `staleness.main` on every deploy. Without this rule the helper
reads as a `library`, which says a break costs nothing unattended when it stops every deploy. A
plain module with no `__main__` guard stays a library: it has no run of its own to inherit.

Run: uv run pytest scripts/lib/tests/script_census/test_script_classify_in_process.py
"""

from lib import script_classify as sc


def test_what_a_dispatch_target_runs_inherits_the_dispatchers_kind_is_clean(tmp_path):
    """`deploy_cli.py` calls `run.main`, and `run` calls `staleness.main`."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (tmp_path / "prek.toml").write_text('entry = "uv run python scripts/gated.py"\n')
    for name, text in {
        "gated.py": "import target\n",
        "target.py": "import helper\ndef main(argv=None):\n    return 0\n",
        "helper.py": 'def main():\n    return 0\nif __name__ == "__main__":\n    main()\n',
    }.items():
        (scripts / name).write_text(f'"""Summary."""\n{text}')
    verdicts = sc.classify(tmp_path, scripts)
    assert verdicts["helper.py"][0] == "gate"
    assert verdicts["target.py"][0] == "library"
