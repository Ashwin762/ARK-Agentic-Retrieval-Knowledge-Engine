"""
ARK's Windows tray assistant (M11): push-to-talk hotkey -> local STT ->
the existing Agent Runtime (over the backend's loopback Agent API, the same
endpoints the web UI uses) -> local TTS. This package never calls a tool
or the Execution Boundary itself; every action goes through the backend's
Permission Engine / Approval Manager / Execution Boundary unchanged.
"""
