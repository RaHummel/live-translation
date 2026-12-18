import asyncio
import io
import json
import logging
import os
import wave
from typing import AsyncGenerator, Dict, Optional

import google.auth
from google.api_core.client_options import ClientOptions
from google.api_core.exceptions import (
    FailedPrecondition,
    InvalidArgument,
    NotFound,
    PermissionDenied,
    Unauthenticated,
)
from google.cloud import speech_v2 as speech
from google.cloud import texttospeech, translate
from google.cloud.speech_v2.types import cloud_speech
from google.oauth2 import service_account

from config.model.config_models import GoogleSettings, InputSettings, OutputSettings, SegmentationSettings
from constants.cloud import GOOGLE_STT_REGIONS
from core.interfaces import SoundOutput
from core.translation_callbacks import TranslationCallbacks
from providers.base import PipelineTranslator

LOGGER = logging.getLogger(__name__)


class GoogleTranslator(PipelineTranslator):
    def __init__(
        self,
        google_settings: GoogleSettings,
        input_settings: InputSettings,
        output_settings: OutputSettings,
        translation_callbacks: Optional[TranslationCallbacks] = None,
        segmentation_settings: Optional[SegmentationSettings] = None,
    ):
        """Initializes the GoogleTranslator instance."""
        super().__init__(
            google_settings.target_languages, output_settings, translation_callbacks, segmentation_settings
        )
        self._google_settings = google_settings
        self._input_settings = input_settings
        self._input_rate = input_settings.require_sample_rate()

        self._credentials: Optional[service_account.Credentials] = None
        if google_settings.credentials_path and os.path.exists(google_settings.credentials_path):
            try:
                self._credentials = service_account.Credentials.from_service_account_file(
                    google_settings.credentials_path
                )
                LOGGER.debug('Loaded Google credentials from %s', google_settings.credentials_path)
            except Exception as e:
                LOGGER.warning('Failed to load Google credentials from %s: %s', google_settings.credentials_path, e)

        self._project_id = self._resolve_project_id(google_settings.credentials_path)

        # Async clients must be created in the active translation loop.
        self._speech_client: Optional[speech.SpeechAsyncClient] = None
        self._translate_client: Optional[translate.TranslationServiceAsyncClient] = None
        self._tts_client: Optional[texttospeech.TextToSpeechAsyncClient] = None

        LOGGER.debug('Google Translator initialized')

    async def start_translation(
        self,
        language_to_output: Dict[str, SoundOutput],
        mic_stream: AsyncGenerator[bytes, None],
        shutdown_event: asyncio.Event,
    ):
        self._language_to_output = language_to_output

        try:
            # Chirp models require regional endpoints
            region = self._google_settings.region
            client_options = ClientOptions(api_endpoint=f'{region}-speech.googleapis.com')
            client_kwargs: dict = {'credentials': self._credentials} if self._credentials is not None else {}
            self._speech_client = speech.SpeechAsyncClient(client_options=client_options, **client_kwargs)
            self._translate_client = translate.TranslationServiceAsyncClient(**client_kwargs)
            self._tts_client = texttospeech.TextToSpeechAsyncClient(**client_kwargs)

            self._pipeline.start()

            LOGGER.info('Google Translator started.')

            stt_task = asyncio.create_task(self._run_streaming_recognition(mic_stream, shutdown_event))
            shutdown_wait_task = asyncio.create_task(shutdown_event.wait())

            done, pending = await asyncio.wait(
                [stt_task, shutdown_wait_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in pending:
                task.cancel()

            for task in done:
                if not task.cancelled():
                    exc = task.exception()
                    if exc is not None:
                        raise exc

        except asyncio.CancelledError:
            LOGGER.debug('Translation process was cancelled.')
        except Exception as e:
            LOGGER.error(f'An unexpected error occurred during Google translation: {e}', exc_info=True)
            raise
        finally:
            await self._pipeline.stop()
            for client in (self._speech_client, self._translate_client, self._tts_client):
                transport = getattr(client, 'transport', None)
                close = getattr(transport, 'close', None)
                if callable(close):
                    try:
                        result = close()
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as e:
                        LOGGER.debug('Error closing Google client transport: %s', e)
            self._speech_client = None
            self._translate_client = None
            self._tts_client = None
            LOGGER.debug('Google Translator shutdown complete.')

    def _get_endpointing_sensitivity(self):
        endpointing_map = {
            'standard': (
                cloud_speech.StreamingRecognitionFeatures.EndpointingSensitivity.ENDPOINTING_SENSITIVITY_STANDARD
            ),
            'short': (cloud_speech.StreamingRecognitionFeatures.EndpointingSensitivity.ENDPOINTING_SENSITIVITY_SHORT),
            'supershort': (
                cloud_speech.StreamingRecognitionFeatures.EndpointingSensitivity.ENDPOINTING_SENSITIVITY_SUPERSHORT
            ),
        }
        configured_value = self._google_settings.endpointing_sensitivity
        return endpointing_map.get(
            configured_value,
            cloud_speech.StreamingRecognitionFeatures.EndpointingSensitivity.ENDPOINTING_SENSITIVITY_SHORT,
        )

    async def _generator_wrapper(
        self,
        mic_stream: AsyncGenerator[bytes, None],
        shutdown_event: asyncio.Event,
        streaming_config: cloud_speech.StreamingRecognitionConfig,
    ):
        """Wraps the mic stream to yield properly formatted StreamingRecognizeRequests."""
        try:
            recognizer_path = f'projects/{self._project_id}/locations/{self._google_settings.region}/recognizers/_'
            LOGGER.debug(f'Sending first request with recognizer: {recognizer_path}')
            yield cloud_speech.StreamingRecognizeRequest(recognizer=recognizer_path, streaming_config=streaming_config)

            async for chunk in mic_stream:
                if shutdown_event.is_set():
                    LOGGER.debug('Shutdown event set, stopping request generator.')
                    break
                yield cloud_speech.StreamingRecognizeRequest(recognizer=recognizer_path, audio=chunk)
        except Exception as e:
            LOGGER.error(f'Error in Google STT request generator: {e}', exc_info=True)
        finally:
            LOGGER.debug('Google STT request generator finished.')

    _PERMANENT_STT_ERRORS = (PermissionDenied, Unauthenticated, InvalidArgument, NotFound, FailedPrecondition)

    async def _run_streaming_recognition(self, mic_stream: AsyncGenerator[bytes, None], shutdown_event: asyncio.Event):
        """Runs the Google Cloud Speech-to-Text streaming recognition in a continuous loop."""
        backoff_s = 0.1
        while not shutdown_event.is_set():
            requests = None
            try:
                if not self._project_id:
                    LOGGER.error('Google Project ID is missing. Speech V2 requires a project ID.')
                    return

                recognition_config = cloud_speech.RecognitionConfig(
                    explicit_decoding_config=cloud_speech.ExplicitDecodingConfig(
                        encoding=cloud_speech.ExplicitDecodingConfig.AudioEncoding.LINEAR16,
                        sample_rate_hertz=self._input_rate,
                        audio_channel_count=self._input_settings.input_channels,
                    ),
                    language_codes=[self._google_settings.source_language],
                    model=GOOGLE_STT_REGIONS.get(self._google_settings.region, 'chirp_3'),
                    features=cloud_speech.RecognitionFeatures(
                        enable_automatic_punctuation=True,
                    ),
                )

                streaming_config = cloud_speech.StreamingRecognitionConfig(
                    config=recognition_config,
                    streaming_features=cloud_speech.StreamingRecognitionFeatures(
                        interim_results=self._pipeline.uses_interim_results,
                        endpointing_sensitivity=self._get_endpointing_sensitivity(),
                    ),
                )

                requests = self._generator_wrapper(mic_stream, shutdown_event, streaming_config)

                if self._speech_client is None:
                    LOGGER.error('Google Speech client is not initialized.')
                    return

                # A new STT session starts a new utterance.
                self._pipeline.reset()

                LOGGER.debug('Initiating streaming_recognize call...')
                responses = await self._speech_client.streaming_recognize(requests=requests)
                LOGGER.debug('streaming_recognize call successful, awaiting responses...')

                async for response in responses:
                    backoff_s = 0.1
                    self._handle_stt_response(response)
                    # Yield control to allow other tasks to run
                    await asyncio.sleep(0)

            except asyncio.CancelledError:
                LOGGER.debug('STT streaming task cancelled.')
                break
            except self._PERMANENT_STT_ERRORS as e:
                LOGGER.error(f'Permanent Google STT error: {e}', exc_info=True)
                raise
            except Exception as e:
                error_str = str(e)
                if 'RPC already finished' in error_str:
                    LOGGER.debug('STT stream closed by server (normal for short model), restarting...')
                    backoff_s = 0.1
                elif 'Max duration' in error_str or 'ABORTED' in error_str:
                    LOGGER.debug('STT stream hit 5-minute server limit, restarting...')
                    backoff_s = 0.1
                else:
                    LOGGER.error(f'Error in Google STT streaming: {e}', exc_info=True)
                    backoff_s = min(backoff_s * 2, 5.0)
                await asyncio.sleep(backoff_s)
            finally:
                if requests is not None:
                    try:
                        await requests.aclose()
                    except Exception as e:
                        LOGGER.debug('Error closing STT request generator: %s', e)
                LOGGER.debug('Google STT streaming recognition stream session finished.')

    def _handle_stt_response(self, response) -> None:
        """Routes one STT response into the segment pipeline."""
        has_final = any(result.is_final for result in response.results)
        results = [result for result in response.results if result.alternatives]

        final_text = self._join_transcripts(result for result in results if result.is_final)
        interim_text = self._join_transcripts(result for result in results if not result.is_final)

        if has_final:
            # Always end the utterance on a final result, even if it carries no text.
            self._pipeline.on_final(final_text)
        if interim_text:
            self._pipeline.on_interim(interim_text)

    @staticmethod
    def _join_transcripts(results) -> str:
        return ' '.join(result.alternatives[0].transcript.strip() for result in results).strip()

    async def _translate_text(self, text: str, language: str) -> Optional[str]:
        if not self._project_id:
            LOGGER.error('Google Project ID is missing. Cannot call Translate API.')
            return None
        if self._translate_client is None:
            LOGGER.error('Google Translate client is not initialized.')
            return None

        response = await self._translate_client.translate_text(
            parent=f'projects/{self._project_id}/locations/global',
            contents=[text],
            mime_type='text/plain',
            source_language_code=self._normalize_language_code(self._google_settings.source_language),
            target_language_code=self._normalize_language_code(language),
        )
        return response.translations[0].translated_text if response.translations else ''

    def _is_speaking_rate_rejection(self, error: Exception) -> bool:
        message = str(error).lower()
        return isinstance(error, InvalidArgument) and ('speaking_rate' in message or 'speaking rate' in message)

    async def _synthesize_pcm(self, text: str, language: str, speaking_rate: float) -> tuple[bytes, int]:
        voice = texttospeech.VoiceSelectionParams(
            language_code=language, name=self._google_settings.target_languages[language].voice_id
        )
        response = await self._synthesize(texttospeech.SynthesisInput(text=text), voice, speaking_rate)

        # LINEAR16 contains a WAV header, strip it to get raw PCM for playback.
        with wave.open(io.BytesIO(response.audio_content)) as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getcomptype() != 'NONE':
                raise ValueError('Google LINEAR16 TTS must return mono, uncompressed 16-bit PCM WAV.')
            return wf.readframes(wf.getnframes()), wf.getframerate()

    async def _synthesize(self, synthesis_input, voice, speaking_rate: float):
        if self._tts_client is None:
            raise RuntimeError('Google TTS client is not initialized.')
        audio_config = texttospeech.AudioConfig(
            audio_encoding=texttospeech.AudioEncoding.LINEAR16,
            sample_rate_hertz=self._output_rate,
            speaking_rate=speaking_rate,
        )
        return await self._tts_client.synthesize_speech(input=synthesis_input, voice=voice, audio_config=audio_config)

    @staticmethod
    def _resolve_project_id(credentials_path: str) -> Optional[str]:
        """Determine the Google Cloud project ID from a credentials file or application default credentials."""
        if credentials_path and os.path.exists(credentials_path):
            try:
                with open(credentials_path, 'r', encoding='utf-8') as f:
                    project_id = json.load(f).get('project_id')
                if project_id:
                    LOGGER.debug(f'Resolved project_id from credentials file: {project_id}')
                    return project_id
            except Exception as e:
                LOGGER.debug(f'Could not read project_id from credentials file: {e}')

        try:
            _, project_id = google.auth.default()
            if project_id:
                LOGGER.debug(f'Resolved project_id from google.auth: {project_id}')
            return project_id
        except Exception as e:
            LOGGER.debug(f'Could not determine project_id from google.auth: {e}')
            return None

    _TRANSLATE_LANGUAGE_MAP = {
        'cmn-CN': 'zh-CN',
        'cmn-TW': 'zh-TW',
        'yue-HK': 'zh-HK',
    }

    @staticmethod
    def _normalize_language_code(language_code: str) -> str:
        """Maps locale-like codes to a broadly supported language code for Google Translate."""
        if language_code in GoogleTranslator._TRANSLATE_LANGUAGE_MAP:
            return GoogleTranslator._TRANSLATE_LANGUAGE_MAP[language_code]
        return language_code.split('-')[0]
