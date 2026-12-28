"""Tell a project load from an interactive layer add (no GUI imports)."""

from __future__ import annotations


class ProjectLoadTracker:
    """Tells a project load from an interactive layer add.

    QGIS emits ``loadingLayer`` for each layer it reads from a project file,
    before ``layersAdded``, and ``readProject`` once the read finished. An
    interactive add emits only ``layersAdded``. ``cleared`` opens every read
    (and resets the flag if a read fails before ``readProject``).
    """

    def __init__(self, project):
        self.loading = False
        self._project = project
        project.cleared.connect(self._on_reset)
        project.loadingLayer.connect(self._on_loading)
        project.readProject.connect(self._on_reset)

    def _on_loading(self, *_args) -> None:
        self.loading = True

    def _on_reset(self, *_args) -> None:
        self.loading = False

    def disconnect(self) -> None:
        for signal, slot in (
            (self._project.cleared, self._on_reset),
            (self._project.loadingLayer, self._on_loading),
            (self._project.readProject, self._on_reset),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):  # already disconnected
                pass
