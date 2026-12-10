"""只累计进程内阶段墙钟与 Django 驱动执行边界，不保留查询内容。"""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from time import perf_counter

from django.db import connection


@dataclass
class _Stage:
    database: bool
    wall: float = 0
    calls: int = 0
    execute: float = 0
    execute_calls: int = 0


class StageTimings:
    def __init__(self):
        self._stages = {}

    @contextmanager
    def measure(self, name, *, database=True):
        stage = self._stages.get(name)
        if stage is None:
            stage = self._stages[name] = _Stage(database)

        def measure_execute(execute, sql, params, many, context):
            started = perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                stage.execute += perf_counter() - started
                stage.execute_calls += 1

        started = perf_counter()
        try:
            with connection.execute_wrapper(measure_execute) if database else nullcontext():
                yield
        finally:
            stage.wall += perf_counter() - started
            stage.calls += 1

    def seconds(self, name):
        stage = self._stages.get(name)
        return stage.wall if stage is not None else 0

    def calls(self, name):
        stage = self._stages.get(name)
        return stage.calls if stage is not None else 0

    def ensure_initial_connection(self):
        # 只提前执行首条 ORM 查询本来会做的连接初始化。已有连接的健康检查仍交给 Django。
        if connection.connection is None:
            with self.measure('initial_connection', database=False):
                connection.ensure_connection()

    def details(self):
        result = {}
        for name, stage in self._stages.items():
            row = {'wall_s': round(stage.wall, 3), 'calls': stage.calls}
            if stage.database:
                # 包含驱动 execute/executemany 内等待，不包含取得游标或后续 fetch。
                row.update(execute_s=round(stage.execute, 3), execute_calls=stage.execute_calls,
                           outside_execute_s=round(stage.wall - stage.execute, 3))
            result[name] = row
        return result


def measure_stage(timings, name, *, database=True):
    return timings.measure(name, database=database) if timings is not None else nullcontext()
