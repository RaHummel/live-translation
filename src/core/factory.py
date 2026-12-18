"""Builds the translation pipeline components (translator + sound outputs) from a ``UserConfig``.

Shared by the GUI (``TranslationController``) and the CLI (``main.run_cli_mode``) so both
create the components in exactly the same way.
"""

import logging
from dataclasses import replace
from typing import Callable, Dict, Iterable, Mapping, Optional

from pymumble_py3.constants import PYMUMBLE_SAMPLERATE

from config.model.config_models import AWSSettings, LanguageSettings, UserConfig
from constants import (
    AWS_PCM_SAMPLE_RATES,
    AWS_WEBRTC_SAMPLE_RATE,
    GOOGLE_WEBRTC_SAMPLE_RATE,
    INPUT_RATE_CANDIDATES,
    INPUT_SAMPLE_RATE_RANGE,
    OPUS_INPUT_RATES,
    OUTPUT_RATE_CANDIDATES,
    OUTPUT_SAMPLE_RATE_RANGE,
    SOURCE_AUDIO_CHANNEL,
    STT_SAMPLE_RATE_RANGE,
    OutputMethod,
    Provider,
)
from core.interfaces import LiveSoundOutput, SoundOutput, Translator
from core.translation_callbacks import TranslationCallbacks
from outputs.mumble import MumbleClient
from outputs.speaker import create_speaker_outputs, speaker_channel_mapping
from outputs.webrtc import WebRTCOutput
from providers.aws import AWSTranslator
from providers.google import GoogleTranslator
from utils.audio_devices import (
    PortAudioError,
    check_input_device,
    check_output_device,
    describe_audio_device,
    get_audio_device,
)
from utils.language_names import source_audio_name

LOGGER = logging.getLogger(__name__)


def source_audio_enabled(config: UserConfig) -> bool:
    output = config.output_settings
    return output.include_source_audio and (
        output.output_method == OutputMethod.WEBRTC
        or (output.output_method == OutputMethod.MUMBLE and not output.mumble_settings.use_custom_server)
    )


def _source_rates(config: UserConfig) -> tuple[int, ...]:
    """Input rates the original-audio output can stream without resampling."""
    if config.output_settings.output_method == OutputMethod.MUMBLE:
        return (PYMUMBLE_SAMPLERATE,)
    return OPUS_INPUT_RATES


def validate_audio_config(config: UserConfig, target_languages: Iterable[str]) -> bool:
    """Validate before connecting to servers or instantiating cloud clients; return original-only mode.

    Sample rates are expected to be normalized by ``ConfigManager`` (None = Automatic or a value within range).
    """
    languages = list(target_languages)
    enabled = source_audio_enabled(config)
    if config.output_settings.include_source_audio and not enabled:
        LOGGER.warning('Original audio is inactive for speaker output and custom Mumble servers.')
    if not languages and not enabled:
        raise ValueError('Select at least one target language or enable original audio for local Mumble/WebRTC.')
    if languages:
        _validate_output_rate(config)
    if enabled:
        provider = config.translator_settings.provider_settings()
        if provider is None or not isinstance(provider.source_language, str) or not provider.source_language.strip():
            raise ValueError('Select a source language for original audio.')
        rate = config.input_settings.input_sample_rate
        if rate is not None and rate not in _source_rates(config):
            if config.output_settings.output_method == OutputMethod.MUMBLE:
                raise ValueError(
                    f'Mumble original audio requires {PYMUMBLE_SAMPLERATE} Hz input. '
                    'Set Input Sample Rate in Advanced Settings; no resampling is performed.'
                )
            raise ValueError(f'WebRTC original audio requires {_format_rates(OPUS_INPUT_RATES)} Hz mono input.')
    return enabled and not languages


def _format_rates(rates: Iterable[int]) -> str:
    return ', '.join(str(rate) for rate in rates)


def _validate_output_rate(config: UserConfig) -> None:
    """Validate manual TTS constraints without probing hardware or querying a provider."""
    rate = config.output_settings.output_sample_rate
    provider = config.translator_settings.translator
    method = config.output_settings.output_method
    if provider not in (Provider.AWS, Provider.GOOGLE):
        raise ValueError(f'Translator "{provider}" is not supported.')
    if method not in (OutputMethod.SPEAKER, OutputMethod.MUMBLE, OutputMethod.WEBRTC):
        raise ValueError(f'Unsupported output method "{method}" selected.')
    if rate is None:
        return
    if provider == Provider.AWS and rate not in AWS_PCM_SAMPLE_RATES:
        raise ValueError(
            f'AWS Polly PCM requires {_format_rates(AWS_PCM_SAMPLE_RATES)} Hz TTS output; no resampling is performed.'
        )
    if method == OutputMethod.MUMBLE and rate != PYMUMBLE_SAMPLERATE:
        raise ValueError(f'Mumble TTS output requires {PYMUMBLE_SAMPLERATE} Hz, including custom servers.')
    if method == OutputMethod.WEBRTC and rate not in OPUS_INPUT_RATES:
        raise ValueError(f'WebRTC TTS output requires {_format_rates(OPUS_INPUT_RATES)} Hz.')


def resolve_audio_config(config: UserConfig, target_languages: Iterable[str]) -> tuple[UserConfig, bool]:
    """Validate once and resolve concrete input/TTS rates for this run.

    Returns a runtime copy (persisted Automatic stays untouched) and whether only original audio is streamed.
    """
    languages = list(target_languages)
    original_only = validate_audio_config(config, languages)
    config = resolve_input_config(config, languages)
    config = resolve_output_config(config, languages)
    return config, original_only


