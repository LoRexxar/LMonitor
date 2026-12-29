"""Secure registration of Worker-produced SimC report artifacts."""
import os
import re
from pathlib import Path

from django.conf import settings
from django.db import transaction

from botend.models import SimcTask, SimcTaskArtifact
from botend.services.simc_attribute_results import parse_attribute_result_filename


_REGULAR_RESULT_NAME_RE = re.compile(r"^simc_task_(?P<task_id>\d+)\.html$")
_UUID_RESULT_NAME_RE = re.compile(r"^(?P<uuid>[0-9a-f]{32})\.html$")
_RUN_RESULT_NAME_RE = re.compile(r"^(?P<base>.+)_run_(?P<run_id>\d+)\.html$")


def _task_result_base(task):
    """Return the stable task-owned basename used to derive immutable Run reports."""
    filename = str(task.result_file or "").strip()
    run_match = _RUN_RESULT_NAME_RE.fullmatch(filename)
    if run_match:
        filename = f"{run_match.group('base')}.html"
    regular_match = _REGULAR_RESULT_NAME_RE.fullmatch(filename)
    if regular_match and int(regular_match.group("task_id")) == int(task.pk):
        return filename[:-5]
    if _UUID_RESULT_NAME_RE.fullmatch(filename):
        return filename[:-5]
    return None


def result_filename_for_run(task, run):
    """Allocate the deterministic physical report name owned by one Task/Run pair."""
    if run is None or int(run.task_id) != int(task.pk):
        return None
    base = _task_result_base(task)
    if not base:
        base = f"simc_task_{task.pk}"
    return f"{base}_run_{run.pk}.html"


def agent_result_filename_for_run(task, run):
    """Return the Agent protocol filename with explicit Task/Run binding."""
    if run is None or int(run.task_id) != int(task.pk):
        return None
    return f"simc_task_{task.pk}_run_{run.pk}.html"


def _validated_result_location(task, result_file, run=None):
    """Return the canonical task-owned location without requiring a local file."""
    filename = str(result_file or "").strip()
    if not filename or filename != os.path.basename(filename) or "\n" in filename or "\r" in filename:
        return None

    agent_relative_path = f"simc_agent_results/{filename}"
    is_agent_artifact = bool(
        run is not None
        and SimcTaskArtifact.objects.filter(
            task=task, run=run, artifact_type="html_report",
            file_path=agent_relative_path,
        ).exists()
    )

    if run is not None:
        expected = (
            agent_result_filename_for_run(task, run)
            if is_agent_artifact else result_filename_for_run(task, run)
        )
        if filename != expected:
            return None
    else:
        regular_match = _REGULAR_RESULT_NAME_RE.fullmatch(filename)
        attribute_result = parse_attribute_result_filename(filename)
        bound_id = regular_match.group("task_id") if regular_match else None
        if attribute_result:
            bound_id = attribute_result["task_id"]
        uuid_owned = bool(
            _UUID_RESULT_NAME_RE.fullmatch(filename)
            and filename == str(task.result_file or "").strip()
        )
        if not uuid_owned and (not bound_id or int(bound_id) != int(task.pk)):
            return None

    if is_agent_artifact:
        configured = getattr(settings, "SIMC_AGENT_RESULT_ROOT", "")
        result_root = Path(
            configured or (Path(settings.BASE_DIR) / "var" / "simc_agent_results")
        ).resolve()
    else:
        result_root = (Path(settings.BASE_DIR) / "static" / "simc_results").resolve()
    full_path = (result_root / filename).resolve()
    try:
        full_path.relative_to(result_root)
    except ValueError:
        return None
    relative_path = agent_relative_path if is_agent_artifact else f"simc_results/{filename}"
    return full_path, relative_path


def _validated_result(task, result_file, run=None):
    """Return an owned report location only when the local file currently exists."""
    location = _validated_result_location(task, result_file, run=run)
    if not location or not location[0].is_file():
        return None
    return location


