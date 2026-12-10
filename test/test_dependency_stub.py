# coding=utf-8
"""Pure-Python tests for dependency version gating and stub-plugin bootstrap."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _install_qgis_stubs():
    """Install minimal qgis stubs so helpers.utils can import."""
    if "qgis.PyQt.QtCore" in sys.modules and hasattr(sys.modules["qgis"], "__path__"):
        return

    qtcore = types.ModuleType("qgis.PyQt.QtCore")
    qtcore.QSettings = type("QSettings", (), {})
    qtcore.QCoreApplication = type("QCoreApplication", (), {})
    qtcore.Qt = types.SimpleNamespace(TextFormat=types.SimpleNamespace(PlainText=0))

    qtwidgets = types.ModuleType("qgis.PyQt.QtWidgets")
    qtwidgets.QMessageBox = type(
        "QMessageBox", (), {"Icon": types.SimpleNamespace(Warning=0)}
    )

    qgis_core = types.ModuleType("qgis.core")
    qgis_core.QgsMessageLog = type(
        "QgsMessageLog", (), {"logMessage": staticmethod(lambda *a, **k: None)}
    )
    qgis_core.QgsApplication = type("QgsApplication", (), {})
    qgis_core.QgsAuthMethodConfig = type("QgsAuthMethodConfig", (), {})
    qgis_core.Qgis = types.SimpleNamespace(
        MessageLevel=types.SimpleNamespace(Critical=2, Warning=1)
    )

    qgis_pyqt = types.ModuleType("qgis.PyQt")
    qgis_pyqt.__path__ = []
    qgis_pyqt.QtCore = qtcore
    qgis_pyqt.QtWidgets = qtwidgets

    qgis = types.ModuleType("qgis")
    qgis.__path__ = []
    qgis.core = qgis_core
    qgis.PyQt = qgis_pyqt

    sys.modules.update(
        {
            "qgis": qgis,
            "qgis.core": qgis_core,
            "qgis.PyQt": qgis_pyqt,
            "qgis.PyQt.QtCore": qtcore,
            "qgis.PyQt.QtWidgets": qtwidgets,
        }
    )


def _load_utils_without_qgis():
    """Import helpers.utils with lightweight qgis stubs (no real QGIS)."""
    _install_qgis_stubs()
    if "helpers.utils" in sys.modules:
        return sys.modules["helpers.utils"]
    return importlib.import_module("helpers.utils")


class TestVersionParsing(unittest.TestCase):
    def setUp(self):
        self.utils = _load_utils_without_qgis()

    def test_parse_version_tuple(self):
        self.assertEqual(self.utils._parse_version_tuple("4.7.2"), (4, 7, 2))
        self.assertEqual(self.utils._parse_version_tuple("4.7.2.post1"), (4, 7, 2))
        self.assertEqual(self.utils._parse_version_tuple("5.0"), (5, 0, 0))
        self.assertEqual(self.utils._parse_version_tuple(""), (0, 0, 0))

    def test_min_version_constant(self):
        self.assertEqual(self.utils.MIN_SNOWFLAKE_CONNECTOR_VERSION, "4.7.2")


class TestDependencyStatus(unittest.TestCase):
    def setUp(self):
        self.utils = _load_utils_without_qgis()

    def test_missing(self):
        with mock.patch.object(self.utils, "get_package_version", return_value=None):
            status, detail = self.utils.snowflake_connector_dependency_status()
            self.assertEqual(status, "missing")
            self.assertIsNone(detail)
            self.assertFalse(self.utils.check_install_snowflake_connector_package())

    def test_too_old(self):
        with mock.patch.object(self.utils, "get_package_version", return_value="3.12.0"):
            status, detail = self.utils.snowflake_connector_dependency_status()
            self.assertEqual(status, "too_old")
            self.assertEqual(detail, "3.12.0")
            self.assertFalse(self.utils.check_install_snowflake_connector_package())

    def test_ok(self):
        with mock.patch.object(self.utils, "get_package_version", return_value="4.7.2"):
            status, detail = self.utils.snowflake_connector_dependency_status()
            self.assertEqual(status, "ok")
            self.assertEqual(detail, "4.7.2")
            self.assertTrue(self.utils.check_install_snowflake_connector_package())

    def test_message_includes_troubleshooting_url(self):
        msg = self.utils.snowflake_connector_dependency_message("missing", None)
        self.assertIn("snowflake-connector-python", msg)
        self.assertIn(self.utils.TROUBLESHOOTING_DOC_URL, msg)
        self.assertIn(">=4.7.2", msg)
        old = self.utils.snowflake_connector_dependency_message("too_old", "3.0.0")
        self.assertIn("3.0.0", old)
        self.assertIn("minimum", old.lower())


class TestStubPluginBootstrap(unittest.TestCase):
    """classFactory must return _StubPlugin when the connector is missing/too old."""

    def _call_class_factory(self, status, detail):
        _install_qgis_stubs()
        logged = []

        class _QgsMessageLog:
            @staticmethod
            def logMessage(msg, tag, level):
                logged.append((msg, tag, level))

        qgis_core = sys.modules["qgis.core"]
        qgis_core.QgsMessageLog = _QgsMessageLog
        qgis_core.Qgis = types.SimpleNamespace(
            MessageLevel=types.SimpleNamespace(Critical=2, Warning=1)
        )

        class _Bar:
            def __init__(self):
                self.messages = []

            def pushCritical(self, title, text):
                self.messages.append((title, text))

        class _Iface:
            def __init__(self):
                self._bar = _Bar()

            def messageBar(self):
                return self._bar

        pkg_name = "sf_plugin_under_test"
        # Clear any previous load of this synthetic package.
        for key in list(sys.modules):
            if key == pkg_name or key.startswith(pkg_name + "."):
                del sys.modules[key]

        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(ROOT)]
        sys.modules[pkg_name] = pkg

        helpers_pkg = types.ModuleType(f"{pkg_name}.helpers")
        helpers_pkg.__path__ = [str(ROOT / "helpers")]
        sys.modules[f"{pkg_name}.helpers"] = helpers_pkg

        utils_mod = types.ModuleType(f"{pkg_name}.helpers.utils")
        utils_mod.snowflake_connector_dependency_status = lambda: (status, detail)
        utils_mod.snowflake_connector_dependency_message = (
            lambda s, d: f"dep-msg:{s}:{d}"
        )
        sys.modules[f"{pkg_name}.helpers.utils"] = utils_mod
        helpers_pkg.utils = utils_mod

        init_path = ROOT / "__init__.py"
        source = init_path.read_text(encoding="utf-8")
        mod_name = f"{pkg_name}"
        # Execute plugin __init__ as the package module itself (classFactory lives there).
        # Use a submodule name so relative imports resolve against pkg_name.
        init_mod_name = f"{pkg_name}._plugin_init"
        init_mod = types.ModuleType(init_mod_name)
        init_mod.__file__ = str(init_path)
        init_mod.__package__ = pkg_name
        sys.modules[init_mod_name] = init_mod

        try:
            exec(compile(source, str(init_path), "exec"), init_mod.__dict__)
            iface = _Iface()
            plugin = init_mod.classFactory(iface)
            return plugin, logged, iface._bar.messages, init_mod
        finally:
            for key in list(sys.modules):
                if key == pkg_name or key.startswith(pkg_name + "."):
                    del sys.modules[key]

    def test_stub_when_missing(self):
        plugin, logged, bar, mod = self._call_class_factory("missing", None)
        self.assertIsInstance(plugin, mod._StubPlugin)
        self.assertTrue(logged)
        self.assertIn("dep-msg:missing:None", logged[0][0])
        self.assertIn("Dependency diagnostics:", logged[0][0])
        self.assertTrue(bar)
        self.assertIn("missing", bar[0][1].lower())

    def test_stub_when_too_old(self):
        plugin, logged, bar, mod = self._call_class_factory("too_old", "3.0.0")
        self.assertIsInstance(plugin, mod._StubPlugin)
        self.assertTrue(logged)
        self.assertIn("dep-msg:too_old:3.0.0", logged[0][0])
        self.assertTrue(bar)
        self.assertIn("too old", bar[0][1].lower())


class TestDependencyInstaller(unittest.TestCase):
    def setUp(self):
        _install_qgis_stubs()
        self.inst = importlib.import_module("helpers.dependency_installer")

    def test_macos_uses_bundled_python_with_pythonhome(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            macos = os.path.join(tmp, "QGIS.app", "Contents", "MacOS")
            frameworks = os.path.join(tmp, "QGIS.app", "Contents", "Frameworks")
            os.makedirs(macos)
            os.makedirs(frameworks)
            tag = f"{sys.version_info[0]}.{sys.version_info[1]}"
            py = os.path.join(macos, f"python{tag}")
            open(py, "w").close()
            exe = os.path.join(macos, "QGIS")
            with mock.patch.object(self.inst.sys, "platform", "darwin"), \
                    mock.patch.object(self.inst.sys, "executable", exe):
                python, env = self.inst.resolve_python()
            self.assertEqual(python, py)
            self.assertEqual(env, {"PYTHONHOME": frameworks})

    def test_never_resolves_to_gui_binary(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "QGIS")
            open(exe, "w").close()
            with mock.patch.object(self.inst.sys, "platform", "linux"), \
                    mock.patch.object(self.inst.sys, "executable", exe):
                self.assertIsNone(self.inst.resolve_python())

    def test_pip_args_target_and_packages(self):
        args = self.inst.pip_args("/tmp/deps")
        self.assertEqual(args[:3], ["-m", "pip", "install"])
        self.assertEqual(args[args.index("--target") + 1], "/tmp/deps")
        self.assertIn("snowflake-connector-python>=4.7.2", args)
        self.assertIn("cryptography", args)
        self.assertIn("pyopenssl", args)

    def test_manual_command_unresolved_falls_back(self):
        with mock.patch.object(self.inst, "resolve_python", return_value=None):
            cmd = self.inst.manual_install_command()
        self.assertTrue(cmd.startswith("python -m pip install"))

    def test_add_private_deps_to_path(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.inst, "private_deps_dir", return_value=tmp):
                self.inst.add_private_deps_to_path()
                self.inst.add_private_deps_to_path()
                self.assertEqual(sys.path.count(tmp), 1)
                sys.path.remove(tmp)

    def test_validate_python_rejects_failure(self):
        self.assertFalse(self.inst.validate_python("/nonexistent/python", {}))
        self.assertTrue(self.inst.validate_python(sys.executable, {}))


class TestShowCortexToolsSetting(unittest.TestCase):
    def setUp(self):
        self.utils = _load_utils_without_qgis()

    def test_default_true(self):
        class FakeSettings:
            def value(self, key, defaultValue=None):
                return defaultValue

        with mock.patch.object(self.utils, "get_qsettings", return_value=FakeSettings()):
            self.assertTrue(self.utils.show_cortex_tools_enabled())

    def test_string_false(self):
        class FakeSettings:
            def value(self, key, defaultValue=None):
                return "false"

        with mock.patch.object(self.utils, "get_qsettings", return_value=FakeSettings()):
            self.assertFalse(self.utils.show_cortex_tools_enabled())


if __name__ == "__main__":
    unittest.main()
