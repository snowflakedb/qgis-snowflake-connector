from datetime import datetime
import re
from typing import Dict, Optional
from urllib.parse import quote, unquote
from qgis.PyQt.QtCore import QSettings
import os
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.core import Qgis, QgsApplication, QgsAuthMethodConfig, QgsMessageLog


def add_task_to_running_queue(task_name: str, status: str) -> None:
    """
    Adds a task to the running queue with the specified status.

    This function updates the QGIS settings to include a new task under the
    "running_tasks" group. The task is identified by its name and associated
    with a given status.

    Args:
        task_name (str): The name of the task to be added to the running queue.
        status (str): The status of the task to be added.

    Returns:
        None
    """
    settings = get_qsettings()
    settings.beginGroup("running_tasks")
    settings.setValue(task_name, status)
    settings.endGroup()
    settings.sync()


def get_task_status(task_name: str) -> str:
    """
    Retrieve the status of a specified task from QGIS settings.

    Args:
        task_name (str): The name of the task whose status is to be retrieved.

    Returns:
        str: The status of the task. If the task does not exist, returns "does not exist".
    """
    settings = get_qsettings()
    settings.beginGroup("running_tasks")
    task_status = settings.value(task_name, defaultValue="does not exist")
    settings.endGroup()
    return task_status


def remove_task_from_running_queue(task_name: str) -> None:
    """
    Removes a task from the running queue in QGIS settings.

    This function accesses the QGIS settings, navigates to the "running_tasks" group,
    and removes the specified task by its name. After making the changes, it ensures
    the settings are synchronized.

    Args:
        task_name (str): The name of the task to be removed from the running queue.

    Returns:
        None
    """
    settings = get_qsettings()
    settings.beginGroup("running_tasks")
    settings.remove(task_name)
    settings.endGroup()
    settings.sync()


def task_is_running(task_name: str) -> bool:
    """
    Check if a task with the given name is currently running.

    Args:
        task_name (str): The name of the task to check.

    Returns:
        bool: True if the task is running, False otherwise.
    """
    if get_task_status(task_name) == "does not exist":
        return False
    return True


def get_authentification_information(settings: QSettings, connection_name: str) -> dict:
    """
    Retrieves authentication information from the given settings for the specified connection name.

    Parameters:
    - settings (QSettings): The QSettings object containing the authentication settings.
    - connection_name (str): The name of the connection for which to retrieve the authentication information.

    Returns:
    - dict: A dictionary containing the authentication information with the following keys:
        - "warehouse" (str): The name of the warehouse.
        - "account" (str): The name of the Snowflake account.
        - "database" (str): The name of the Snowflake database.
        - "username" (str): The username for the Snowflake connection.
        - "connection_type" (str): The type of the Snowflake connection.
        - "password" (str): The password for the Snowflake connection.
    """
    auth_info = {}
    settings.beginGroup(f"connections/{connection_name}")
    auth_info["warehouse"] = settings.value("warehouse", defaultValue="")
    auth_info["account"] = settings.value("account", defaultValue="")
    auth_info["database"] = settings.value("database", defaultValue="")
    auth_info["username"] = settings.value("username", defaultValue="")
    auth_info["connection_type"] = settings.value("connection_type", defaultValue="")
    auth_info["password"] = settings.value("password", defaultValue="")
    auth_info["config_id"] = settings.value("config_id", defaultValue="")
    auth_info["password_encrypted"] = settings.value(
        "password_encrypted", defaultValue=False
    )

    if type(auth_info["password_encrypted"]) is str:
        if auth_info["password_encrypted"].lower() == "true":
            auth_info["password_encrypted"] = True
        else:
            auth_info["password_encrypted"] = False

    if auth_info["password_encrypted"]:
        encrypted_credentials = get_encrypted_credentials(
            settings.value("config_id", defaultValue="")
        )
        auth_info["username"] = encrypted_credentials["username"]
        auth_info["password"] = encrypted_credentials["password"]
    auth_info["private_key_file"] = settings.value(
        "private_key_file", defaultValue=""
    )
    auth_info["key_passphrase"] = settings.value(
        "key_passphrase", defaultValue=""
    )
    role = settings.value("role", defaultValue="")
    if role != "":
        auth_info["role"] = role
    settings.endGroup()

    return auth_info


