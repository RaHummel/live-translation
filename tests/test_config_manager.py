import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import mock_open, patch

from config.config_manager import ConfigManager
from config.model.config_models import (
    AWSSettings,
    InputSettings,
    OutputSettings,
    SegmentationSettings,
    TranslatorSettings,
    UserConfig,
)


class TestConfigManager(unittest.TestCase):
    def setUp(self):
        self.mock_config_path = Path('/tmp/fake_config.json')
        self.patcher = patch('config.config_manager.ConfigManager._get_config_path', return_value=self.mock_config_path)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_load_config_file_not_found(self):
        with patch('builtins.open', side_effect=FileNotFoundError):
            cm = ConfigManager()

        self.assertIsInstance(cm.config, UserConfig)
        self.assertEqual(cm.config.input_settings.input_device, 'default')

    def test_load_config_success(self):
        fake_config = {
            'input_settings': {'input_device': 'mic1'},
            'output_settings': {'output_method': 'speaker', 'speaker_settings': {'output_device': 'speaker1'}},
            'translator_settings': {
                'translator': 'aws',
                'aws_settings': {'region': 'eu-central-1'},
                'google_settings': {'endpointing_sensitivity': 'supershort'},
            },
        }

        with patch('builtins.open', mock_open(read_data=json.dumps(fake_config))):
            cm = ConfigManager()

        self.assertIsInstance(cm.config, UserConfig)
        self.assertEqual(cm.config.input_settings.input_device, 'mic1')
        self.assertEqual(cm.config.translator_settings.aws_settings.region, 'eu-central-1')
        self.assertEqual(cm.config.translator_settings.google_settings.endpointing_sensitivity, 'supershort')

    def test_load_config_from_explicit_path(self):
        cm = ConfigManager.__new__(ConfigManager)
        fake_config = {'input_settings': {'input_device': 'mic2'}}

        with patch('builtins.open', mock_open(read_data=json.dumps(fake_config))) as opened:
            config = cm.load_config('/tmp/other.json')

        opened.assert_called_once_with('/tmp/other.json', 'r', encoding='utf-8')
        self.assertEqual(config.input_settings.input_device, 'mic2')

    def test_load_config_from_explicit_path_raises_instead_of_defaults(self):
        cm = ConfigManager.__new__(ConfigManager)

        with patch('builtins.open', side_effect=FileNotFoundError), self.assertRaises(FileNotFoundError):
            cm.load_config('/tmp/missing.json')
        with patch('builtins.open', mock_open(read_data='{broken')), self.assertRaises(json.JSONDecodeError):
            cm.load_config('/tmp/broken.json')
        with patch('builtins.open', mock_open(read_data='[]')), self.assertRaises(ValueError):
            cm.load_config('/tmp/list.json')

    def test_store_config(self):
        cm = ConfigManager()
        new_config = cm.config
        new_config.input_settings.input_device = 'new_mic'

        with tempfile.TemporaryDirectory() as directory:
            cm._config_path = Path(directory) / 'config.json'
            cm.store_config(new_config)
            self.assertEqual(json.loads(cm._config_path.read_text())['input_settings']['input_device'], 'new_mic')

    def test_create_user_config_defaults(self):
        config = ConfigManager.create_user_config({})

        self.assertIsInstance(config, UserConfig)
        self.assertIsInstance(config.input_settings, InputSettings)
        self.assertIsInstance(config.output_settings, OutputSettings)
        self.assertIsInstance(config.translator_settings, TranslatorSettings)
        self.assertIsNotNone(config.translator_settings.aws_settings)
        self.assertIsNotNone(config.translator_settings.google_settings)
        self.assertEqual(config.output_settings.speaker_settings.language_channel_mapping, {})

    def test_legacy_input_channels_are_normalized_to_mono_with_warning(self):
        for channels in (2, 8, 0, None, True, '2'):
            with self.subTest(channels=channels), self.assertLogs('config.config_manager', level='WARNING') as logs:
                config = ConfigManager.create_user_config({'input_settings': {'input_channels': channels}})
                self.assertEqual(config.input_settings.input_channels, 1)
                self.assertEqual(asdict(config)['input_settings']['input_channels'], 1)
                self.assertIn('using mono', logs.output[0])

    def test_mono_input_channels_need_no_migration(self):
        with patch('config.config_manager.LOGGER.warning') as warning:
            config = ConfigManager.create_user_config({'input_settings': {'input_channels': 1}})
        self.assertEqual(config.input_settings.input_channels, 1)
        warning.assert_not_called()

    def test_input_auto_and_legacy_manual_json_round_trip(self):
        for raw, rate in (({}, None), ({'input_sample_rate': None}, None), ({'input_sample_rate': 44100}, 44100)):
            config = ConfigManager.create_user_config({'input_settings': raw})
            restored = ConfigManager.create_user_config(json.loads(json.dumps(asdict(config))))
            self.assertEqual(restored.input_settings.input_sample_rate, rate)
            self.assertIsNone(restored.output_settings.output_sample_rate)

    def test_invalid_manual_input_rate_falls_back_to_automatic_with_warning(self):
        for rate in (True, False, '16000', 16000.0, 0, 7999, 192001):
            with self.subTest(rate=rate), self.assertLogs('config.config_manager', level='WARNING'):
                config = ConfigManager.create_user_config({'input_settings': {'input_sample_rate': rate}})
                self.assertIsNone(config.input_settings.input_sample_rate)

    def test_invalid_stored_rate_does_not_prevent_app_start(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            path.write_text(json.dumps({'input_settings': {'input_sample_rate': 'auto'}}), encoding='utf-8')
            with (
                patch.object(ConfigManager, '_get_config_path', return_value=path),
                self.assertLogs('config.config_manager', level='WARNING'),
            ):
                manager = ConfigManager()
        self.assertIsNone(manager.config.input_settings.input_sample_rate)

    def test_parse_speaker_language_channel_mapping(self):
        config = ConfigManager.create_user_config(
            {
                'output_settings': {
                    'speaker_settings': {
                        'language_channel_mapping': {'de-DE': 1, 'en-US': '2', 'fr-FR': 0, 'it-IT': 'invalid'}
                    }
                }
            }
        )

        self.assertEqual(config.output_settings.speaker_settings.language_channel_mapping, {'de-DE': 1, 'en-US': 2})

    def test_create_user_config_with_provider_settings(self):
        raw = {
            'translator_settings': {
                'translator': 'aws',
                'aws_settings': {
                    'region': 'eu-central-1',
                    'source_language': 'de-DE',
                    'show_source_transcript': False,
                },
                'google_settings': {
                    'credentials_path': '',
                    'source_language': 'de-DE',
                    'show_source_transcript': False,
                    'endpointing_sensitivity': 'short',
                },
            }
        }
        config = ConfigManager.create_user_config(raw)

        self.assertIsInstance(config.translator_settings.aws_settings, AWSSettings)
        self.assertEqual(config.translator_settings.google_settings.endpointing_sensitivity, 'short')

    def test_segmentation_defaults(self):
        config = ConfigManager.create_user_config({})
        self.assertEqual(config.translator_settings.segmentation, SegmentationSettings())

    def test_segmentation_parsing_and_clamping(self):
        raw = {
            'translator_settings': {
                'segmentation': {
                    'use_interim_segmentation': False,
                    'min_segment_words': 6,
                    'max_segment_words': 4,  # below min -> raised to min + 2
                    'max_speaking_rate': 5.0,  # clamped
                    'max_backlog_s': 'invalid',
                }
            }
        }
        segmentation = ConfigManager.create_user_config(raw).translator_settings.segmentation

        self.assertFalse(segmentation.use_interim_segmentation)
        self.assertEqual(segmentation.min_segment_words, 6)
        self.assertEqual(segmentation.max_segment_words, 8)
        self.assertEqual(segmentation.max_speaking_rate, 2.0)
        self.assertEqual(segmentation.max_backlog_s, SegmentationSettings().max_backlog_s)

    def test_segmentation_is_stored_at_translator_level(self):
        config = ConfigManager.create_user_config({'translator_settings': {'segmentation': {'min_segment_words': 4}}})
        stored = asdict(config)['translator_settings']

        self.assertEqual(stored['segmentation']['min_segment_words'], 4)
        self.assertNotIn('segmentation', stored['google_settings'])
        self.assertNotIn('segmentation', stored['aws_settings'])

    def test_webrtc_settings_defaults(self):
        settings = ConfigManager.create_user_config({}).output_settings.webrtc_settings
        self.assertEqual(settings.web_port, 8080)
        self.assertEqual(settings.host_ip, '')

    def test_webrtc_settings_parsing_and_validation(self):
        raw = {'output_settings': {'webrtc_settings': {'web_port': 9000, 'host_ip': ' 192.168.0.5 '}}}
        settings = ConfigManager.create_user_config(raw).output_settings.webrtc_settings
        self.assertEqual(settings.web_port, 9000)
        self.assertEqual(settings.host_ip, '192.168.0.5')

        raw = {'output_settings': {'webrtc_settings': {'web_port': 'x', 'host_ip': 5}}}
        settings = ConfigManager.create_user_config(raw).output_settings.webrtc_settings
        self.assertEqual(settings.web_port, 8080)
        self.assertEqual(settings.host_ip, '')

    def test_webrtc_hostname_is_normalized(self):
        raw = {'output_settings': {'webrtc_settings': {'hostname': ' http://Translation.LAN:8080/ '}}}
        settings = ConfigManager.create_user_config(raw).output_settings.webrtc_settings
        self.assertEqual(settings.hostname, 'translation.lan')

        raw = {'output_settings': {'webrtc_settings': {'hostname': 'not a host!'}}}
        settings = ConfigManager.create_user_config(raw).output_settings.webrtc_settings
        self.assertEqual(settings.hostname, '')

    def test_theme_is_loaded_and_validated(self):
        self.assertEqual(ConfigManager.create_user_config({}).theme, 'light')
        self.assertEqual(ConfigManager.create_user_config({'theme': 'dark'}).theme, 'dark')
        self.assertEqual(ConfigManager.create_user_config({'theme': 'neon'}).theme, 'light')

    def test_webrtc_settings_are_stored(self):
        raw = {'output_settings': {'output_method': 'webrtc', 'webrtc_settings': {'web_port': 9001}}}
        stored = asdict(ConfigManager.create_user_config(raw))['output_settings']
        self.assertEqual(stored['webrtc_settings']['web_port'], 9001)
        self.assertEqual(stored['output_method'], 'webrtc')

    def test_parse_language_settings_ignores_malformed_entries(self):
        raw = {
            'translator_settings': {
                'aws_settings': {
                    'target_languages': {
                        'en-US': {'voice_id': 'Justin', 'engine': 'neural', 'show_transcript': True},
                        'broken-no-voice': {'engine': 'standard'},
                        'broken-type': 'not-a-dict',
                    }
                }
            }
        }
        langs = ConfigManager.create_user_config(raw).translator_settings.aws_settings.target_languages
        self.assertEqual(list(langs.keys()), ['en-US'])
        self.assertEqual(langs['en-US'].voice_id, 'Justin')
