from typing import Iterable, Mapping

from PySide6.QtWidgets import QComboBox

from utils.audio_devices import DeviceKind, preferred_device_index


def select_device_in_combo(
    combo: QComboBox, device_index: int | None, device_name: str | None, kind: DeviceKind | None = None
) -> None:
    """Select a device in combo by index (data), then by the visible entry of the same device, then by name."""
    if device_index is not None:
        idx = combo.findData(device_index)
        if idx < 0 and kind is not None:
            # The configured entry may be hidden (e.g. MME while only WASAPI is shown); use the same device.
            idx = combo.findData(preferred_device_index(device_index, kind))
        if idx >= 0:
            combo.setCurrentIndex(idx)
            return
    if device_name:
        combo.setCurrentText(device_name)


def populate_device_combo(
    combo: QComboBox,
    devices: Iterable[Mapping],
    kind: DeviceKind,
    device_index: int | None,
    device_name: str | None,
    show_api: bool,
) -> None:
    """Fill combo with devices (host API appended if show_api) and keep the selected device if possible."""
    blocked = combo.blockSignals(True)
    try:
        combo.clear()
        for device in devices:
            label = device['name']
            if show_api and device.get('host_api_name'):
                label += f' ({device["host_api_name"]})'
            combo.addItem(label, device['index'])
        select_device_in_combo(combo, device_index, device_name, kind)
    finally:
        combo.blockSignals(blocked)