def get_qsettings() -> QSettings:
    """
    Returns a QSettings object for the Snowflake QGIS plugin.

    Returns:
        QSettings: The QSettings object for the Snowflake QGIS plugin.
    """
    return QSettings(
        QSettings.Format.IniFormat, QSettings.Scope.UserScope, "Snowflake", "SF_QGIS_PLUGIN"
    )


# Plugin preference: show experimental Cortex Ask / Map brief toolbar actions.
# Default True keeps current behaviour; set show_cortex_tools=false to hide them
# (e.g. for a bundled install that wants a leaner UI).
_SHOW_CORTEX_TOOLS_KEY = "show_cortex_tools"


def show_cortex_tools_enabled() -> bool:
    """Return whether experimental Cortex toolbar actions should be shown.

    Defaults to True. Maintainers / packagers can set
    ``show_cortex_tools=false`` under the Snowflake/SF_QGIS_PLUGIN settings
    group without changing the default for existing users.
    """
    settings = get_qsettings()
    value = settings.value(_SHOW_CORTEX_TOOLS_KEY, defaultValue=True)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off")
    return bool(value)


def write_to_log(string_to_write: str) -> None:
    """
    Writes the given string to a log file.

    Parameters:
        string_to_write (str): The string to be written to the log file.

    Returns:
        None
    """
    now = datetime.now()
    folder_path = "~/.sf_qgis_plugin"
    if not os.path.exists(folder_path):
        os.makedirs(folder_path)
    with open(
        f"{folder_path}/log.log",
        "a",
    ) as file:
        # Write data to the file
        file.write(f"{now} => {string_to_write}\n")


def remove_connection(settings: QSettings, connection_name: str) -> None:
    """
    Remove a connection from the settings.

    Parameters:
    - settings (QSettings): The QSettings object to remove the connection from.
    - connection_name (str): The name of the connection to remove.

    Returns:
    - None
    """
    # SNOW-4134146 / CWE-613: capture the QGIS auth-config ids before the
    # settings group is removed. The layer_authcfg id lets a persisted
    # authcfg= project token resolve back to this alias, and config_id holds
    # the encrypted credentials; both must be deleted so a surviving project
    # handle can no longer re-authenticate as the deleted connection.
    settings.beginGroup(f"connections/{connection_name}")
    layer_authcfg = settings.value(_LAYER_AUTHCFG_MAP_KEY, defaultValue="")
    credential_config_id = settings.value("config_id", defaultValue="")
    settings.endGroup()
    _forget_layer_authcfg(connection_name, layer_authcfg)

    settings.beginGroup(f"connections/{connection_name}")
    settings.remove("")
    settings.endGroup()
    settings.sync()

    # Best-effort removal of the auth-manager records; a missing/failed auth
    # manager must not block the settings deletion above.
    try:
        auth_manager = QgsApplication.authManager()
        for config_id in (layer_authcfg, credential_config_id):
            if config_id:
                auth_manager.removeAuthenticationConfig(config_id)
    except Exception as e:
        QgsMessageLog.logMessage(
            f"Failed to remove auth config for connection {connection_name}: {e}",
            "Snowflake Plugin",
            Qgis.MessageLevel.Warning,
        )

    # Deleting settings alone left the keep-alive Snowflake session cached in
    # SFConnectionManager. Purge it immediately so a surviving project handle
    # cannot reuse the deleted alias's role.
    try:
        from ..managers.sf_connection_manager import SFConnectionManager

        SFConnectionManager.get_instance().purge_connection(connection_name)
    except Exception as e:
        QgsMessageLog.logMessage(
            f"Failed to purge cached session for connection {connection_name}: {e}",
            "Snowflake Plugin",
            Qgis.MessageLevel.Warning,
        )


def connection_settings_exist(connection_name: str) -> bool:
    """Return ``True`` if a connection alias still has persisted QSettings.

    CWE-613: deleting a connection removes its ``connections/<name>`` QSettings
    group (see :func:`remove_connection`) but does not tear down the live
    keep-alive Snowflake session cached in ``SFConnectionManager``. This
    predicate lets the connection manager refuse to hand back a cached session
    whose backing configuration has been deleted, so a surviving project handle
    can no longer reuse it. A missing/empty ``connection_name`` or a connection
    group with no keys is treated as non-existent (fail closed).
    """
    if not connection_name:
        return False
    settings = get_qsettings()
    settings.beginGroup("connections")
    try:
        exists = connection_name in settings.childGroups()
    finally:
        settings.endGroup()
    return exists


