"""General application constants."""

import sys
from enum import StrEnum

INPUT_CHANNELS = 1  # Mono is sufficient for translation and seems to work best
INPUT_SAMPLE_RATE = 16000
INPUT_RATE_CANDIDATES = (16000, 48000, 24000, 44100, 32000, 22050, 12000, 8000)
OPUS_INPUT_RATES = (8000, 12000, 16000, 24000, 48000)
OUTPUT_SAMPLE_RATE = 16000
OUTPUT_RATE_CANDIDATES = (24000, 48000, 44100, 22050, 16000, 8000)
AWS_PCM_SAMPLE_RATES = (8000, 16000)
GOOGLE_WEBRTC_SAMPLE_RATE = 24000
AWS_WEBRTC_SAMPLE_RATE = 16000
CHUNK_LEN = 1024

# Allowed ranges (inclusive) for advanced settings, shared by the config parser and the GUI.
INPUT_SAMPLE_RATE_RANGE = (8000, 192000)
OUTPUT_SAMPLE_RATE_RANGE = (8000, 192000)
# Google v2 ExplicitDecodingConfig and AWS StartStreamTranscription accept these rates.
STT_SAMPLE_RATE_RANGE = (8000, 48000)
CHUNK_LEN_RANGE = (256, 4096)
MIN_SEGMENT_WORDS_RANGE = (1, 50)
MAX_SEGMENT_WORDS_RANGE = (3, 100)
SEGMENT_WORDS_MIN_GAP = 2  # max_segment_words >= min_segment_words + gap
MAX_SPEAKING_RATE_RANGE = (1.0, 2.0)
MAX_BACKLOG_S_RANGE = (1.5, 60.0)


class Provider(StrEnum):
    """Supported translation providers (values are used in the config file)."""

    AWS = 'aws'
    GOOGLE = 'google'


class OutputMethod(StrEnum):
    """Supported audio output methods (values are used in the config file)."""

    SPEAKER = 'speaker'
    MUMBLE = 'mumble'
    WEBRTC = 'webrtc'


OUTPUT = [method.value for method in OutputMethod]
SOURCE_AUDIO_CHANNEL = 'original'
SOURCE_AUDIO_MAX_BUFFER_S = 0.15

THEMES = ('light', 'dark')

MURMUR_BINARY = 'mumble-server.exe' if sys.platform == 'win32' else 'murmurd'
MUMBLE_DEFAULT_PORT = 64738
# Username suffix used by AI translator clients (e.g. "en_ai_translator").
MUMBLE_TRANSLATOR_USERNAME_SUFFIX = 'ai_translator'
# Access token AI translator clients present when connecting
MUMBLE_TRANSLATOR_TOKEN = 'live-translation-ai-translator'

# WebRTC output (MediaMTX media server + built-in web UI)
MEDIAMTX_BINARY = 'mediamtx.exe' if sys.platform == 'win32' else 'mediamtx'
# RTSP is only used internally (app -> MediaMTX) and bound to localhost.
MEDIAMTX_RTSP_PORT = 8554
# WHEP/HTTP endpoint of MediaMTX, bound to localhost and proxied through the web UI server.
MEDIAMTX_WEBRTC_PORT = 8889
# UDP port used for WebRTC media (ICE). Must be reachable from the LAN.
MEDIAMTX_ICE_UDP_PORT = 8189
# Port of the built-in web UI (listeners open this in their browser). Must be reachable from the LAN.
WEB_UI_DEFAULT_PORT = 8080
