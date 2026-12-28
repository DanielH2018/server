"""The slice of `airflow.plugins_manager` the role uses; Airflow is only in the role's image."""

from typing import ClassVar

class AirflowPlugin:
    name: str
    global_operator_extra_links: ClassVar[list[object]]

def get_global_operator_extra_links() -> list[object]: ...
def get_import_errors() -> dict[str, str]: ...
