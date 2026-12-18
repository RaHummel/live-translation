"""Shared "translate → show → synthesize → play" flow of the streaming translator providers."""

import io
import itertools
import logging
from abc import abstractmethod
from typing import Dict, Optional

from config.model.config_models import LanguageSettings, OutputSettings, SegmentationSettings
from core.interfaces import SoundOutput, Translator
from core.segment_pipeline import SegmentPipeline
from core.translation_callbacks import TranslationCallbacks
from utils.audio_utils import pcm_duration_seconds, tail_pause_seconds, trim_silence

LOGGER = logging.getLogger(__name__)

# Process-wide unique ids, so web UI clients can match text and playback across service restarts.
_segment_ids = itertools.count(1)


class PipelineTranslator(Translator):
    """Base class for providers that feed speech-to-text results into a ``SegmentPipeline``.

    The pipeline hands every finished segment to ``_translate_and_tts``, which translates it,
    shows the translation, synthesizes it (with backlog based speaking rate) and plays it.
    Subclasses only implement the provider specific ``_translate_text`` and ``_synthesize_pcm``.
    """

    def __init__(
        self,
        target_languages: Dict[str, LanguageSettings],
        output_settings: OutputSettings,
        translation_callbacks: Optional[TranslationCallbacks],
        segmentation_settings: Optional[SegmentationSettings],
    ):
        self._output_settings = output_settings
        self._output_rate = output_settings.require_sample_rate()
        self._translation_callbacks = translation_callbacks
        self._language_to_output: Dict[str, SoundOutput] = {}

        # Segmentation, ordered per-language output and backlog control.
        self._pipeline = SegmentPipeline(
            settings=segmentation_settings or SegmentationSettings(),
            target_languages=target_languages,
            speak=lambda text, language: self._translate_and_tts(text, language),
            translation_callbacks=translation_callbacks,
        )

    @abstractmethod
    async def _translate_text(self, text: str, language: str) -> Optional[str]:
        """Translates ``text`` into ``language``; returns None/empty if nothing should be spoken."""

    @abstractmethod
    async def _synthesize_pcm(self, text: str, language: str, speaking_rate: float) -> tuple[bytes, int]:
        """Synthesizes ``text`` and returns signed 16-bit mono PCM together with its sample rate."""

    def _is_speaking_rate_rejection(self, error: Exception) -> bool:
        """Whether the TTS service rejected a non-default speaking rate.

        On such an error the segment is synthesized again at normal speed and rate control is disabled for the
        language. Sample-rate or other provider errors must not match.
        """
        return False

    async def _translate_and_tts(self, transcript: str, language: str) -> None:
        """Translates one segment, shows the translation and speaks it."""
        try:
            translated_text = await self._translate_text(transcript, language)
        except Exception as e:
            LOGGER.error(f'Translation into {language} failed: {e}', exc_info=True)
            return

        if not translated_text:
            LOGGER.warning(f'Empty translation for language: {language}')
            return

        segment_id = next(_segment_ids)
        if self._translation_callbacks is not None:
            self._translation_callbacks.update_target_field(language, translated_text, segment_id)

        if await self._speak(translated_text, language, segment_id):
            LOGGER.debug(f'Translation and TTS processed for language: {language}')

    async def _speak(self, text: str, language: str, segment_id: Optional[int] = None) -> bool:
        """Synthesizes ``text`` at the backlog dependent speaking rate and plays it."""
        LOGGER.debug(f"Synthesizing speech for text: '{text[:50]}...' in language: {language}")
        try:
            speaking_rate = self._pipeline.speaking_rate_for(language)
            try:
                pcm, sample_rate = await self._synthesize_pcm(text, language, speaking_rate)
            except Exception as e:
                if speaking_rate == 1.0 or not self._is_speaking_rate_rejection(e):
                    raise
                LOGGER.warning(f'TTS rejected speaking rate ({e}); disabling rate control for {language}.')
                self._pipeline.disable_speaking_rate(language)
                speaking_rate = 1.0
                pcm, sample_rate = await self._synthesize_pcm(text, language, speaking_rate)

            if sample_rate != self._output_rate:
                raise ValueError(
                    f'TTS returned {sample_rate} Hz, but output requires {self._output_rate} Hz. '
                    'Playback skipped; no resampling is performed.'
                )
            pcm = trim_silence(pcm, sample_rate, tail_s=tail_pause_seconds(text, speaking_rate))
            if not pcm:
                LOGGER.debug(f'TTS output for {language} was silent, skipping playback.')
                return False

            self._pipeline.register_playout(language, pcm_duration_seconds(pcm, sample_rate))
            await self._language_to_output[language].play(io.BytesIO(pcm), segment_id=segment_id)
            LOGGER.debug(f'Audio playback initiated for language: {language}.')
            return True
        except Exception as e:
            message = f'Error during TTS or playback for language {language}: {e}'
            LOGGER.error(message, exc_info=True)
            if self._translation_callbacks is not None and self._translation_callbacks.report_error is not None:
                self._translation_callbacks.report_error(message)
            return False
