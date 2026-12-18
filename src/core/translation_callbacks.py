from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class TranslationCallbacks:
    """A dataclass to hold callback functions for translation events."""

    update_source_field: Callable[[str], None]
    # (language, translated text, segment id used to correlate the text with its audio playback)
    update_target_field: Callable[[str, str, Optional[int]], None]
    report_error: Optional[Callable[[str], None]] = None
