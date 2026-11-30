"""Builds the translation pipeline components (translator + sound outputs) from a ``UserConfig``.

Shared by the GUI (``TranslationController``) and the CLI (``main.run_cli_mode``) so both
create the components in exactly the same way.
"""

import logging
from typing import Dict, Iterable, Optional

from config.model.config_models import LanguageSettings, UserConfig
from sound_outputs.mumble import MumbleClient
from sound_outputs.speaker import create_speaker_outputs
from sound_outputs.webrtc_output import WebRTCOutput
from translation import SoundOutput, Translator
from translators.aws_translator import AWSTranslator
from translators.google_translator import GoogleTranslator
from translators.translation_callbacks import TranslationCallbacks

LOGGER = logging.getLogger(__name__)


def get_target_languages(config: UserConfig) -> Dict[str, LanguageSettings]:
    """Returns the configured target languages of the selected translator provider."""
    settings = config.translator_settings
    if settings.translator == 'aws':
        if settings.aws_settings is None:
            raise ValueError('AWS translator selected but AWS settings are not configured.')
        return settings.aws_settings.target_languages
    if settings.translator == 'google':
        if settings.google_settings is None:
            raise ValueError('Google translator selected but Google settings are not configured.')
        return settings.google_settings.target_languages
    raise ValueError(f'Translator type "{settings.translator}" not supported.')


def create_translator(
    config: UserConfig, callbacks: Optional[TranslationCallbacks] = None
) -> tuple[Translator, Dict[str, LanguageSettings]]:
    """Instantiates the configured Translator and returns it together with its target languages."""
    settings = config.translator_settings
    target_languages = get_target_languages(config)

    translator: Translator
    if settings.translator == 'aws':
        assert settings.aws_settings is not None
        translator = AWSTranslator(
            settings.aws_settings, config.input_settings, config.output_settings, callbacks, settings.segmentation
        )
    else:
        assert settings.google_settings is not None
        translator = GoogleTranslator(
            settings.google_settings, config.input_settings, config.output_settings, callbacks, settings.segmentation
        )

    LOGGER.debug('%s translator initialized.', settings.translator)
    return translator, target_languages


def create_outputs(config: UserConfig, target_languages: Iterable[str]) -> Dict[str, SoundOutput]:
    """Instantiates and connects one SoundOutput per target language for the configured output method."""
    output_settings = config.output_settings
    output_method = output_settings.output_method
    languages = list(target_languages)

    if output_method == 'speaker':
        outputs = create_speaker_outputs(output_settings, target_languages)
        LOGGER.debug('Speaker outputs initialized for languages: %s', languages)
        return outputs

    output_classes = {'mumble': MumbleClient, 'webrtc': WebRTCOutput}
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