def set_connection_settings(connection_settings: dict) -> None:
    """
    Configures and saves the connection settings for a Snowflake connection in QGIS.

    Args:
        connection_settings (dict): A dictionary containing the connection settings with the following keys:
            - name (str): The name of the connection.
            - warehouse (str): The Snowflake warehouse to use.
            - account (str): The Snowflake account identifier.
            - database (str): The Snowflake database to connect to.
            - username (str): The username for the Snowflake connection.
            - connection_type (str): The type of connection, e.g., "Default Authentication".
            - password (str, optional): The password for the Snowflake connection. Required if connection_type is "Default Authentication".

    Returns:
        None
    """
    settings = get_qsettings()
    settings.beginGroup(f"connections/{connection_settings['name']}")
    settings.setValue("warehouse", connection_settings["warehouse"])
    settings.setValue("account", connection_settings["account"])
    settings.setValue("database", connection_settings["database"])
    settings.setValue("username", connection_settings["username"])
    settings.setValue("connection_type", connection_settings["connection_type"])
    if "role" in connection_settings:
        settings.setValue("role", connection_settings["role"])
    if connection_settings["connection_type"] == "Default Authentication":
        # SNOW-3712079: when the encrypted (Configurations) tab is used no
        # plaintext password is provided; make sure any previously stored
        # cleartext password is removed rather than left behind in the INI.
        if connection_settings.get("password"):
            settings.setValue("password", connection_settings["password"])
        else:
            settings.remove("password")
    if connection_settings["connection_type"] == "Key Pair":
        settings.setValue(
            "private_key_file", connection_settings.get("private_key_file", "")
        )
        settings.setValue(
            "key_passphrase", connection_settings.get("key_passphrase", "")
        )
    settings.setValue("password_encrypted", connection_settings["password_encrypted"])
    if "config_id" in connection_settings:
        settings.setValue("config_id", connection_settings["config_id"])
    settings.endGroup()
    settings.sync()


def on_handle_error(title: str, message: str) -> None:
    """
    Displays a critical error message box with the given title and message.

    Args:
        title (str): The title of the error message box.
        message (str): The content of the error message.

    Returns:
        None
    """
    # Force PlainText: Snowflake / catalog error strings may reflect untrusted
    # identifiers (CWE-116). AutoText would render embedded HTML/UNC payloads.
    from qgis.PyQt.QtCore import Qt

    msg_box = QMessageBox(None)
    msg_box.setIcon(QMessageBox.Icon.Critical)
    msg_box.setWindowTitle(title)
    msg_box.setTextFormat(Qt.TextFormat.PlainText)
    msg_box.setText(message)
    msg_box.exec()


def on_handle_warning(title: str, message: str) -> None:
    """
    Displays a warning message box with the given title and message.

    Args:
        title (str): The title of the warning message box.
        message (str): The warning message to be displayed.

    Returns:
        None
    """
    from qgis.PyQt.QtCore import Qt

    msg_box = QMessageBox(None)
    msg_box.setIcon(QMessageBox.Icon.Warning)
    msg_box.setWindowTitle(title)
    msg_box.setTextFormat(Qt.TextFormat.PlainText)
    msg_box.setText(message)
    msg_box.exec()


# Minimum snowflake-connector-python version for a working SSL stack with
# current cryptography/pyOpenSSL. Keep in sync with skill/troubleshooting.md.
MIN_SNOWFLAKE_CONNECTOR_VERSION = "4.7.2"
SNOWFLAKE_CONNECTOR_PACKAGE = "snowflake-connector-python"
TROUBLESHOOTING_DOC_URL = (
    "https://github.com/snowflakedb/qgis-snowflake-connector/blob/main/"
    "skill/troubleshooting.md"
)


