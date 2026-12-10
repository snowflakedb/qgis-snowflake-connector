# -*- coding: utf-8 -*-
"""Opt-in installer for the plugin's Python dependencies.

Nothing here runs at plugin load: the stub plugin only calls it when the user
clicks "Install dependencies".  Packages are installed with
``pip install --target`` into a profile-level folder (not user site-packages),
and that folder is prepended to ``sys.path`` on the next QGIS start.

Never run ``sys.executable`` directly: inside QGIS it is the GUI binary on
macOS (and ``qgis-bin.exe`` on Windows), and ``<binary> -m pip`` relaunches
QGIS (GitHub issue #114).

This module must stay importable without QGIS (qgis imports are lazy).
"""

from __future__ import annotations

import glob
import os
import shlex
import subprocess  # nosec B404 - runs a validated interpreter with fixed args
import sys

PIP_PACKAGES = ("snowflake-connector-python>=4.7.2", "cryptography", "pyopenssl")
_DEPS_FOLDER = "snowflake_connector_deps"


def _py_tag() -> str:
    return f"{sys.version_info[0]}.{sys.version_info[1]}"


def _is_python_name(path: str) -> bool:
    return os.path.basename(path).lower().startswith("python")


def resolve_python():
    """Return ``(python_path, extra_env)`` for QGIS's own interpreter, or ``None``.

    Only checks that files exist; use :func:`validate_python` before running it.
    """
    exe = sys.executable or ""
    exe_dir = os.path.dirname(exe)
    tag = _py_tag()

    if sys.platform == "darwin":
        # <app>/Contents/MacOS/QGIS -> <app>/Contents/MacOS/python3.X, which
        # only starts with PYTHONHOME pointing at <app>/Contents/Frameworks.
        frameworks = os.path.join(os.path.dirname(exe_dir), "Frameworks")
        for name in (f"python{tag}", "python3"):
            candidate = os.path.join(exe_dir, name)
            if os.path.isfile(candidate) and os.path.isdir(frameworks):
                return candidate, {"PYTHONHOME": frameworks}
        return None

    if sys.platform.startswith("win"):
        # OSGeo4W / standalone: <root>/bin/qgis-bin.exe, python under apps/.
        root = os.path.dirname(exe_dir)
        candidates = [
            os.path.join(exe_dir, "python3.exe"),
            os.path.join(exe_dir, "python.exe"),
        ]
        candidates += glob.glob(
            os.path.join(root, "apps", f"Python{sys.version_info[0]}{sys.version_info[1]}", "python.exe")
        )
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate, {}
        return None

    if _is_python_name(exe) and os.path.isfile(exe):
        return exe, {}
    for name in (f"python{tag}", "python3"):
        candidate = os.path.join(exe_dir, name)
        if os.path.isfile(candidate):
            return candidate, {}
    return None


def _child_env(extra_env: dict) -> dict:
    env = dict(os.environ)
    if "PYTHONHOME" in extra_env:
        env.pop("PYTHONPATH", None)
    env.update(extra_env)
    return env


def validate_python(python: str, extra_env: dict) -> bool:
    """True if *python* starts and matches the running QGIS Python version."""
    try:
        out = subprocess.run(  # nosec B603 - fixed args, interpreter found by resolve_python
            [python, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"],
            env=_child_env(extra_env),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception:  # nosec B110 - any failure means "do not use it"
        return False
    return out.returncode == 0 and out.stdout.strip() == _py_tag()


def private_deps_dir():
    """Profile-level folder for installed packages (per Python minor), or ``None``."""
    try:
        from qgis.core import QgsApplication

        base = QgsApplication.qgisSettingsDirPath()
    except Exception:
        return None
    if not base:
        return None
    return os.path.join(base, _DEPS_FOLDER, "py" + _py_tag())


def add_private_deps_to_path() -> None:
    """Prepend the private folder to ``sys.path`` if it exists (idempotent)."""
    path = private_deps_dir()
    if path and os.path.isdir(path) and path not in sys.path:
        sys.path.insert(0, path)


def pip_args(target: str) -> list:
    """Arguments for ``<python> ...`` that install the dependencies into *target*."""
    return [
        "-m",
        "pip",
        "install",
        "--upgrade",
        "--disable-pip-version-check",
        "--no-warn-script-location",
        "--target",
        target,
        *PIP_PACKAGES,
    ]


def manual_install_command() -> str:
    """Copy-pasteable shell command using the resolved interpreter, if any."""
    resolved = resolve_python()
    packages = " ".join(shlex.quote(p) for p in PIP_PACKAGES)
    if resolved is None:
        return f"python -m pip install --upgrade {packages}"
    python, extra_env = resolved
    prefix = "".join(f"{k}={shlex.quote(v)} " for k, v in extra_env.items())
    return f"{prefix}{shlex.quote(python)} -m pip install --upgrade {packages}"


class DependencyInstaller:
    """Runs ``pip install --target`` asynchronously with ``QProcess``."""

    def __init__(self, iface):
        self.iface = iface
        self._process = None

    def start(self) -> None:
        from qgis.core import Qgis, QgsMessageLog
        from qgis.PyQt.QtWidgets import QMessageBox

        parent = self.iface.mainWindow()
        resolved = resolve_python()
        target = private_deps_dir()
        if resolved is None or target is None or not validate_python(*resolved):
            QMessageBox.warning(
                parent,
                "Snowflake Connector",
                "Could not find QGIS's Python interpreter automatically.\n"
                "Run this in a terminal, then restart QGIS:\n\n"
                + manual_install_command(),
            )
            return
        python, extra_env = resolved

        answer = QMessageBox.question(
            parent,
            "Snowflake Connector",
            "Install snowflake-connector-python, cryptography and pyOpenSSL into:\n"
            f"{target}\n\nThis needs internet access and may take a minute.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        from qgis.PyQt.QtCore import QProcess, QProcessEnvironment

        env = QProcessEnvironment()
        for key, value in _child_env(extra_env).items():
            env.insert(key, value)
        process = QProcess(parent)
        process.setProcessEnvironment(env)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_error)
        self._process = process
        os.makedirs(target, exist_ok=True)
        QgsMessageLog.logMessage(
            f"Installing dependencies: {python} {' '.join(pip_args(target))}",
            "Snowflake Plugin",
            Qgis.MessageLevel.Info,
        )
        self.iface.messageBar().pushInfo(
            "Snowflake Connector", "Installing dependencies in the background..."
        )
        process.start(python, pip_args(target))

    def _log_output(self, level) -> str:
        from qgis.core import QgsMessageLog

        output = bytes(self._process.readAll()).decode("utf-8", "replace")
        QgsMessageLog.logMessage(output, "Snowflake Plugin", level)
        return output

    def _on_finished(self, exit_code, _status) -> None:
        from qgis.core import Qgis

        ok = exit_code == 0
        self._log_output(Qgis.MessageLevel.Info if ok else Qgis.MessageLevel.Critical)
        bar = self.iface.messageBar()
        if ok:
            bar.pushSuccess(
                "Snowflake Connector",
                "Dependencies installed. Restart QGIS to enable the plugin.",
            )
        else:
            bar.pushCritical(
                "Snowflake Connector",
                "Dependency install failed. See Log Messages (Snowflake Plugin); "
                "manual command: " + manual_install_command(),
            )

    def _on_error(self, _error) -> None:
        from qgis.core import Qgis, QgsMessageLog

        QgsMessageLog.logMessage(
            f"Could not start installer: {self._process.errorString()}",
            "Snowflake Plugin",
            Qgis.MessageLevel.Critical,
        )
