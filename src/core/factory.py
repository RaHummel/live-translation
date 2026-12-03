"""Builds the translation pipeline components (translator + sound outputs) from a ``UserConfig``.

Shared by the GUI (``TranslationController``) and the CLI (``main.run_cli_mode``) so both
create the components in exactly the same way.
"""

import logging
from typing import Dict, Iterable, Optional

from config.model.config_models import AWSSettings, LanguageSettings, UserConfig
from constants import OutputMethod
from core.interfaces import SoundOutput, Translator
from core.translation_callbacks import TranslationCallbacks
from outputs.mumble import MumbleClient
from outputs.speaker import create_speaker_outputs
from outputs.webrtc import WebRTCOutput
from providers.aws import AWSTranslator
from providers.google import GoogleTranslator

LOGGER = logging.getLogger(__name__)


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


def create_outputs(config: UserConfig, target_languages: Iterable[str]) -> Dict[str, SoundOutput]:
    """Instantiates and connects one SoundOutput per target language for the configured output method."""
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
            output = output_cls(output_settings, lang)
            output.connect()
            lang_to_output[lang] = output
            LOGGER.debug('%s output initialized and connected for language: %s', output_method, lang)
    except Exception:
        # Don't leak already connected outputs if a later one fails.
        for output in lang_to_output.values():
            output.stop_audio_stream()
        raise

    return lang_to_output
