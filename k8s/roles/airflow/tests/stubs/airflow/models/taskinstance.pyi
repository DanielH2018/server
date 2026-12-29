"""The columns of a task instance the log link reads."""

from datetime import datetime

class TaskInstance:
    dag_id: str
    run_id: str
    task_id: str
    map_index: int
    try_number: int
    hostname: str
    start_date: datetime | None
    end_date: datetime | None
