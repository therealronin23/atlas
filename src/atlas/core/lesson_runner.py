"""lesson_runner — ejecuta pytest en dos worktrees (before/after un fix_commit)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from atlas.core.lesson_store import Lesson, LessonPromoter, LessonStore, ProveItResult
from atlas.security.bwrap_jail import (
    BwrapJail,
    BwrapUnavailableError,
    interpreter_runtime_paths,
    minimal_mounts,
)

__all__ = ["LessonRunner", "WorktreeError", "run_and_promote", "promote_if_fixed"]

_log = logging.getLogger(__name__)


class WorktreeError(RuntimeError):
    """Falla al crear/eliminar un git worktree."""


class LessonRunner:
    def __init__(self, *, repo_root: Path | None = None, timeout_s: int = 120) -> None:
        self._repo_root = repo_root or Path.cwd()
        self._timeout_s = timeout_s

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _add_worktree(self, wt_path: str, commit: str) -> None:
        result = subprocess.run(
            ["git", "worktree", "add", wt_path, commit],
            cwd=self._repo_root,
            capture_output=True,
        )
        if result.returncode != 0:
            raise WorktreeError(
                f"git worktree add failed for {commit!r}: "
                f"{result.stderr.decode(errors='replace').strip()}"
            )

    def _remove_worktree(self, wt_path: str) -> None:
        subprocess.run(
            ["git", "worktree", "remove", "--force", wt_path],
            cwd=self._repo_root,
            capture_output=True,
        )

    def _run_pytest(self, test_path: str, wt_path: str) -> int:
        """Corre pytest; devuelve returncode.

        La ruta jaula usa ``run_command`` montando el worktree como
        directorio de trabajo y el runtime del intérprete actual en
        solo lectura. La versión anterior ejecutaba un script suelto
        con ``jail.run``: ni el worktree ni el venv existían dentro
        del jail, así que pytest devolvía rc!=0 siempre y todo
        ``before`` parecía rojo (defecto medido 2026-12-26).
        """
        if BwrapJail.is_available():
            try:
                jail = BwrapJail()
            except BwrapUnavailableError:
                pass  # fallback a subprocess directo
            else:
                wt = Path(wt_path)
                runtime = minimal_mounts(
                    path
                    for path in interpreter_runtime_paths(sys.executable)
                    if Path("/usr") not in path.resolve().parents
                    and path.resolve() != Path("/usr")
                    and wt.resolve() not in path.resolve().parents
                    and path.resolve() != wt.resolve()
                )
                import_paths = [str(wt / "src")]
                import_paths.extend(
                    str(path)
                    for path in runtime
                    if "site-packages" in path.parts
                    or "dist-packages" in path.parts
                )
                result = jail.run_command(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        test_path,
                        "-x",
                        "-q",
                        "-p",
                        "no:cacheprovider",
                    ],
                    working_dir=wt,
                    working_dir_writable=False,
                    read_only_paths=runtime,
                    timeout_s=self._timeout_s,
                    extra_env={
                        "PYTHONPATH": os.pathsep.join(import_paths),
                        "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CONFIG_GLOBAL": "/dev/null",
                        "GIT_TERMINAL_PROMPT": "0",
                    },
                )
                return result.returncode

        fallback = subprocess.run(
            [sys.executable, "-m", "pytest", test_path, "-x", "-q"],
            cwd=wt_path,
        )
        return fallback.returncode

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def run(self, test_path: str, fix_commit: str) -> ProveItResult:
        with tempfile.TemporaryDirectory(prefix="atlas_lesson_") as tmpdir:
            wt_before = str(Path(tmpdir) / "before")
            wt_after = str(Path(tmpdir) / "after")

            self._add_worktree(wt_before, f"{fix_commit}^")
            try:
                self._add_worktree(wt_after, fix_commit)
                try:
                    rc_before = self._run_pytest(test_path, wt_before)
                    rc_after = self._run_pytest(test_path, wt_after)
                finally:
                    self._remove_worktree(wt_after)
            finally:
                self._remove_worktree(wt_before)

        return ProveItResult(
            test_path=test_path,
            fix_commit=fix_commit,
            # F01: solo rc==1 (tests recogidos y fallando) prueba rojo-antes.
            # rc 2/3/4/5 (colección/uso/interno/sin tests) no demuestran nada.
            failed_before=rc_before == 1,
            passes_after=rc_after == 0,
            rc_before=rc_before,
            rc_after=rc_after,
        )

    def run_and_promote(
        self,
        test_path: str,
        fix_commit: str,
        *,
        store: LessonStore,
        failure_id: str,
        title: str,
        detection_heuristic: str,
        avoid_pattern: str,
        tags: tuple[str, ...] = (),
    ) -> tuple[ProveItResult, Lesson | None]:
        """Ejecuta el prove-it y, si pasa (rojo→verde), persiste la lección.

        Devuelve (ProveItResult, Lesson|None). Lesson es None si el test no
        demuestra rojo-antes/verde-ahora — no se persiste nada en ese caso.
        """
        result = self.run(test_path, fix_commit)
        promoter = LessonPromoter(store)
        lesson = promoter.promote_failure(
            failure_id=failure_id,
            title=title,
            detection_heuristic=detection_heuristic,
            avoid_pattern=avoid_pattern,
            regression_test_path=test_path,
            prove_it=result,
            tags=tags,
        )
        return result, lesson


def promote_if_fixed(
    failure_id: str,
    fix_commit: str,
    store: "LessonStore",
    *,
    title: str,
    detection_heuristic: str,
    avoid_pattern: str,
    test_path: str,
    tags: tuple[str, ...] = (),
    repo_root: Path | None = None,
    timeout_s: int = 60,
) -> "Lesson | None":
    """Dado un failure_id y su fix_commit, corre el runner prove-it y si pasa
    promociona a lección. Devuelve la Lesson creada o None si prove-it falla
    o ya existe una lección con ese failure_id en el store.
    """
    # Idempotencia: si ya existe una lección con este failure_id, no duplicar.
    needle = f"failure:{failure_id}"
    for existing in store.all():
        if needle in existing.source_refs:
            return None

    runner = LessonRunner(repo_root=repo_root or Path.cwd(), timeout_s=timeout_s)
    _result, lesson = runner.run_and_promote(
        test_path=test_path,
        fix_commit=fix_commit,
        store=store,
        failure_id=failure_id,
        title=title,
        detection_heuristic=detection_heuristic,
        avoid_pattern=avoid_pattern,
        tags=tags,
    )
    return lesson
