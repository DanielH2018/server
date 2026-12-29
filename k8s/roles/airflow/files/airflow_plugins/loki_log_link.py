"""Puts a "Logs in Grafana" button on every task instance in the Airflow UI.

The api-server calls `get_link` when it shows a task instance, so the button also works for an
attempt that ran before this plugin shipped, and for one whose pod was killed.
"""

import os
from typing import ClassVar

from airflow.models.taskinstance import TaskInstance
from airflow.plugins_manager import AirflowPlugin
from airflow.sdk import BaseOperatorLink
from airflow.utils.session import create_session
from homelab_warehouse import log_link


class LokiLogLink(BaseOperatorLink):
    name = "Logs in Grafana"

    def get_link(self, _operator: object, *, ti_key) -> str:
        with create_session() as session:
            # An earlier try's row is archived, which a query hides unless it asks.
            attempt = (
                session.query(TaskInstance)
                .filter(
                    TaskInstance.dag_id == ti_key.dag_id,
                    TaskInstance.run_id == ti_key.run_id,
                    TaskInstance.task_id == ti_key.task_id,
                    TaskInstance.map_index == ti_key.map_index,
                    TaskInstance.try_number == ti_key.try_number,
                )
                .execution_options(include_all_attempts=True)
                .first()
            )
            if attempt is None:
                return ""
            return log_link.explore_url(
                os.environ, attempt.hostname, attempt.start_date, attempt.end_date
            )


class LokiLogLinkPlugin(AirflowPlugin):
    name = "loki_log_link"
    global_operator_extra_links: ClassVar[list[object]] = [LokiLogLink()]