def _select_rate(
    device: Mapping,
    manual: int | None,
    fallbacks: Iterable[int],
    accepts: Callable[[int], bool],
    probe: Callable[[int], None],
    failures: list[str],
) -> tuple[int, str] | None:
    """Return the manual rate or the first accepted and probed candidate (device default first) with a reason.

    Manual rates are never replaced. Rejected candidates are described in ``failures``.
    """
    default_rate = float(device['default_samplerate'])
    if manual is not None:
        candidates = [manual]
    else:
        default = [int(default_rate)] if default_rate.is_integer() else []
        candidates = list(dict.fromkeys([*default, *fallbacks]))
    for rate in candidates:
        if not accepts(rate):
            failures.append(f'{rate} Hz: incompatible with active consumers')
            continue
        try:
            probe(rate)
        except (ValueError, PortAudioError) as error:
            failures.append(f'{rate} Hz: {error}')
            continue
        if manual is not None:
            return rate, 'Manual'
        return rate, 'Automatic, device default' if rate == default_rate else 'Automatic, fallback'
    return None


def resolve_output_config(config: UserConfig, target_languages: Iterable[str]) -> UserConfig:
    """Resolve one shared TTS/playback rate for a validated config without probing the cloud."""
    languages = list(target_languages)
    if not languages:
        return config
    settings = config.output_settings
    provider = config.translator_settings.translator
    method = settings.output_method
    manual = settings.output_sample_rate

    if method != OutputMethod.SPEAKER:
        if manual is not None:
            rate = manual
        elif method == OutputMethod.MUMBLE:
            rate = PYMUMBLE_SAMPLERATE
        elif provider == Provider.GOOGLE:
            rate = GOOGLE_WEBRTC_SAMPLE_RATE
        else:
            rate = AWS_WEBRTC_SAMPLE_RATE
        LOGGER.info(
            'TTS Output: %s Hz (%s), %s/%s.', rate, 'Automatic' if manual is None else 'Manual', provider, method
        )
        return replace(config, output_settings=replace(settings, output_sample_rate=rate))

    mapping = speaker_channel_mapping(settings, languages)
    channels = max(mapping.values())
    device = get_audio_device(settings.speaker_settings.output_device_index, 'output')
    description = describe_audio_device(device)
    aws = provider == Provider.AWS
    failures: list[str] = []
    selected = _select_rate(
        device,
        manual,
        fallbacks=sorted(AWS_PCM_SAMPLE_RATES, reverse=True) if aws else OUTPUT_RATE_CANDIDATES,
        accepts=lambda rate: (
            OUTPUT_SAMPLE_RATE_RANGE[0] <= rate <= OUTPUT_SAMPLE_RATE_RANGE[1]
            and (not aws or rate in AWS_PCM_SAMPLE_RATES)
        ),
        probe=lambda rate: check_output_device(device, channels, rate),
        failures=failures,
    )
    if selected is None:
        raise ValueError(
            f'No compatible TTS output rate for {description}; {provider} PCM, routing {mapping}, '
            f'{channels} channel(s). Checks: {"; ".join(failures)}. Select another device/API or a compatible '
            'manual rate. Manual rates are not automatically replaced; no resampling is performed.'
        )
    rate, reason = selected
    LOGGER.info('TTS Output: %s Hz (%s); %s; routing %s.', rate, reason, description, mapping)
    speaker_settings = replace(
        settings.speaker_settings, output_device=device['name'], output_device_index=int(device['index'])
    )
    return replace(
        config, output_settings=replace(settings, output_sample_rate=rate, speaker_settings=speaker_settings)
    )


def resolve_input_config(config: UserConfig, target_languages: Iterable[str]) -> UserConfig:
    """Resolve and probe capture once for a validated config; returns a runtime copy."""
    settings = config.input_settings
    requirements = [f'{settings.input_channels} channel(s), int16 PCM']
    min_rate, max_rate = INPUT_SAMPLE_RATE_RANGE
    if list(target_languages):
        min_rate, max_rate = STT_SAMPLE_RATE_RANGE
        requirements.append(f'{config.translator_settings.translator} STT: {min_rate}–{max_rate} Hz')
    source_rates: tuple[int, ...] | None = None
    if source_audio_enabled(config):
        source_rates = _source_rates(config)
        requirements.append(f'{config.output_settings.output_method} original: {_format_rates(source_rates)} Hz')

    device = get_audio_device(settings.input_device_index, 'input')
    description = describe_audio_device(device)
    failures: list[str] = []
    selected = _select_rate(
        device,
        settings.input_sample_rate,
        fallbacks=INPUT_RATE_CANDIDATES,
        accepts=lambda rate: min_rate <= rate <= max_rate and (source_rates is None or rate in source_rates),
        probe=lambda rate: check_input_device(device, settings.input_channels, rate),
        failures=failures,
    )
    if selected is None:
        raise ValueError(
            f'No compatible input rate for {description}. Requirements: {"; ".join(requirements)}. '
            f'Checks: {"; ".join(failures)}. Select another device/API entry or disable original audio. '
            'Manual rates are not automatically replaced; no resampling is performed.'
        )
    rate, reason = selected
    LOGGER.info('Input: %s; %s Hz (%s).', description, rate, reason)
    return replace(
        config,
        input_settings=replace(
            settings, input_device=device['name'], input_device_index=int(device['index']), input_sample_rate=rate
        ),
    )


def create_source_output(config: UserConfig) -> LiveSoundOutput | None:
    if not source_audio_enabled(config):
        return None
    settings = replace(config.output_settings, output_sample_rate=config.input_settings.require_sample_rate())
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
        outputs = create_speaker_outputs(output_settings, languages)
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
