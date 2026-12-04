"""Builds the translation pipeline components (translator + sound outputs) from a ``UserConfig``.

Shared by the GUI (``TranslationController``) and the CLI (``main.run_cli_mode``) so both
create the components in exactly the same way.
"""

import logging
from dataclasses import replace
from typing import Callable, Dict, Iterable, Optional

from pymumble_py3.constants import PYMUMBLE_SAMPLERATE

from config.model.config_models import AWSSettings, LanguageSettings, UserConfig
from constants import SOURCE_AUDIO_CHANNEL, OutputMethod
from core.interfaces import LiveSoundOutput, SoundOutput, Translator
from core.translation_callbacks import TranslationCallbacks
from outputs.mumble import MumbleClient
from outputs.speaker import create_speaker_outputs
from outputs.webrtc import WebRTCOutput
from providers.aws import AWSTranslator
from providers.google import GoogleTranslator
from utils.language_names import source_audio_name

LOGGER = logging.getLogger(__name__)


def source_audio_enabled(config: UserConfig) -> bool:
    output = config.output_settings
    return output.include_source_audio and (
        output.output_method == OutputMethod.WEBRTC
        or (output.output_method == OutputMethod.MUMBLE and not output.mumble_settings.use_custom_server)
    )


def validate_audio_config(config: UserConfig, target_languages: Iterable[str]) -> bool:
    """Validate before connecting to servers or instantiating cloud clients; return original-only mode."""
    languages = list(target_languages)
    enabled = source_audio_enabled(config)
    if config.output_settings.include_source_audio and not enabled:
        LOGGER.warning('Original audio is inactive for speaker output and custom Mumble servers.')
    if not languages and not enabled:
        raise ValueError('Select at least one target language or enable original audio for local Mumble/WebRTC.')
    if enabled:
        provider = config.translator_settings.provider_settings()
        if provider is None or not isinstance(provider.source_language, str) or not provider.source_language.strip():
            raise ValueError('Select a source language for original audio.')
        if isinstance(config.input_settings.input_channels, bool) or config.input_settings.input_channels != 1:
            raise ValueError('Original audio requires a mono microphone. Set Input Channels to 1 in Advanced Settings.')
        rate = config.input_settings.input_sample_rate
        if config.output_settings.output_method == OutputMethod.MUMBLE:
            if rate != PYMUMBLE_SAMPLERATE:
                raise ValueError(
                    f'Mumble original audio requires {PYMUMBLE_SAMPLERATE} Hz input. '
                    'Disable automatic sample rates and set the input rate in Advanced Settings; '
                    'no resampling is performed.'
                )
        elif rate not in (8000, 12000, 16000, 24000, 48000):
            raise ValueError(
                'WebRTC original audio requires 8000, 12000, 16000, 24000 or 48000 Hz mono input. '
                'Disable automatic sample rates and choose a supported rate in Advanced Settings.'
            )
    return enabled and not languages


def create_source_output(config: UserConfig) -> LiveSoundOutput | None:
    if not source_audio_enabled(config):
        return None
    validate_audio_config(config, [])
    settings = replace(config.output_settings, output_sample_rate=config.input_settings.input_sample_rate)
    output: LiveSoundOutput
    if settings.output_method == OutputMethod.MUMBLE:
        provider = config.translator_settings.provider_settings()
        if provider is None:
            raise ValueError('Source language settings are missing.')
        settings = replace(
            settings,
            mumble_settings=replace(
                settings.mumble_settings,
                language_channel_mapping={SOURCE_AUDIO_CHANNEL: source_audio_name(provider.source_language)},
            ),
        )
        output = MumbleClient(settings, SOURCE_AUDIO_CHANNEL)
    else:
        output = WebRTCOutput(settings, SOURCE_AUDIO_CHANNEL)
    try:
        output.connect()
    except Exception:
        output.stop_audio_stream()
        raise
    return output


def create_translator(
    config: UserConfig, callbacks: Optional[TranslationCallbacks] = None
) -> tuple[Translator, Dict[str, LanguageSettings]]:
    """Instantiates the configured Translator and returns it together with its target languages."""
    settings = config.translator_settings
    provider_settings = settings.provider_settings()
    if provider_settings is None:
        raise ValueError(f'Translator "{settings.translator}" is not supported or not configured.')

    translator: Translator
    if isinstance(provider_settings, AWSSettings):
        translator = AWSTranslator(
            provider_settings, config.input_settings, config.output_settings, callbacks, settings.segmentation
        )
    else:
        translator = GoogleTranslator(
            provider_settings, config.input_settings, config.output_settings, callbacks, settings.segmentation
        )

    LOGGER.debug('%s translator initialized.', settings.translator)
    return translator, provider_settings.target_languages


def create_outputs(
    config: UserConfig,
    target_languages: Iterable[str],
    on_playback: Optional[Callable[[str, Optional[int]], None]] = None,
) -> Dict[str, SoundOutput]:
    """Instantiates and connects one SoundOutput per target language for the configured output method.

    ``on_playback(language, segment_id)`` is invoked by WebRTC outputs whenever the segment that is
    currently being streamed changes (``None`` while silent).
    """
    output_settings = config.output_settings
    output_method = output_settings.output_method
    languages = list(target_languages)

    if output_method == OutputMethod.SPEAKER:
        outputs = create_speaker_outputs(output_settings, target_languages)
        LOGGER.debug('Speaker outputs initialized for languages: %s', languages)
        return outputs

    output_classes: Dict[str, type[MumbleClient] | type[WebRTCOutput]] = {
        OutputMethod.MUMBLE: MumbleClient,
        OutputMethod.WEBRTC: WebRTCOutput,
    }
    output_cls = output_classes.get(output_method or '')
    if output_cls is None:
        raise ValueError(f'Unsupported output method "{output_method}" selected.')
    if not languages:
        raise ValueError(f'{output_method} output requires at least one target language.')

    lang_to_output: Dict[str, SoundOutput] = {}
    try:
        for lang in languages:
            if output_method == OutputMethod.WEBRTC:
                output = WebRTCOutput(output_settings, lang, on_playback=on_playback)
            else:
                output = output_cls(output_settings, lang)
            lang_to_output[lang] = output
            output.connect()
            LOGGER.debug('%s output initialized and connected for language: %s', output_method, lang)
    except Exception:
        # Don't leak already connected outputs if a later one fails.
        for output in lang_to_output.values():
            output.stop_audio_stream()
        raise

    return lang_to_output
