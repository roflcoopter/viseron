"""go2rtc constants."""

import os
from typing import Final

COMPONENT: Final = "go2rtc"

ENV_GO2RTC_CONFIG: Final = "VISERON_GO2RTC_CONFIG"
GO2RTC_CONFIG = os.getenv(ENV_GO2RTC_CONFIG, "/tmp/go2rtc.yaml")

# CONFIG_SCHEMA constants
DESC_COMPONENT = (
    "go2rtc configuration. See the "
    "<a href='https://github.com/AlexxIT/go2rtc'>go2rtc documentation</a> "
    "for more information on available options."
)
