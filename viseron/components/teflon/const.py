"""Constants for the Teflon component."""

from typing import Final

COMPONENT: Final = "teflon"

# Teflon compiles the model for the NPU each time it is loaded, which can take more
# than a minute
INIT_TIMEOUT = 180

# CONFIG_SCHEMA constants
CONFIG_OBJECT_DETECTOR: Final = "object_detector"

DESC_COMPONENT = "Teflon configuration."
DESC_OBJECT_DETECTOR = "Object detector domain config."

# OBJECT_DETECTOR_SCHEMA constants
CONFIG_MODEL_PATH = "model_path"
CONFIG_LABEL_PATH = "label_path"

DEFAULT_MODEL_PATH = "/detectors/models/edgetpu/mobiledet_cpu_model.tflite"
DEFAULT_LABEL_PATH = "/detectors/models/edgetpu/labels.txt"

DESC_MODEL_PATH = "Path to a quantized Tensorflow Lite model."
DESC_LABEL_PATH = (
    "Path to the file containing labels for the model, with one label per line."
)