def _parse_version_tuple(version: str) -> tuple:
    """Parse a PEP 440-ish version into a comparable (major, minor, patch) tuple.

    Pre-release / local suffixes are ignored. Empty or unparseable strings
    yield ``(0, 0, 0)``.
    """
    if not version:
        return (0, 0, 0)
    parts = []
    for token in version.split(".")[:3]:
        digits = ""
        for ch in token:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def get_package_version(package_name: str):
    """Return the installed package version string, or ``None`` if missing."""
    import importlib.metadata

    try:
        return importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def check_package_installed(package_name) -> bool:
    """
    Checks if a given package is installed in the current Python environment.

    Args:
        package_name (str): The name of the package to check.

    Returns:
        bool: True if the package is installed, False otherwise.
    """
    return get_package_version(package_name) is not None


def check_install_package(package_name) -> bool:
    """Check whether *package_name* is installed.

    Previous versions attempted to auto-install missing packages via pip
    on the UI thread.  On macOS this could freeze QGIS entirely (see
    GitHub issue #114).  The function now only checks — callers should
    surface a user-visible message when it returns False.
    """
    return check_package_installed(package_name)


def check_install_snowflake_connector_package() -> bool:
    """Return True if snowflake-connector-python is installed at a usable version."""
    return snowflake_connector_dependency_status()[0] == "ok"


def snowflake_connector_dependency_status() -> tuple:
    """Classify the snowflake-connector-python dependency.

    Returns:
        tuple: ``(status, detail)`` where *status* is one of ``\"ok\"``,
        ``\"missing\"``, or ``\"too_old\"``, and *detail* is the installed
        version string (or ``None`` when missing).
    """
    version = get_package_version(SNOWFLAKE_CONNECTOR_PACKAGE)
    if version is None:
        return ("missing", None)
    if _parse_version_tuple(version) < _parse_version_tuple(
        MIN_SNOWFLAKE_CONNECTOR_VERSION
    ):
        return ("too_old", version)
    return ("ok", version)


def snowflake_connector_dependency_message(status: str, detail) -> str:
    """Build a user-facing message for a non-ok connector dependency status."""
    pin = f"{SNOWFLAKE_CONNECTOR_PACKAGE}>={MIN_SNOWFLAKE_CONNECTOR_VERSION}"
    if status == "missing":
        reason = (
            f"Required dependency {SNOWFLAKE_CONNECTOR_PACKAGE} is not installed."
        )
    elif status == "too_old":
        reason = (
            f"{SNOWFLAKE_CONNECTOR_PACKAGE} {detail} is below the minimum "
            f"supported version {MIN_SNOWFLAKE_CONNECTOR_VERSION}."
        )
    else:
        reason = f"Dependency check failed for {SNOWFLAKE_CONNECTOR_PACKAGE}."
    try:
        from .dependency_installer import manual_install_command

        command = manual_install_command()
    except Exception:  # nosec B110 - fall back to the generic command
        command = f"python -m pip install --upgrade \"{pin}\" cryptography pyopenssl"
    return (
        f"Snowflake Connector: {reason}\n"
        "Click 'Install dependencies' in the message bar (or Plugins > "
        "Snowflake Connector), or install manually with QGIS's own Python "
        "interpreter (on Windows, the OSGeo4W Shell):\n"
        f"  {command}\n"
        "Then restart QGIS.\n"
        f"Details: {TROUBLESHOOTING_DOC_URL}"
    )


def get_auth_information(connection_name: str) -> dict:
    """
    Retrieves authentication information for a given connection name from QGIS settings.

    Args:
        connection_name (str): The name of the connection for which to retrieve authentication information.

    Returns:
        dict: A dictionary containing the authentication information with the following keys:
            - "warehouse": The warehouse name.
            - "account": The account name.
            - "database": The database name.
            - "username": The username.
            - "connection_type": The type of connection.
            - "password": The password.
    """
    settings = get_qsettings()
    auth_info = {}
    settings.beginGroup(f"connections/{connection_name}")
    auth_info["warehouse"] = settings.value("warehouse", defaultValue="")
    auth_info["account"] = settings.value("account", defaultValue="")
    auth_info["database"] = settings.value("database", defaultValue="")
    auth_info["username"] = settings.value("username", defaultValue="")
    auth_info["connection_type"] = settings.value("connection_type", defaultValue="")
    auth_info["password_encrypted"] = settings.value(
        "password_encrypted", defaultValue=False
    )

    if type(auth_info["password_encrypted"]) is str:
        if auth_info["password_encrypted"].lower() == "true":
            auth_info["password_encrypted"] = True
        else:
            auth_info["password_encrypted"] = False

    auth_info["password"] = settings.value("password", defaultValue="")
    auth_info["config_id"] = settings.value("config_id", defaultValue="")
    if auth_info["password_encrypted"]:
        encrypted_credentials = get_encrypted_credentials(
            settings.value("config_id", defaultValue="")
        )
        auth_info["username"] = encrypted_credentials["username"]
        auth_info["password"] = encrypted_credentials["password"]
    auth_info["private_key_file"] = settings.value(
        "private_key_file", defaultValue=""
    )
    auth_info["key_passphrase"] = settings.value(
        "key_passphrase", defaultValue=""
    )
    role = settings.value("role", defaultValue="")
    if role != "":
        auth_info["role"] = role
    settings.endGroup()
    return auth_info


