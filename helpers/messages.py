from enum import Enum

from qgis.PyQt import QtWidgets

# from PyQt5 import QWidget
from qgis.PyQt.QtWidgets import QMessageBox


class LargeDatasetChoice(Enum):
    CANCEL = 0
    SAMPLE = 1
    LOAD_ALL = 2
    # Spatial oversized-table dialog (#135 / #137).
    SAMPLE_EXTENT = 3
    EXTENT_MODE = 4


def get_proceed_cancel_message_box(title: str, text: str) -> int:
    message_box = QtWidgets.QMessageBox()

    message_box.setWindowTitle(title)
    message_box.setText(text)

    proceed_button = message_box.addButton("Proceed", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
    cancel_button = message_box.addButton("Cancel", QtWidgets.QMessageBox.ButtonRole.RejectRole)

    message_box.exec()

    if message_box.clickedButton() == proceed_button:
        return QtWidgets.QMessageBox.StandardButton.Ok
    elif message_box.clickedButton() == cancel_button:
        return QtWidgets.QMessageBox.StandardButton.Cancel


def get_large_dataset_choice(
    title: str, text: str, *, spatial: bool = True
) -> LargeDatasetChoice:
    """Shows the oversized-dataset dialog.

    When ``spatial`` is True (default), offers four choices:
    - LargeDatasetChoice.SAMPLE_EXTENT (default) — sample inside the map view
    - LargeDatasetChoice.EXTENT_MODE — live map-extent loading
    - LargeDatasetChoice.LOAD_ALL — load the full dataset
    - LargeDatasetChoice.CANCEL

    When ``spatial`` is False (attribute-only tables), offers the classic
    three-button dialog returning SAMPLE / LOAD_ALL / CANCEL.
    """
    message_box = QtWidgets.QMessageBox()
    message_box.setWindowTitle(title)
    message_box.setText(text)

    if spatial:
        sample_extent_button = message_box.addButton(
            "Load sample of visible extent",
            QtWidgets.QMessageBox.ButtonRole.AcceptRole,
        )
        extent_mode_button = message_box.addButton(
            "Load with live map-extent loading",
            QtWidgets.QMessageBox.ButtonRole.ActionRole,
        )
        load_all_button = message_box.addButton(
            "Load all rows", QtWidgets.QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_button = message_box.addButton(
            "Cancel", QtWidgets.QMessageBox.ButtonRole.RejectRole
        )
        message_box.setDefaultButton(sample_extent_button)
        message_box.exec()
        clicked = message_box.clickedButton()
        if clicked == sample_extent_button:
            return LargeDatasetChoice.SAMPLE_EXTENT
        if clicked == extent_mode_button:
            return LargeDatasetChoice.EXTENT_MODE
        if clicked == load_all_button:
            return LargeDatasetChoice.LOAD_ALL
        if clicked == cancel_button:
            return LargeDatasetChoice.CANCEL
        return LargeDatasetChoice.CANCEL

    sample_button = message_box.addButton(
        "Load sample", QtWidgets.QMessageBox.ButtonRole.AcceptRole
    )
    load_all_button = message_box.addButton(
        "Load all rows", QtWidgets.QMessageBox.ButtonRole.DestructiveRole
    )
    cancel_button = message_box.addButton(
        "Cancel", QtWidgets.QMessageBox.ButtonRole.RejectRole
    )

    message_box.setDefaultButton(sample_button)
    message_box.exec()

    clicked = message_box.clickedButton()
    if clicked == sample_button:
        return LargeDatasetChoice.SAMPLE
    if clicked == load_all_button:
        return LargeDatasetChoice.LOAD_ALL
    if clicked == cancel_button:
        return LargeDatasetChoice.CANCEL
    return LargeDatasetChoice.CANCEL


def large_spatial_dataset_dialog_text(limit_thousands: int, canvas_available: bool) -> str:
    """Body text for the four-button oversized spatial-table dialog."""
    sample_note = (
        f'"Load sample of visible extent" loads a random sample of up to '
        f"{limit_thousands} thousand rows inside the current map view "
        "(ST_INTERSECTS + SAMPLE). Panning or zooming re-samples the new view."
    )
    if not canvas_available:
        sample_note = (
            f'"Load sample of visible extent" will fall back to a whole-table '
            f"random sample of up to {limit_thousands} thousand rows because "
            "no map canvas extent is available."
        )
    return (
        "The dataset is too large to load wholesale.\n\n"
        f"{sample_note}\n\n"
        '"Load with live map-extent loading" fetches only features in the '
        "visible map area on every pan/zoom (with a per-request row cap).\n\n"
        '"Load all rows" loads the full dataset '
        "(this may be slow and memory-intensive)."
    )


def canvas_extent_available() -> bool:
    """True when the QGIS map canvas has a usable extent."""
    try:
        from qgis.utils import iface

        if iface is None:
            return False
        canvas = iface.mapCanvas()
        if canvas is None:
            return False
        extent = canvas.extent()
        return extent is not None and not extent.isEmpty() and not extent.isNull()
    except Exception:
        return False


def get_cancel_or_load_all_message_box(title: str, text: str) -> LargeDatasetChoice:
    """Shows a two-option dialog returning CANCEL or LOAD_ALL.

    Used in flows where sampling is not available (e.g. arbitrary SQL queries),
    so the user only chooses between cancelling or loading the full result set.
    """
    message_box = QtWidgets.QMessageBox()
    message_box.setWindowTitle(title)
    message_box.setText(text)

    load_all_button = message_box.addButton(
        "Load all rows", QtWidgets.QMessageBox.ButtonRole.AcceptRole
    )
    cancel_button = message_box.addButton(
        "Cancel", QtWidgets.QMessageBox.ButtonRole.RejectRole
    )

    message_box.setDefaultButton(cancel_button)
    message_box.exec()

    clicked = message_box.clickedButton()
    if clicked == load_all_button:
        return LargeDatasetChoice.LOAD_ALL
    return LargeDatasetChoice.CANCEL


def get_set_primary_key_message_box(
    title: str, text: str, combo_box_options: list[tuple[str]]
) -> tuple[int, str]:
    """
    Displays a message box prompting the user to select a primary key.

    Args:
        title (str): The title of the message box.
        text (str): The main text of the message box.
        combo_box_options (list[tuple[str]]): A list of tuples, where each tuple contains
            at least one string. The first element of each tuple is used as the display text
            in the combo box.

    Returns:
        tuple[int, str]: A tuple containing the result of the user's action
        (QMessageBox.Ok or QMessageBox.Cancel) and the selected combo box text.

    Raises:
        ValueError: If combo_box_options is not a list of tuples with at least one string element.
    """
    if not isinstance(combo_box_options, list) or not all(
        isinstance(option, tuple) and len(option) > 0 and isinstance(option[0], str)
        for option in combo_box_options
    ):
        raise ValueError(
            "combo_box_options must be a list of tuples, where each tuple contains at least one string."
        )

    message_box = QtWidgets.QMessageBox()

    message_box.setWindowTitle(title)
    message_box.setText(text)

    combo_box = QtWidgets.QComboBox()
    for option_tuple in combo_box_options:
        combo_box.addItem(option_tuple[0])

    grid_layout = message_box.layout()
    if grid_layout:
        grid_layout.addWidget(combo_box, 1, 1)

    proceed_button = message_box.addButton("Proceed", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
    skip_button = message_box.addButton("Skip", QtWidgets.QMessageBox.ButtonRole.RejectRole)

    message_box.exec()

    clicked_button = None
    if message_box.clickedButton() == proceed_button:
        clicked_button = QtWidgets.QMessageBox.StandardButton.Ok
    elif message_box.clickedButton() == skip_button:
        clicked_button = QtWidgets.QMessageBox.StandardButton.Cancel

    return clicked_button, combo_box.currentText()


def create_reporting_error_message_box_for_query(
    parent: QtWidgets.QWidget, title: str, error_message: str, query_uuid: str
) -> None:
    link = "https://github.com/snowflakedb/qgis-snowflake-plugin/issues"
    message = f"Please report this issue to the <a href='{link}'>QGIS repo</a>."
    f" Add query id to description: {query_uuid}"
    f"<br>{error_message}"
    QMessageBox.critical(parent, title, message, QMessageBox.StandardButton.Ok)