def upsert_task_html_artifact(task, result_file, run=None):
    """Atomically register an existing, task-id-bound report generated in the result root.

    The caller cannot choose a directory, another task's filename, or a non-report file.
    Locking the owner task makes the application-level upsert deterministic even though the
    legacy artifact table has no uniqueness constraint.
    """
    # A Run can never register an artifact through a different Task, even when
    # a caller supplies an otherwise valid-looking path.
    if run is not None and int(run.task_id) != int(task.pk):
        return None
    validated = _validated_result(task, result_file, run=run)
    if not validated:
        return None
    full_path, relative_path = validated
    with transaction.atomic():
        locked_task = SimcTask.objects.select_for_update().filter(pk=task.pk, user_id=task.user_id).first()
        if not locked_task:
            return None
        from botend.services.simc_benchmark_purge import (
            artifact_key_has_active_panel_purge,
            task_has_active_panel_purge,
        )
        if (
            task_has_active_panel_purge(locked_task.pk)
            or artifact_key_has_active_panel_purge(relative_path)
        ):
            return None
        artifact_query = SimcTaskArtifact.objects.filter(
            task=locked_task, artifact_type="html_report", file_path=relative_path,
        )
        # A report generated by a new execution belongs to that immutable Run.
        # Never reassign an older Run's artifact merely because the task-bound
        # filename is reused by a later execution.
        if run is not None:
            artifact_query = artifact_query.filter(run=run)
        artifact = artifact_query.order_by("id").first()
        size = full_path.stat().st_size
        if artifact and run is None and artifact.file_size != size:
            # Preserve the legacy compatibility upsert for task-level artifacts.
            # Run-bound artifacts are immutable once published.
            artifact.file_size = size
            artifact.save(update_fields=["file_size"])
        elif not artifact:
            artifact = SimcTaskArtifact.objects.create(
                task=locked_task, run=run, artifact_type="html_report",
                file_path=relative_path, file_size=size,
            )
        return artifact


def map_existing_successful_task_artifact(task):
    """Strict compatibility mapping for an owner's historical regular result."""
    if task.current_status != 2:
        return None
    return upsert_task_html_artifact(task, task.result_file)


def preview_report(object_id, *, viewer=None):
    """调用方先授权，再按任务与运行归属校验产物位置。"""
    from django.http import FileResponse, HttpResponseRedirect, JsonResponse

    artifact = SimcTaskArtifact.objects.filter(
        id=object_id,
    ).select_related('task', 'run').first()
    if viewer is not None and artifact:
        from .simc_cast_plan import foreign_plan
        if foreign_plan(artifact.task, viewer):
            return JsonResponse({'success': False, 'error': '产物不存在'}, status=404)
    artifact_path = str(artifact.file_path or '').replace('\\', '/') if artifact else ''
    if artifact_path.startswith('simc_warlock9/') and artifact.artifact_type == 'html_report':
        from io import BytesIO
        from .simc_warlock9 import report_bytes
        data = report_bytes(artifact)
        if not data:
            return JsonResponse({'success': False, 'error': '产物校验失败'}, status=404)
        response = FileResponse(BytesIO(data), content_type='text/html; charset=utf-8')
        response['Content-Security-Policy'] = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; sandbox allow-scripts; frame-ancestors 'self'"
        return response
    allowed_prefixes = ('simc_results/', 'simc_agent_results/')
    if (not artifact or artifact.artifact_type != 'html_report'
            or not artifact_path.startswith(allowed_prefixes)):
        return JsonResponse({'success': False, 'error': '产物不存在'}, status=404)
    if artifact_path.startswith('simc_agent_results/'):
        if artifact_path != 'simc_agent_results/' + str(agent_result_filename_for_run(artifact.task, artifact.run)):
            return JsonResponse({'success': False, 'error': '产物归属不匹配'}, status=404)
        from botend.services.simc_agent_oss import ReportStorageError, public_report_url
        try:
            return HttpResponseRedirect(public_report_url(artifact_path))
        except ReportStorageError:
            return JsonResponse({'success': False, 'error': '产物链接不可用'}, status=503)
    validated = _validated_result(
        artifact.task, os.path.basename(artifact_path), run=artifact.run,
    )
    if not validated:
        location = _validated_result_location(
            artifact.task, os.path.basename(artifact_path), run=artifact.run,
        )
        if location and location[1] == artifact_path:
            from botend.services.simc_agent_oss import ReportStorageError, public_legacy_report_url
            try:
                return HttpResponseRedirect(public_legacy_report_url(location[1]))
            except ReportStorageError:
                pass
        return JsonResponse({'success': False, 'error': '产物文件不可用'}, status=404)
    if validated[1] != artifact_path:
        return JsonResponse({'success': False, 'error': '产物文件不可用'}, status=404)
    full_path = str(validated[0])
    content_type = 'text/html; charset=utf-8'
    response = FileResponse(open(full_path, 'rb'), content_type=content_type)
    response['Content-Security-Policy'] = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; sandbox allow-scripts; frame-ancestors 'self'"
    return response
