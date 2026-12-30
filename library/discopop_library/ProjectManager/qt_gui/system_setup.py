# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The window "Set Up System": the devices the prediction assumes, as a drawing, and the values of the selected one.
Everything is a draft (``services/system_setup.py``) until it is saved, for the user or for the project."""

import math
from typing import Callable, Dict, Optional

import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QLineEdit, QRadioButton, QScrollArea, QVBoxLayout, QWidget

from discopop_library.ProjectManager.qt_gui import dialogs, widgets
from discopop_library.ProjectManager.qt_gui.measurement_review import (
    MEASURE,
    MEASURE_TIP,
    MEASURING,
    FormulasWindow,
    measure_and_review,
)
from discopop_library.ProjectManager.qt_gui.system_diagram import SystemDiagram
from discopop_library.ProjectManager.services.computer_measurement import ComputerMeasurement, Decision
from discopop_library.ProjectManager.services.system_setup import (
    CONNECTION_FIELDS,
    GPU_FIELDS,
    HOST_FIELDS,
    PROJECT,
    USER,
    Field,
    SystemSetup,
    SystemStoreError,
)

_TITLE = "Set Up System"
GPU_NOTE = (
    "The prediction selects suggestions for the CPU only at the moment: the estimates for a GPU are just listed in its "
    "output. The values of a GPU are not measured."
)
NOT_MEASURED = "Not measured yet: these are default values. The next prediction measures this computer."
EDITED = "Entered by hand."
HAS_FORMULAS = (
    "The prediction uses the measured formulas for the overhead of parallel loops, which also depend on the size of a "
    "loop, instead of the values above. Values entered by hand replace the formulas."
)
NO_FORMULAS = "The prediction uses the values above, as there are no formulas for this number of threads."


def _format(value: Optional[float]) -> str:
    """Without losing digits: an unchanged text has to give the stored value."""
    if value is None or math.isnan(value):
        return ""
    return str(int(value)) if value.is_integer() else repr(value)


def _parse(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return math.nan


class SystemSetupDialog(QDialog):
    """A non-modal window, deleted when it is closed."""

    def __init__(
        self,
        setup: SystemSetup,
        on_saved: Callable[[], object],
        is_busy: Callable[[], bool],
        log: Callable[[str], object],
        parent: QWidget,
    ) -> None:
        """``is_busy``: whether something runs whose measurements this one would disturb, and vice versa; ``log``: gets
        the text for the console."""
        super().__init__(parent)
        self.setup = setup
        self._on_saved = on_saved
        self._is_busy = is_busy
        self._log = log
        self.device = setup.draft.host_id  # the selected one
        self._measuring = False
        self._no_models = ""  # why the last measurement found no formulas
        self.setWindowTitle(_TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowFlag(Qt.WindowType.Window)
        self.resize(980, 660)

        self.scope_radios = {
            USER: QRadioButton("My settings (all projects)"),
            PROJECT: QRadioButton("This project only"),
        }
        for scope, radio in self.scope_radios.items():
            radio.clicked.connect(lambda _checked=False, scope=scope: self._select_scope(scope))
        self.path_label = widgets.caption_label("")
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.diagram = SystemDiagram()
        self.diagram.selected.connect(self.select)
        self.add_button = widgets.create_button("Add GPU", self._add)

        self.edits: Dict[Field, QLineEdit] = {}
        self.threads_label = widgets.heading_label("")
        self.origin_label = widgets.caption_label("")
        self.formulas_label = widgets.caption_label("")
        self.formulas_label.setWordWrap(True)
        self.measure_button = widgets.create_button(MEASURE, self._start_measurement)
        self.measure_button.setToolTip(MEASURE_TIP)
        self.host_card = widgets.FormSection("Host CPU")
        self.host_card.add_row("Threads:", self.threads_label, "Follows the Threads setting of the measurement.")
        self._add_fields(self.host_card, HOST_FIELDS)
        self.host_card.add_widget(self.origin_label)
        self.host_card.add_widget(self.formulas_label)
        self.show_formulas_button = widgets.create_button(
            "Show Formulas…",
            self._show_formulas,
            tooltip="Shows the accepted formulas and the measured values as plots",
        )
        self.host_card.add_widget(widgets.hbox(self.measure_button, self.show_formulas_button, None))

        self.enabled_check = QCheckBox("Use this device")
        self.enabled_check.clicked.connect(self._set_enabled)
        self.name_edit = QLineEdit()
        self.name_edit.textEdited.connect(self._set_name)
        self.duplicate_button = widgets.create_button("Duplicate", lambda: self._add(self.device))
        self.remove_button = widgets.create_button("Remove", self._remove)
        self.gpu_card = widgets.FormSection("GPU")
        self.gpu_card.add_widget(self.enabled_check, GPU_NOTE)
        self.gpu_card.add_row("Name:", self.name_edit, stretch_field=True)
        self._add_fields(self.gpu_card, GPU_FIELDS)
        self.gpu_card.add_widget(widgets.hbox(self.duplicate_button, self.remove_button, None))
        self.connection_card = widgets.FormSection("Connection to the Host")
        self._add_fields(self.connection_card, CONNECTION_FIELDS)

        self.slowdown_edit = QLineEdit()
        self.slowdown_edit.setMaximumWidth(140)
        self.slowdown_edit.textEdited.connect(self._set_slowdown)
        slowdown_card = widgets.FormSection("This Program")
        slowdown_card.add_row(
            "Hotspot slowdown:",
            self.slowdown_edit,
            "How much longer a run with the hotspot instrumentation takes than the optimized program. It depends on "
            "the program and is always stored in the project.",
        )

        self.error_label = widgets.error_label("")
        self.save_button = widgets.primary_button("Save", self._save)
        self.close_button = widgets.create_button("Close", self._close)

        properties = QWidget()
        properties.setLayout(widgets.vbox(self.host_card, self.gpu_card, self.connection_card, None, spacing=8))
        area = QScrollArea()
        area.setObjectName(widgets.CLEAR_SCROLL_NAME)
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setMinimumWidth(400)
        area.setWidget(properties)
        left = widgets.vbox(self.diagram, widgets.hbox(self.add_button, None), slowdown_card, spacing=8)
        left.setStretch(0, 1)
        columns = widgets.hbox(left, area, spacing=12)
        columns.setStretch(0, 1)
        columns.setStretch(1, 1)
        layout = QVBoxLayout(self)
        layout.setSpacing(widgets.CARD_SPACING)
        layout.addLayout(widgets.hbox(*self.scope_radios.values(), None, spacing=20))
        layout.addWidget(self.path_label)
        layout.addLayout(columns, 1)
        layout.addWidget(self.error_label)
        layout.addLayout(widgets.hbox(None, self.save_button, self.close_button))
        for button in (
            self.add_button,
            self.measure_button,
            self.show_formulas_button,
            self.duplicate_button,
            self.remove_button,
            self.close_button,
        ):
            button.setAutoDefault(False)
        self.save_button.setDefault(True)
        self.show_setup(setup)

    def _add_fields(self, card: widgets.FormSection, fields: "tuple[Field, ...]") -> None:
        for field in fields:
            edit = QLineEdit()
            edit.setMaximumWidth(140)
            edit.textEdited.connect(lambda text, field=field: self._set_value(field, text))
            self.edits[field] = edit
            card.add_row(field.label + ":", edit, field.hint)

    # --- showing ---

    def show_setup(self, setup: SystemSetup) -> None:
        self.setup = setup
        self.scope_radios[setup.scope].setChecked(True)
        self.slowdown_edit.setText(_format(setup.slowdown))
        self.select(self.device)

    def select(self, device_id: int) -> None:
        """Show the values of a device, of the host if there is no such device."""
        draft = self.setup.draft
        self.device = device_id if device_id in draft.device_ids else draft.host_id
        is_host = self.device == draft.host_id
        self.host_card.setVisible(is_host)
        self.gpu_card.setVisible(not is_host)
        self.connection_card.setVisible(not is_host)
        for field in draft.get_fields(self.device):
            self.edits[field].setText(_format(draft.get(self.device, field)))
        self.threads_label.setText(str(draft.threads))
        self.enabled_check.setChecked(draft.is_enabled(self.device))
        self.name_edit.setText(draft.get_name(self.device))
        self._update()

    def _update(self) -> None:
        """After a change of the draft: everything but the fields, one of which may be edited."""
        draft = self.setup.draft
        self.diagram.show_system(draft, self.device)
        host = draft.host_values
        if host is None:
            self.origin_label.setText(NOT_MEASURED)
        elif host.get("compiler") is None:
            self.origin_label.setText(EDITED)
        else:
            self.origin_label.setText(f"Measured on this computer ({host['compiler'] or 'unknown compiler'}).")
        if draft.has_loop_models:
            self.formulas_label.setText(HAS_FORMULAS)
        else:
            self.formulas_label.setText(NO_FORMULAS + (f"\n{self._no_models}" if self._no_models else ""))
        self.path_label.setText("Stored in " + self.setup.get_path())
        errors = self.setup.get_errors()
        self.error_label.setText("\n".join(errors))
        self.error_label.setVisible(bool(errors))
        self.save_button.setEnabled(not errors and self.setup.is_modified and not self._measuring)
        self.show_formulas_button.setVisible(draft.loop_models is not None)
        self.measure_button.setEnabled(not self._measuring)
        self.measure_button.setText(MEASURING if self._measuring else MEASURE)

    # --- changes ---

    def _select_scope(self, scope: str) -> None:
        self.setup.select_scope(scope)
        self.select(self.device)

    def _set_value(self, field: Field, text: str) -> None:
        self.setup.draft.set(self.device, field, _parse(text))
        self._update()

    def _set_slowdown(self, text: str) -> None:
        self.setup.slowdown = _parse(text)
        self._update()

    def _set_enabled(self, enabled: bool) -> None:
        self.setup.draft.set_enabled(self.device, enabled)
        self._update()

    def _set_name(self, name: str) -> None:
        self.setup.draft.set_name(self.device, name)
        self._update()

    def _add(self, template: Optional[int] = None) -> None:
        self.select(self.setup.draft.add_gpu(template))

    def _remove(self) -> None:
        self.setup.draft.remove(self.device)
        self.select(self.setup.draft.host_id)

    def _show_formulas(self) -> None:
        loop_models = self.setup.draft.loop_models
        if loop_models is not None:
            FormulasWindow(loop_models, self).show()

    def _start_measurement(self) -> None:
        if self._is_busy():
            dialogs.show_error(self, _TITLE, "Wait until the running prediction, measurement or search has ended.")
            return
        self._measuring = True
        self._update()
        # the drafts of both scopes describe this computer, the one selected now gets the values
        draft = self.setup.draft

        def end(measurement: Optional[ComputerMeasurement], decision: Optional[Decision], error: str) -> None:
            self._measuring = False
            if measurement is not None and measurement.loop_models is None:
                decision, self._no_models = Decision(measurement.values), measurement.problem
            if decision is not None:
                draft.apply(decision)
            self.select(self.device)
            if error:
                dialogs.show_error(self, _TITLE, "This computer could not be measured: " + error)

        measure_and_review(self, draft.threads, draft.system, self._log, end)

    def _save(self) -> None:
        try:
            setup = self.setup.save()
        except (SystemStoreError, OSError) as error:
            dialogs.show_error(self, _TITLE, str(error))
            return
        self.show_setup(setup)
        self._on_saved()

    def _close(self) -> None:
        self.close()

    @property
    def can_be_replaced(self) -> bool:
        return not self.setup.is_modified and not self._measuring


def open_system_setup(
    parent: QWidget,
    dot_dp: str,
    threads: int,
    on_saved: Callable[[], object],
    is_busy: Callable[[], bool],
    log: Callable[[str], object],
    window: Optional[SystemSetupDialog],
) -> Optional[SystemSetupDialog]:
    """``window``, the one opened before, is used again; changes which are not saved yet are kept."""
    is_open = window is not None and shiboken6.isValid(window) and window.isVisible()
    if window is None or not is_open or window.can_be_replaced:
        try:
            setup = SystemSetup(dot_dp, threads)
        except SystemStoreError as error:
            dialogs.show_error(parent, _TITLE, str(error))
            return window if is_open else None
        if window is None or not is_open:
            window = SystemSetupDialog(setup, on_saved, is_busy, log, parent)
            window.show()
            return window
        window.show_setup(setup)
    window.raise_()
    window.activateWindow()
    return window