def get_connection_child_groups() -> list:
    """
    Retrieves the child groups under the "connections" group from QGIS settings.

    This function accesses the QGIS settings, navigates to the "connections" group,
    and retrieves all child groups within it. It then returns a list of these child
    groups.

    Returns:
        list: A list of child group names under the "connections" group.
    """
    settings = get_qsettings()
    settings.beginGroup("connections")
    root_groups = settings.childGroups()
    settings.endGroup()
    return root_groups


def decodeUri(uri: str) -> Dict[str, str]:
    """Breaks a provider data source URI into its component paths
    (e.g. file path, layer name).

    :param str uri: uri to convert
    :returns: dict of components as strings
    """
    supported_keys = [
        "connection_name",
        "authcfg",
        "sql_query",
        "schema_name",
        "table_name",
        "srid",
        "geom_column",
        "geometry_type",
        "geo_column_type",
        "primary_key",
        "load_all_rows",
        "single_geom_layer",
        "extent_mode",
        # Layer definition query / Query Builder expression (#138). Value is
        # percent-encoded so spaces and ``=`` cannot break the key= tokenizer.
        "filter",
    ]
    matches = re.findall(
        f"({'|'.join(supported_keys)})=(.*?) *?(?={'|'.join(supported_keys)}=|$)",
        uri,
        flags=re.DOTALL,
    )
    params = {key: value for key, value in matches}
    # SNOW-3712094: an authcfg= token is the redacted form of connection_name=.
    # Resolve it back to the alias for internal use; the alias is authoritative
    # so a stale connection_name= left in a hand-edited URI cannot override it.
    if params.get("authcfg"):
        resolved = resolve_authcfg_connection_name(params["authcfg"])
        if resolved:
            params["connection_name"] = resolved
    if "filter" in params:
        params["filter"] = unquote(params["filter"])
    return params


def encode_uri_filter_value(expression: str) -> str:
    """Percent-encode a layer filter expression for embedding in a URI."""
    return quote(expression or "", safe="")


def set_uri_filter(uri: str, expression: Optional[str]) -> str:
    """Return ``uri`` with ``filter=`` replaced or removed.

    The expression is percent-encoded so it cannot collide with other URI keys.
    """
    cleaned = re.sub(r"(?:^|\s)filter=[^\s]*", "", uri or "").strip()
    if not expression:
        return cleaned
    return f"{cleaned} filter={encode_uri_filter_value(expression)}".strip()


def get_path_nodes(path: str):
    """
    Extracts and returns the connection name, schema name, and table name from a given path.

    Args:
        path (str): The path string to be split and parsed.

    Returns:
        tuple: A tuple containing the connection name, schema name, and table name.
               If any of these components are not present in the path, their value will be None.
    """
    path_splitted = path.split("/")
    connection_name = path_splitted[2] if len(path_splitted) > 2 else None
    schema_name = path_splitted[3] if len(path_splitted) > 3 else None
    table_name = path_splitted[4] if len(path_splitted) > 4 else None

    return connection_name, schema_name, table_name


def get_encrypted_credentials(config_id: str) -> dict[str, str]:
    """
    Retrieves encrypted credentials from QGIS authentication manager.

    Args:
        config_id (str): The ID of the authentication configuration to load.

    Returns:
        dict[str, str]: A dictionary containing the encrypted credentials.
    """
    method_config = get_auth_method_config(config_id)
    return method_config.configMap()


