import logging
import math
import sys
from typing import Literal, Mapping

import sounddevice

LOGGER = logging.getLogger(__name__)

DeviceKind = Literal['input', 'output']


def _channel_key(kind: DeviceKind) -> str:
    return f'max_{kind}_channels'


def get_audio_device(device_index: int | None, kind: DeviceKind) -> Mapping:
    """Resolve a configured device index, falling back to the system default."""
    channel_key = _channel_key(kind)
    if device_index is not None:
        try:
            device = dict(sounddevice.query_devices(device_index, kind))
            if int(device[channel_key]) > 0:
                device['index'] = device_index
                return device
        except ValueError, PortAudioError:
            LOGGER.warning('%s device with index %s not found. Falling back to default.', kind.title(), device_index)

    default_devices = sounddevice.default.device
    default_index = default_devices[0 if kind == 'input' else 1]
    if default_index is None or int(default_index) < 0:
        raise ValueError(f'No default {kind} audio device is available.')

    device = dict(sounddevice.query_devices(int(default_index), kind))
    if int(device[channel_key]) < 1:
        raise ValueError(f'Default {kind} audio device has no {kind} channels.')
    device['index'] = int(default_index)
    return device


def list_audio_device_variants(kind: DeviceKind) -> list[Mapping]:
    """Return every PortAudio endpoint for the requested direction."""
    channel_key = _channel_key(kind)
    host_apis = sounddevice.query_hostapis()
    devices: list[Mapping] = []

    for index, raw_device in enumerate(sounddevice.query_devices()):
        device = dict(raw_device)
        channels = int(device.get(channel_key, 0))
        if channels < 1:
            continue

        host_api_name = None
        host_api_index = device.get('hostapi')
        if isinstance(host_api_index, int) and 0 <= host_api_index < len(host_apis):
            host_api_name = host_apis[host_api_index].get('name')

        devices.append(
            {
                'name': device['name'],
                'index': index,
                channel_key: channels,
                'host_api_name': host_api_name,
                'default_samplerate': device.get('default_samplerate'),
                'default_low_latency': device.get(f'default_low_{kind}_latency'),
            }
        )

    return devices


def list_audio_devices(kind: DeviceKind, group_host_apis: bool = True) -> list[Mapping]:
    """Return selectable devices, optionally grouping Windows input endpoints by device name."""
    devices = list_audio_device_variants(kind)
    if kind != 'input' or sys.platform != 'win32' or not group_host_apis:
        return [_selectable_device(device, kind) for device in devices]

    def latency(device: Mapping) -> float:
        value = device.get('default_low_latency')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            return math.inf
        return value

    selected: dict[str, Mapping] = {}
    for device in devices:
        name = device['name']
        current = selected.get(name)
        if current is None or latency(device) < latency(current):
            selected[name] = device
    return [_selectable_device(device, kind) for device in selected.values()]


def _selectable_device(device: Mapping, kind: DeviceKind) -> Mapping:
    return {
        'name': device['name'],
        'index': device['index'],
        _channel_key(kind): device[_channel_key(kind)],
        'host_api_name': device['host_api_name'],
    }


PortAudioError = sounddevice.PortAudioError
