import logging
import sys
from typing import Literal, Mapping

import sounddevice

LOGGER = logging.getLogger(__name__)

DeviceKind = Literal['input', 'output']

WASAPI = 'Windows WASAPI'
# Windows lists every physical device once per host API; the first available API wins in the simplified list.
HOST_API_PRIORITY = (WASAPI, 'Windows DirectSound', 'MME', 'Windows WDM-KS')
# MME truncates device names to 31 characters.
_MME_NAME_LENGTH = 31
# Virtual "default device" entries of MME and DirectSound; redundant once real devices are listed.
_PSEUDO_DEVICE_PREFIXES = ('microsoft sound mapper', 'primary sound capture driver', 'primary sound driver')


def _channel_key(kind: DeviceKind) -> str:
    return f'max_{kind}_channels'


def get_audio_device(device_index: int | None, kind: DeviceKind, *, allow_fallback: bool = True) -> Mapping:
    """Resolve a configured device index, falling back to the system default."""
    channel_key = _channel_key(kind)
    if device_index is not None:
        try:
            device = dict(sounddevice.query_devices(device_index, kind))
            if int(device[channel_key]) > 0:
                device['index'] = device_index
                return device
        except ValueError, PortAudioError:
            if not allow_fallback:
                raise ValueError(f'The selected {kind} device {device_index} is no longer available.') from None
            LOGGER.warning('%s device with index %s not found. Falling back to default.', kind.title(), device_index)
        else:
            if not allow_fallback:
                raise ValueError(f'The selected {kind} device {device_index} has no {kind} channels.')
            LOGGER.warning(
                '%s device %s has no %s channels. Falling back to default.', kind.title(), device_index, kind
            )

    if not allow_fallback:
        raise ValueError(f'A concrete {kind} device index is required.')

    default_devices = sounddevice.default.device
    default_index = default_devices[0 if kind == 'input' else 1]
    if default_index is None or int(default_index) < 0:
        raise ValueError(f'No default {kind} audio device is available.')

    device = dict(sounddevice.query_devices(int(default_index), kind))
    if int(device[channel_key]) < 1:
        raise ValueError(f'Default {kind} audio device has no {kind} channels.')
    device['index'] = int(default_index)
    return device


def describe_audio_device(device: Mapping) -> str:
    host_api = sounddevice.query_hostapis(device['hostapi'])['name']
    return f'{device["name"]} (device {device["index"]}, {host_api})'


def check_input_device(device: Mapping, channels: int, rate: int) -> None:
    """Probe the capture format without opening a stream (WASAPI may resample via auto_convert)."""
    if channels > int(device['max_input_channels']):
        raise ValueError(
            f'Input device supports {device["max_input_channels"]} channels, but {channels} were requested.'
        )
    sounddevice.check_input_settings(
        device=device['index'],
        channels=channels,
        dtype='int16',
        samplerate=rate,
        extra_settings=wasapi_settings(device, rate),
    )


def list_audio_devices(kind: DeviceKind, *, all_apis: bool = True) -> list[Mapping]:
    """Return devices supporting *kind*, including channel and host API metadata.

    With ``all_apis=False`` on Windows, only the entry with the preferred host API is kept per physical device.
    """
    devices = _list_all_audio_devices(kind)
    if all_apis or sys.platform != 'win32':
        return devices
    return _preferred_entries(devices)


def preferred_device_index(device_index: int | None, kind: DeviceKind) -> int | None:
    """Map a (possibly hidden) device entry to the entry of the same physical device in the simplified list."""
    if device_index is None:
        return None
    if sys.platform != 'win32':
        return device_index
    devices = _list_all_audio_devices(kind)
    selected = next((device for device in devices if device['index'] == device_index), None)
    if selected is None:
        return None
    for device in _preferred_entries(devices):
        if _same_device(device['name'], selected['name']):
            return device['index']
    return None


def wasapi_settings(device: Mapping, rate: int):
    """Let Windows resample shared-mode WASAPI streams whose rate differs from the device mixer rate."""
    if sys.platform != 'win32' or _host_api_name(device) != WASAPI:
        return None
    if float(rate) == float(device['default_samplerate']):
        return None
    return sounddevice.WasapiSettings(auto_convert=True)


def _host_api_name(device: Mapping) -> str | None:
    if 'host_api_name' in device:
        return device['host_api_name']
    host_api = device.get('hostapi')
    if not isinstance(host_api, int):
        return None
    return sounddevice.query_hostapis(host_api).get('name')


def _api_rank(device: Mapping) -> int:
    name = device.get('host_api_name')
    return HOST_API_PRIORITY.index(name) if name in HOST_API_PRIORITY else len(HOST_API_PRIORITY)


def _normalize_name(name: str) -> str:
    return ' '.join(name.split()).casefold()


def _same_device(first: str, second: str) -> bool:
    a, b = _normalize_name(first), _normalize_name(second)
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    # Only a name cut off at the MME limit (trailing space stripped) may match as a prefix.
    return _MME_NAME_LENGTH - 1 <= len(shorter) <= _MME_NAME_LENGTH and longer.startswith(shorter)


def _preferred_entries(devices: list[Mapping]) -> list[Mapping]:
    """Keep one entry per physical device, preferring the host API order of HOST_API_PRIORITY."""
    groups: list[list[Mapping]] = []
    for device in devices:
        if _normalize_name(device['name']).startswith(_PSEUDO_DEVICE_PREFIXES):
            continue
        group = next((group for group in groups if _same_device(group[0]['name'], device['name'])), None)
        if group is None:
            groups.append([device])
        else:
            group.append(device)
    preferred = [min(group, key=_api_rank) for group in groups]
    return sorted(preferred, key=lambda device: device['index'])


def _list_all_audio_devices(kind: DeviceKind) -> list[Mapping]:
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
            }
        )

    return devices


def check_output_device(device: Mapping, channels: int, rate: int) -> None:
    """Probe the actual routed int16 stream, including unused channels below the highest index."""
    if channels > int(device['max_output_channels']):
        raise ValueError(
            f'Output device "{device["name"]}" supports {device["max_output_channels"]} channels, '
            f'but channel {channels} is configured.'
        )
    sounddevice.check_output_settings(
        device=device['index'],
        channels=channels,
        dtype='int16',
        samplerate=rate,
        extra_settings=wasapi_settings(device, rate),
    )


PortAudioError = sounddevice.PortAudioError