def get_auth_method_config(config_id: str) -> QgsAuthMethodConfig:
    """
    Retrieves authentication method configuration from QGIS authentication manager.

    Args:
        config_id (str): The ID of the authentication configuration to load.

    Returns:
        QgsAuthMethodConfig: The authentication method configuration.
    """
    ensure_auth_master_password()
    auth_manager = QgsApplication.authManager()
    method_config = QgsAuthMethodConfig()
    auth_manager.loadAuthenticationConfig(config_id, method_config, True)
    return method_config


# --- SNOW-3712094: keep the connection alias out of persisted layer URIs -----
# The layer datasource URI is stored verbatim inside .qgs/.qgz/.qlr files. To
# avoid leaking the local connection alias (which enables a targeted
# confused-deputy on project open) we hide it behind a QGIS auth-config id.
# The auth DB is per-machine, so the id is meaningless on any other machine.
_LAYER_AUTHCFG_MAP_KEY = "layer_authcfg"

# In-process cache so later lookups never re-enter QgsAuthManager (which
# deadlocks if a QgsTask worker and the GUI thread both call it before the
# master password is cached).
_LAYER_AUTHCFG_BY_NAME = {}
_LAYER_AUTHCFG_BY_ID = {}
_AUTH_MASTER_PASSWORD_READY = False


def ensure_auth_master_password() -> bool:
    """Unlock the QGIS auth-DB master password on the calling thread.

    Must run on the GUI thread before any QgsTask can touch QgsAuthManager.
    After the first success, later calls are a no-op. Failures are swallowed
    so plugin startup / task construction never crash on an empty auth DB.
    """
    global _AUTH_MASTER_PASSWORD_READY
    if _AUTH_MASTER_PASSWORD_READY:
        return True
    try:
        auth_manager = QgsApplication.authManager()
        if auth_manager is None:
            return False
        is_set = getattr(auth_manager, "masterPasswordIsSet", None)
        if callable(is_set) and is_set():
            _AUTH_MASTER_PASSWORD_READY = True
            return True
        setter = getattr(auth_manager, "setMasterPassword", None)
        if not callable(setter):
            return False
        if setter(True):
            _AUTH_MASTER_PASSWORD_READY = True
            return True
        return False
    except Exception:
        return False


def _remember_layer_authcfg(connection_name: str, config_id: str) -> None:
    if connection_name and config_id:
        _LAYER_AUTHCFG_BY_NAME[connection_name] = config_id
        _LAYER_AUTHCFG_BY_ID[config_id] = connection_name


def _forget_layer_authcfg(connection_name: str, config_id: str = "") -> None:
    cached_id = _LAYER_AUTHCFG_BY_NAME.pop(connection_name, None)
    drop_id = config_id or cached_id
    if drop_id:
        _LAYER_AUTHCFG_BY_ID.pop(drop_id, None)


def get_or_create_connection_authcfg(connection_name: str):
    """Return a QGIS auth-config id whose config-map hides ``connection_name``.

    Reuses a previously created id (persisted under the connection's settings
    group) when possible. Returns ``None`` on any failure so callers can fall
    back to the legacy ``connection_name=`` token without breaking layer
    creation.
    """
    if not connection_name:
        return None
    cached = _LAYER_AUTHCFG_BY_NAME.get(connection_name)
    if cached:
        return cached
    try:
        settings = get_qsettings()
        settings.beginGroup(f"connections/{connection_name}")
        existing = settings.value(_LAYER_AUTHCFG_MAP_KEY, defaultValue="")
        settings.endGroup()

        ensure_auth_master_password()
        auth_manager = QgsApplication.authManager()
        if existing:
            # full=True so the encrypted config map (connection_name) is
            # actually loaded; otherwise probe.config(...) is empty and we would
            # never reuse the stored id, leaking a new auth config every call.
            probe = get_auth_method_config(existing)
            if probe.isValid() and probe.config("connection_name") == connection_name:
                _remember_layer_authcfg(connection_name, existing)
                return existing

        method_config = QgsAuthMethodConfig()
        method_config.setName(f"snowflakedb layer: {connection_name}")
        method_config.setMethod("Basic")
        method_config.setConfig("connection_name", connection_name)
        if not auth_manager.storeAuthenticationConfig(method_config):
            return None
        config_id = method_config.id()
        if not config_id:
            return None

        settings.beginGroup(f"connections/{connection_name}")
        settings.setValue(_LAYER_AUTHCFG_MAP_KEY, config_id)
        settings.endGroup()
        settings.sync()
        _remember_layer_authcfg(connection_name, config_id)
        return config_id
    except Exception:
        return None


