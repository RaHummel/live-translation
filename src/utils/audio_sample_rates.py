import logging
import math
from dataclasses import replace
from typing import Mapping

import sounddevice

from config.model.config_models import UserConfig
from constants import OUTPUT_SAMPLE_RATE, OutputMethod, Provider
from utils.audio_devices import get_audio_device, list_audio_device_variants

LOGGER = logging.getLogger(__name__)

_STT_SAMPLE_RATES = {
    Provider.AWS: (16000, 48000, 44100, 32000, 22050, 8000),
    Provider.GOOGLE: (16000, 48000, 44100, 32000, 8000),
}
_TTS_SAMPLE_RATES = {
    Provider.AWS: (16000, 8000),
    Provider.GOOGLE: (16000, 8000),
}
_WEBRTC_SOURCE_SAMPLE_RATES = (48000, 24000, 16000, 12000, 8000)


def resolve_automatic_sample_rates(config: UserConfig) -> UserConfig:
    """Return a copy with microphone and TTS rates selected for automatic mode."""
    if not config.automatic_sample_rates:
        return config

    provider = config.translator_settings.translator
    supported_rates = _STT_SAMPLE_RATES.get(provider)
    if supported_rates is None:
        raise ValueError(f'Cannot select automatic sample rates for unsupported provider "{provider}".')

    selected_device = get_audio_device(config.input_settings.input_device_index, 'input')
    device_variants = [
        device for device in list_audio_device_variants('input') if device['name'] == selected_device['name']
    ]
    device_variants.sort(key=_input_latency)
    if not device_variants:
        device_variants = [selected_device]

    max_channels = max(int(device['max_input_channels']) for device in device_variants)
    if config.input_settings.input_channels > max_channels:
        raise ValueError(
            f'Input device "{selected_device["name"]}" supports {max_channels} channels, '
            f'but {config.input_settings.input_channels} were requested.'
        )
    tts_rates = _TTS_SAMPLE_RATES.get(provider)
    if tts_rates is None:
        raise ValueError(f'Cannot select an automatic TTS sample rate for provider "{provider}".')
    output_rate = OUTPUT_SAMPLE_RATE if OUTPUT_SAMPLE_RATE in tts_rates else tts_rates[0]

    output = config.output_settings
    source_audio_enabled = output.include_source_audio and (
        output.output_method == OutputMethod.WEBRTC
        or (output.output_method == OutputMethod.MUMBLE and not output.mumble_settings.use_custom_server)
    )
    rates_to_try = list(supported_rates)
    if source_audio_enabled:
        if output.output_method == OutputMethod.MUMBLE:
            from pymumble_py3.constants import PYMUMBLE_SAMPLERATE

            rates_to_try = [PYMUMBLE_SAMPLERATE]
        elif output.output_method == OutputMethod.WEBRTC:
            rates_to_try = [rate for rate in rates_to_try if rate in _WEBRTC_SOURCE_SAMPLE_RATES]

    failures: list[str] = []
    attempted_rates: set[int] = set()
    for device in device_variants:
        if config.input_settings.input_channels > device['max_input_channels']:
            continue
        default_rate = device.get('default_samplerate')
        device_rates = []
        if (
            not isinstance(default_rate, bool)
            and isinstance(default_rate, (int, float))
            and math.isfinite(default_rate)
            and default_rate > 0
        ):
            rounded_rate = round(default_rate)
            if rounded_rate in rates_to_try:
                device_rates.append(rounded_rate)
        device_rates.extend(rate for rate in rates_to_try if rate not in device_rates)

        for rate in device_rates:
            attempted_rates.add(rate)
            try:
                sounddevice.check_input_settings(
                    device=device['index'],
                    channels=config.input_settings.input_channels,
                    dtype='int16',
                    samplerate=rate,
                )
            except sounddevice.PortAudioError as error:
                failures.append(f'{device["host_api_name"] or "audio backend"} at {rate} Hz: {error}')
                continue

            LOGGER.info(
                'Using input device "%s" through %s at %s Hz (reported low latency: %s s).',
                selected_device['name'],
                device['host_api_name'] or 'audio backend',
                rate,
                device.get('default_low_latency'),
            )
            return replace(
                config,
                input_settings=replace(
                    config.input_settings,
                    input_device_index=device['index'],
                    input_sample_rate=rate,
                ),
                output_settings=replace(config.output_settings, output_sample_rate=output_rate),
            )

    attempted = ', '.join(str(rate) for rate in sorted(attempted_rates)) or 'none'
    details = f' Details: {failures[0]}' if failures else ''
    raise ValueError(
        f'No compatible input sample rate was found for "{selected_device["name"]}" '
        f'({attempted} Hz tried).{details} Disable automatic sample rates to configure the rates manually.'
    )


def _input_latency(device: Mapping) -> float:
    latency = device.get('default_low_latency')
    if isinstance(latency, bool) or not isinstance(latency, (int, float)) or not math.isfinite(latency) or latency < 0:
        return math.inf
    return latency
