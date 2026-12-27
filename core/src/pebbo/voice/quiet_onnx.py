"""Import this before anything that loads ONNX Runtime.

Its events for the tracing of Windows can only be switched off once the library is there. So it is loaded here
first and silenced at once, before Pipecat loads it for the turn models and opens one.
"""

from pebbo.runtime import disable_onnxruntime_telemetry

disable_onnxruntime_telemetry()
