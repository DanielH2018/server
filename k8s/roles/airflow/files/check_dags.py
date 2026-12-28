"""Load the DAG folder and the plugins the way Airflow does, and fail on any import error.

Usage: python check_dags.py

Runs at image build time, inside the Airflow image, with `AIRFLOW__CORE__DAGS_FOLDER` and
`AIRFLOW__CORE__PLUGINS_FOLDER` set, so a DAG or plugin that raises on import, a folder that
yields no DAG, or plugins that give a task no link fail the build instead of reaching a tag.
Exits 1 and prints each failing file's error.
"""

import argparse
import sys


def main() -> int:
    from airflow import plugins_manager
    from airflow.configuration import conf
    from airflow.dag_processing.dagbag import DagBag

    bag = DagBag(dag_folder=conf.get("core", "dags_folder"))
    for path, error in sorted(bag.import_errors.items()):
        print(f"{path}: {error}", file=sys.stderr)
    if not bag.dag_ids:
        print("no DAG parsed", file=sys.stderr)
        return 1
    links = plugins_manager.get_global_operator_extra_links()
    plugin_errors = plugins_manager.get_import_errors()
    for path, error in sorted(plugin_errors.items()):
        print(f"{path}: {error}", file=sys.stderr)
    if not links:
        print("no plugin gave a task link", file=sys.stderr)
        return 1
    print(f"{len(bag.dag_ids)} DAGs parsed, {len(bag.import_errors)} import errors")
    return 1 if bag.import_errors or plugin_errors else 0


if __name__ == "__main__":
    argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0]).parse_args()
    sys.exit(main())
