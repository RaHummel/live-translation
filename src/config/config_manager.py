import json
import logging
import os
import tempfile
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

from config.model.config_models import (
    AWSSettings,
    GoogleSettings,
    InputSettings,
    LanguageSettings,
    MumbleSettings,
    OutputSettings,
    SegmentationSettings,
    SpeakerSettings,
    TranslatorSettings,
    UserConfig,
    WebRTCSettings,
)
from constants import (
    CHUNK_LEN,
    INPUT_CHANNELS,
    INPUT_SAMPLE_RATE_RANGE,
    MAX_BACKLOG_S_RANGE,
    MAX_SEGMENT_WORDS_RANGE,
    MAX_SPEAKING_RATE_RANGE,
    MIN_SEGMENT_WORDS_RANGE,
    MUMBLE_DEFAULT_PORT,
    OUTPUT_SAMPLE_RATE_RANGE,
    SEGMENT_WORDS_MIN_GAP,
    THEMES,
    WEB_UI_DEFAULT_PORT,
    Provider,
)
from constants.cloud import GOOGLE_ENDPOINTING_SENSITIVITIES, GOOGLE_STT_REGIONS
from utils.network import normalize_hostname

LOGGER = logging.getLogger(__name__)


class ConfigManager:
    """
    A class to manage configuration settings.
    """

    def __init__(self):
        self._config_path = self._get_config_path()
        self.config: UserConfig = self.load_config()

    def store_config(self, config_data: UserConfig):
        """
        Store the configuration data to a file.

        Args:
            config_data (UserConfig): The configuration data to store.
        """
        self._store_json(asdict(config_data))

    def _store_json(self, json_data: dict) -> None:
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=self._config_path.parent, prefix='.config-', delete=False
            ) as file:
                temporary_path = Path(file.name)
                json.dump(json_data, file, indent=2)
            os.replace(temporary_path, self._config_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def load_config(self, config_path: str | Path | None = None) -> UserConfig:
        """
        Load the configuration data from a file.

        Args:
            config_path: Explicit file chosen by the user. Errors are raised instead of silently falling back
                to defaults. Without it, the app config file is read and missing/broken files yield defaults.

        Returns:
            UserConfig: The loaded configuration data.
        """
        if config_path is not None:
            with open(config_path, 'r', encoding='utf-8') as file:
                raw = json.load(file)
            if not isinstance(raw, dict):
                raise ValueError('The configuration file must contain a JSON object.')
            return ConfigManager.create_user_config(raw)

        raw_config = {}
        try:
            with open(self._config_path, 'r', encoding='utf-8') as file:
                raw_config = json.load(file)
        except FileNotFoundError:
            LOGGER.debug('Using default settings')
        except json.JSONDecodeError as e:
            LOGGER.error(f'Error decoding configuration file: {e}. Using default settings.')

        return ConfigManager.create_user_config(raw_config)

    def reset_server_settings(self, server: str) -> None:
        """Clear only this server's settings in memory and the persisted configuration."""
        settings_name = {'mumble': 'mumble_settings', 'webrtc': 'webrtc_settings'}[server]
        defaults = getattr(self.create_user_config({}).output_settings, settings_name)
        setattr(self.config.output_settings, settings_name, deepcopy(defaults))
        if self._config_path.exists():
            with self._config_path.open(encoding='utf-8') as file:
                raw = json.load(file)
        else:
            raw = asdict(self.config)
        if not isinstance(raw, dict):
            raise ValueError('The configuration file must contain a JSON object.')
        output = raw.setdefault('output_settings', {})
        if not isinstance(output, dict):
            raise ValueError('Output settings must contain a JSON object.')
        output[settings_name] = asdict(defaults)
        self._store_json(raw)

    @staticmethod
    def get_app_config_dir() -> Path:
        """
        Get the application configuration directory based on the operating system.
        Creates the directory if it doesn't exist.

        Returns:
            Path: The full path to the app configuration directory.
        """
        # Use platform-specific directories
        if os.name == 'nt':  # Windows
            config_dir = Path(os.getenv('APPDATA', os.path.expanduser('~'))) / 'LiveTranslation'
        else:  # Linux, macOS, etc.
            config_dir = Path(os.path.expanduser('~')) / '.config' / 'live-translation'

        # Create directory if it doesn't exist
        config_dir.mkdir(parents=True, exist_ok=True)

        return config_dir

    @staticmethod
    def get_log_dir() -> Path:
        """Returns the directory for application log files (created if missing)."""
        log_dir = ConfigManager.get_app_config_dir() / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        return log_dir

    @staticmethod
    def _get_config_path() -> Path:
        """
        Get the full path to the config.json file.

        Returns:
            Path: The full path to the config.json file.
        """
        config_dir = ConfigManager.get_app_config_dir()

        return config_dir / 'config.json'

    @staticmethod
    def create_user_config(raw_config: dict) -> UserConfig:
        """
        Create a UserConfig instance from a raw configuration dictionary.

        Args:
            raw_config (dict): The raw configuration data.

        Returns:
            UserConfig: An instance of UserConfig populated with the raw data.
        """
        return UserConfig(
            input_settings=ConfigManager._parse_input_settings(raw_config.get('input_settings', {})),
            output_settings=ConfigManager._parse_output_settings(raw_config.get('output_settings', {})),
            translator_settings=ConfigManager._parse_translator_settings(raw_config.get('translator_settings', {})),
            theme=ConfigManager._parse_theme(raw_config.get('theme')),
        )

    @staticmethod
    def _parse_theme(raw) -> str:
        return raw if raw in THEMES else 'light'

    @staticmethod
    def _parse_sample_rate(value, rate_range: tuple[int, int], kind: str) -> int | None:
        """Return a valid manual rate, or None (Automatic) for missing and invalid values."""
        if value is None or (type(value) is int and rate_range[0] <= value <= rate_range[1]):
            return value
        LOGGER.warning('Ignoring invalid %s sample rate %r; using Automatic.', kind, value)
        return None

    @staticmethod
    def _parse_input_settings(raw: dict) -> InputSettings:
        """
        Parse the input settings from the raw configuration.

        Args:
            raw (dict): The raw input settings data.

        Returns:
            InputSettings: The parsed input settings.
        """
        rate = ConfigManager._parse_sample_rate(raw.get('input_sample_rate'), INPUT_SAMPLE_RATE_RANGE, 'input')
        channels = raw.get('input_channels', INPUT_CHANNELS)
        if type(channels) is not int or channels != INPUT_CHANNELS:
            LOGGER.warning('Input channels %r are unsupported; using mono (%s channel).', channels, INPUT_CHANNELS)
        return InputSettings(
            input_device=raw.get('input_device', 'default'),
            input_device_index=raw.get('input_device_index'),
            input_sample_rate=rate,
            input_channels=INPUT_CHANNELS,
        )

    @staticmethod
    def _parse_output_settings(raw: dict) -> OutputSettings:
        """
        Parse the output settings from the raw configuration.

        Args:
            raw (dict): The raw output settings data.

        Returns:
            OutputSettings: The parsed output settings.
        """
        raw_speaker = raw.get('speaker_settings', {})
        raw_mumble = raw.get('mumble_settings', {})
        rate = ConfigManager._parse_sample_rate(raw.get('output_sample_rate'), OUTPUT_SAMPLE_RATE_RANGE, 'output')
        include_source_audio = raw.get('include_source_audio', True)
        if not isinstance(include_source_audio, bool):
            LOGGER.warning('Ignoring invalid original audio option %r.', include_source_audio)
            include_source_audio = True
        speaker_channel_mapping = ConfigManager._parse_speaker_channel_mapping(
            raw_speaker.get('language_channel_mapping', {})
        )
        return OutputSettings(
            output_method=raw.get('output_method'),
            output_sample_rate=rate,
            chunk_len=raw.get('chunk_len', CHUNK_LEN),
            speaker_settings=SpeakerSettings(
                output_device=raw_speaker.get('output_device', 'default'),
                output_device_index=raw_speaker.get('output_device_index', None),
                language_channel_mapping=speaker_channel_mapping,
            ),
            mumble_settings=MumbleSettings(
                ip_address=raw_mumble.get('ip_address', 'localhost'),
                port=raw_mumble.get('port', MUMBLE_DEFAULT_PORT),
                language_channel_mapping=raw_mumble.get('language_channel_mapping', {}),
                use_custom_server=raw_mumble.get('use_custom_server', False),
                superuser_password=raw_mumble.get('superuser_password', None),
            ),
            webrtc_settings=ConfigManager._parse_webrtc_settings(raw.get('webrtc_settings', {})),
            include_source_audio=include_source_audio,
        )

    @staticmethod
    def _parse_webrtc_settings(raw: dict) -> WebRTCSettings:
        """Parse the WebRTC output settings, falling back to defaults for invalid values."""
        web_port = raw.get('web_port', WEB_UI_DEFAULT_PORT)
        if isinstance(web_port, bool) or not isinstance(web_port, int) or not 1 <= web_port <= 65535:
            LOGGER.warning('Ignoring invalid WebRTC web port %r.', web_port)
            web_port = WEB_UI_DEFAULT_PORT
        host_ip = raw.get('host_ip', '')
        if not isinstance(host_ip, str):
            host_ip = ''
        hostname = raw.get('hostname', '')
        if not isinstance(hostname, str):
            hostname = ''
        return WebRTCSettings(web_port=web_port, host_ip=host_ip.strip(), hostname=normalize_hostname(hostname))

    @staticmethod
    def _parse_speaker_channel_mapping(raw: dict) -> dict[str, int]:
        """Parse persisted one-based language-to-output-channel assignments."""
        mapping: dict[str, int] = {}

        for language, channel in raw.items():
            try:
                parsed_channel = int(channel)
            except TypeError, ValueError:
                LOGGER.warning('Ignoring invalid speaker channel %r for language %r.', channel, language)
                continue
            if isinstance(language, str) and language and parsed_channel > 0:
                mapping[language] = parsed_channel
            else:
                LOGGER.warning('Ignoring invalid speaker mapping %r: %r.', language, channel)
        return mapping

    @staticmethod
    def _parse_language_settings(raw: dict) -> dict[str, LanguageSettings]:
        """
        Parse the language settings from the raw configuration.

        Args:
            raw (dict): The raw language settings data.

        Returns:
            dict[str, LanguageSettings]: The parsed language settings.
        """
        if not isinstance(raw, dict):
            return {}
        parsed: dict[str, LanguageSettings] = {}
        for lang, val in raw.items():
            if not isinstance(lang, str) or not isinstance(val, dict):
                LOGGER.warning('Ignoring invalid language setting entry for %r.', lang)
                continue
            voice_id = val.get('voice_id')
            if not isinstance(voice_id, str) or not voice_id:
                LOGGER.warning('Ignoring language setting %r with missing or invalid voice_id.', lang)
                continue
            engine = val.get('engine', 'standard')
            if not isinstance(engine, str):
                engine = 'standard'
            show_transcript = val.get('show_transcript', False)
            if not isinstance(show_transcript, bool):
                show_transcript = False
            parsed[lang] = LanguageSettings(
                voice_id=voice_id,
                engine=engine,
                show_transcript=show_transcript,
            )
        return parsed

    @staticmethod
    def _parse_aws_settings(raw: dict) -> AWSSettings:
        """
        Parse the AWS settings from the raw configuration.

        Args:
            raw (dict): The raw AWS settings data.

        Returns:
            AWSSettings: The parsed AWS settings.
        """
        return AWSSettings(
            region=raw.get('region', 'eu-central-1'),
            source_language=raw.get('source_language', 'de-DE'),
            show_source_transcript=raw.get('show_source_transcript', True),
            target_languages=ConfigManager._parse_language_settings(raw.get('target_languages', {})),
        )

    @staticmethod
    def _parse_google_settings(raw: dict) -> GoogleSettings:
        """
        Parse the Google settings from the raw configuration.

        Args:
            raw (dict): The raw Google settings data.

        Returns:
            GoogleSettings: The parsed Google settings.
        """

        endpointing = raw.get('endpointing_sensitivity', 'short')
        if endpointing not in GOOGLE_ENDPOINTING_SENSITIVITIES:
            endpointing = 'short'

        region = raw.get('region', 'eu')
        if region not in GOOGLE_STT_REGIONS:
            region = 'eu'

        return GoogleSettings(
            credentials_path=raw.get('credentials_path', ''),
            source_language=raw.get('source_language', 'de-DE'),
            show_source_transcript=raw.get('show_source_transcript', False),
            target_languages=ConfigManager._parse_language_settings(raw.get('target_languages', {})),
            endpointing_sensitivity=endpointing,
            region=region,
        )

    @staticmethod
    def _parse_segmentation_settings(raw: dict) -> SegmentationSettings:
        """Parse the provider independent segmentation settings, falling back to defaults for invalid values."""
        defaults = SegmentationSettings()

        def number(key: str, default: float, value_range: tuple[float, float], cast: type) -> float:
            minimum, maximum = value_range
            value = raw.get(key, default)
            if isinstance(value, bool):
                return default
            try:
                parsed = cast(value)
            except TypeError, ValueError:
                LOGGER.warning('Ignoring invalid segmentation value %r for %r.', value, key)
                return default
            return min(max(parsed, minimum), maximum)

        use_interim = raw.get('use_interim_segmentation', defaults.use_interim_segmentation)
        min_words = int(number('min_segment_words', defaults.min_segment_words, MIN_SEGMENT_WORDS_RANGE, int))
        max_words = int(number('max_segment_words', defaults.max_segment_words, MAX_SEGMENT_WORDS_RANGE, int))
        return SegmentationSettings(
            use_interim_segmentation=use_interim,
            min_segment_words=min_words,
            max_segment_words=max(max_words, min_words + SEGMENT_WORDS_MIN_GAP),
            max_speaking_rate=number('max_speaking_rate', defaults.max_speaking_rate, MAX_SPEAKING_RATE_RANGE, float),
            max_backlog_s=number('max_backlog_s', defaults.max_backlog_s, MAX_BACKLOG_S_RANGE, float),
        )

    @staticmethod
    def _parse_translator_settings(raw: dict) -> TranslatorSettings:
        """
        Parse the translator settings from the raw configuration.

        Args:
            raw (dict): The raw translator settings data.

        Returns:
            TranslatorSettings: The parsed translator settings.
        """
        translator = raw.get('translator', Provider.AWS)
        if translator not in set(Provider):
            LOGGER.warning('Ignoring unknown translator %r.', translator)
            translator = Provider.GOOGLE
        return TranslatorSettings(
            translator=str(translator),
            aws_settings=ConfigManager._parse_aws_settings(raw.get('aws_settings', {})),
            google_settings=ConfigManager._parse_google_settings(raw.get('google_settings', {})),
            segmentation=ConfigManager._parse_segmentation_settings(raw.get('segmentation', {})),
        )