def resolve_authcfg_connection_name(config_id: str):
    """Recover the connection alias hidden behind an auth-config id.

    Returns ``None`` when the id does not resolve (e.g. project opened on a
    different machine), which correctly prevents silent auto-connection.
    """
    if not config_id:
        return None
    cached = _LAYER_AUTHCFG_BY_ID.get(config_id)
    if cached:
        return cached
    try:
        ensure_auth_master_password()
        method_config = get_auth_method_config(config_id)
        if not method_config.isValid():
            return None
        name = method_config.config("connection_name") or None
        if name:
            _remember_layer_authcfg(name, config_id)
        return name
    except Exception:
        return None


def connection_uri_token(connection_name: str) -> str:
    """Return the connection token to embed in a persisted layer URI.

    Prefers the redacted ``authcfg=<id>`` form; falls back to the legacy
    ``connection_name=<alias>`` form when an auth config cannot be created.
    """
    config_id = get_or_create_connection_authcfg(connection_name)
    if config_id:
        return f"authcfg={config_id}"
    return f"connection_name={connection_name}"


def prompt_and_get_primary_key(context_information: dict, data_type: str) -> str:
    """Prompts the user to select a primary key for a table.

    If the data_type is not 'H3GEO' or 'H3', this function displays a dialog
    box allowing the user to choose a primary key from the table's columns.
    The columns are fetched using the `get_table_columns` helper function
    with the provided `context_information`.

    If the user confirms their selection (e.g., clicks "Ok"), the selected
    column name is returned as the primary key. If the user cancels or
    chooses to skip, or if the `data_type` is 'H3GEO' or 'H3', an empty
    string is returned, indicating no primary key has been set.

    Args:
        context_information: A dictionary containing contextual details,
            used by `get_table_columns` to fetch column names for the table.
        data_type: A string indicating the type of data. If this is
            'H3GEO' or 'H3', the primary key selection process is skipped.

    Returns:
        The name of the column selected as the primary key, or an empty
        string if no primary key is selected or the process is skipped.
    """
    from ..helpers.data_base import (
        check_column_has_duplicates,
        get_declared_primary_key,
        get_table_columns,
    )
    from ..helpers.messages import get_set_primary_key_message_box

    primary_key = ""
    if data_type not in ["H3GEO", "H3"]:
        # C4: if the table has a single-column PK declared in Snowflake,
        # use it directly instead of prompting. Composite PKs and tables
        # with no PK still fall through to the interactive dialog.
        # Snowflake PKs are informational (not enforced), so verify there
        # are no duplicate values before silently auto-selecting; otherwise
        # fall through so the user sees the duplicate warning dialog.
        declared = get_declared_primary_key(context_information)
        if declared:
            try:
                declared_has_dupes = check_column_has_duplicates(
                    context_information, declared
                )
            except Exception:
                declared_has_dupes = True
            if not declared_has_dupes:
                return declared

        message_box_accept, primary_key_selected = get_set_primary_key_message_box(
            "Set Primary Key",
            (
                "Please set the primary key for the table.\nIf you click "
                '"Skip", the table will be loaded without a primary key.'
            ),
            get_table_columns(context_information),
        )

        if (
            message_box_accept == QMessageBox.StandardButton.Ok
            and primary_key_selected
        ):
            try:
                has_dupes = check_column_has_duplicates(
                    context_information, primary_key_selected
                )
            except Exception:
                has_dupes = False

            if has_dupes:
                warn_result = QMessageBox.warning(
                    None,
                    "Duplicate Values Detected",
                    (
                        f'Column "{primary_key_selected}" contains duplicate '
                        "values and may not work correctly as a primary key.\n\n"
                        "Use it anyway?"
                    ),
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if warn_result == QMessageBox.StandardButton.Yes:
                    primary_key = primary_key_selected
                # else: primary_key stays "" (no PK)
            else:
                primary_key = primary_key_selected

    return primary_key
