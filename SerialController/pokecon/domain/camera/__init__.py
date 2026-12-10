"""Camera capture subsystem (config, I/O, frame mailbox, thread & process backends)."""

from pokecon.domain.camera.camera_process import CameraController, CameraQueue
from pokecon.domain.camera.camera_thread import Camera
from pokecon.domain.camera.capture_config import (
    BASE_DIR,
    CAPTURE_DIR,
    CAPTURE_SIZE,
    FACE_COUNT,
    PROCESS_JOIN_TIMEOUT,
    READ_FAILURE_FLOOR_S,
    RELEASE_RETRY_TOTAL_S,
    SHARED_MEMORY_NAME,
    THREAD_JOIN_TIMEOUT,
    THREAD_RELEASE_TIMEOUT,
    CaptureDeviceReadback,
    frame_shape,
)
from pokecon.domain.camera.frame_mailbox import FrameSnapshot, LatestFrame
from pokecon.domain.camera.image_io import imread, imwrite, save_capture

__all__ = [
    "BASE_DIR",
    "CAPTURE_DIR",
    "CAPTURE_SIZE",
    "FACE_COUNT",
    "PROCESS_JOIN_TIMEOUT",
    "READ_FAILURE_FLOOR_S",
    "RELEASE_RETRY_TOTAL_S",
    "SHARED_MEMORY_NAME",
    "THREAD_JOIN_TIMEOUT",
    "THREAD_RELEASE_TIMEOUT",
    "Camera",
    "CameraController",
    "CameraQueue",
    "CaptureDeviceReadback",
    "FrameSnapshot",
    "LatestFrame",
    "frame_shape",
    "imread",
    "imwrite",
    "save_capture",
]
