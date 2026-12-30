"""Runs object detection on an NPU using Teflon.

This script is spawned as a subprocess by the teflon component.
It loads the model using Mesa's Teflon delegate and sends the results back to the main
process using BaseManager queues.

The reason for running it in a separate shell and not using multiprocessing is that
tflite_runtime is only installed for Python 3.9 and the main process is running a newer
version of Python.
"""

import argparse
import logging
import sys

import numpy as np
import tflite_runtime.interpreter as tflite

from manager import connect

LOGGER = logging.getLogger(__name__)

DELEGATE_PATH = "/usr/lib/teflon/libteflon.so"


def make_interpreter(model: str) -> tflite.Interpreter:
    """Load the model onto the NPU."""
    LOGGER.info("Compiling model for the NPU, this can take over a minute")
    interpreter = tflite.Interpreter(
        model_path=model,
        experimental_delegates=[tflite.load_delegate(DELEGATE_PATH)],
    )
    interpreter.allocate_tensors()
    return interpreter


def detect(
    interpreter: tflite.Interpreter, frame: np.ndarray
) -> list[tuple[int, float, list[float]]]:
    """Return the class, score and relative box of all detected objects.

    The outputs are those of the TFLite_Detection_PostProcess operation.
    """
    interpreter.set_tensor(
        interpreter.get_input_details()[0]["index"], np.expand_dims(frame, axis=0)
    )
    interpreter.invoke()
    boxes, classes, scores, count = (
        interpreter.get_tensor(output["index"])[0]
        for output in interpreter.get_output_details()
    )
    return [
        (int(classes[i]), float(scores[i]), boxes[i].tolist())
        for i in range(int(count))
    ]


def setup_logger() -> None:
    """Log to stdout without any formatting.

    Viserons main log formatter takes care of the format in the main process.
    """
    logging.basicConfig(
        stream=sys.stdout, level=logging.DEBUG, format="%(levelname)s %(message)s"
    )


def get_parser() -> argparse.ArgumentParser:
    """Get parser for script."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--manager-port", help="Port for the Manager", required=True)
    parser.add_argument(
        "--manager-authkey", help="Password for the Manager", required=True
    )
    parser.add_argument("--model", help="Path to model", required=True)
    return parser


def main() -> None:
    """Run Teflon in a Python 3.9 subprocess."""
    args = get_parser().parse_args()
    setup_logger()
    process_queue, output_queue = connect(
        "127.0.0.1", int(args.manager_port), args.manager_authkey
    )

    try:
        interpreter = make_interpreter(args.model)
    except Exception:  # pylint: disable=broad-except
        LOGGER.exception(
            "Failed to load Teflon, "
            "make sure that /dev/dri is available in the container"
        )
        output_queue.put({"model_res": None})
        sys.exit(1)

    _, height, width, _ = interpreter.get_input_details()[0]["shape"].tolist()
    output_queue.put({"model_res": (width, height)})

    while True:
        job = process_queue.get()
        job["result"] = detect(interpreter, job.pop("frame"))
        output_queue.put(job)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        LOGGER.debug("Teflon subprocess interrupted by user")
        sys.exit(0)
