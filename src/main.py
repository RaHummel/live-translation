import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtWidgets import QApplication

from config.config_manager import ConfigManager
from config.model.config_models import UserConfig
from core.factory import create_outputs, create_source_output, create_translator, validate_audio_config
from core.translation_runner import TranslationRunner
from gui.main_window import MainWindow
from gui.theme import app_icon
from inputs.microphone import Microphone
from utils.audio_sample_rates import resolve_automatic_sample_rates


def get_log_file_path() -> Path:
    """Get a fixed OS-specific log file path and ensure the log directory exists."""
    return ConfigManager.get_log_dir() / 'live-translation.log'


def configure_logging(verbose: bool = False) -> None:
    """
    Configure logging for the application.

    Args:
        verbose: If True, set log level to DEBUG. Otherwise, set to INFO.
    """
    log_level = logging.DEBUG if verbose else logging.INFO

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        get_log_file_path(),
        maxBytes=1_048_576,
        backupCount=5,
        encoding='utf-8',
    )
    file_handler.setFormatter(formatter)

    # Replace existing handlers to avoid duplicates when app restarts in-process.
    root_logger.handlers.clear()
    root_logger.addHandler(stream_handler)
    root_logger.addHandler(file_handler)

    # Reduce verbosity of noisy third-party libraries
    if verbose:
        logging.getLogger('botocore').setLevel(logging.INFO)
        logging.getLogger('urllib3.connectionpool').setLevel(logging.INFO)


def run_cli_mode(arguments, usr_config: UserConfig):
    """
    Executes the main logic of the translation service in CLI mode.
    This function encapsulates the existing CLI code.

    Args:
        arguments: Parsed command-line arguments.
        usr_config (UserConfig): User configuration object.
    """
    LOGGER = logging.getLogger(__name__)
    LOGGER.info('Starting Translation Service in CLI mode...')

    usr_config = resolve_automatic_sample_rates(usr_config)

    # Override config with CLI arguments if provided
    provider_settings = usr_config.translator_settings.provider_settings()
    if arguments.source_lang and provider_settings is not None:
        provider_settings.source_language = arguments.source_lang

    configured_languages = provider_settings.target_languages if provider_settings is not None else {}

    # Target languages: CLI takes precedence over config, but must exist in the config (voice settings).
    target_langs = arguments.target_lang or list(configured_languages)
    for lang in target_langs:
        if lang not in configured_languages:
            raise ValueError(f'Target language {lang} not found in config')

    original_only = validate_audio_config(usr_config, target_langs)
    sound_input = Microphone(usr_config.input_settings)
    target_language_mapping = {}
    source_output = None
    translation = None
    try:
        translator = None if original_only else create_translator(usr_config)[0]
        if not original_only:
            target_language_mapping = create_outputs(usr_config, target_langs)
        source_output = create_source_output(usr_config)
        translation = TranslationRunner(translator, sound_input, target_language_mapping, source_output)
        translation.run()
        if translation.error is not None:
            raise RuntimeError(translation.error)
    finally:
        LOGGER.info('Translation stopped')
        if translation is None:
            for output in target_language_mapping.values():
                output.stop_audio_stream()
            if source_output is not None:
                source_output.stop_audio_stream()


def run_gui_mode(conf_manager: ConfigManager):
    """
    Starts the graphical user interface.

    Args:
        conf_manager (ConfigManager): The configuration manager instance.
    """
    LOGGER = logging.getLogger(__name__)
    LOGGER.info('Starting Translation Service in GUI mode...')
    if sys.platform == 'win32':
        # Own AppUserModelID so Windows shows our icon in the taskbar instead of python's.
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('RaHummel.LiveTranslation')
    app = QApplication(sys.argv)
    icon = app_icon()
    if icon is not None:
        app.setWindowIcon(icon)
    window = MainWindow(conf_manager)
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Translation service script.')

    parser.add_argument(
        '--no-gui',
        action='store_true',
        help='Run the application in command-line interface (CLI) mode without a graphical user interface.',
    )
    parser.add_argument('-sl', '--source_lang', help='Source language (e.g. de-DE)')
    parser.add_argument(
        '-tl',
        '--target_lang',
        nargs='+',
        help='Target language(s) (e.g. en-US ru-RU)',
    )
    parser.add_argument('-v', '--verbose', action='store_true', help='Enable verbose logging')

    args = parser.parse_args()

    configure_logging(verbose=args.verbose)

    config_manager = ConfigManager()

    if args.no_gui:
        run_cli_mode(args, config_manager.config)
    else:
        run_gui_mode(config_manager)
