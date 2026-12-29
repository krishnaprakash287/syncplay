# Canonical internal PCM format decoded by ffmpeg
MASTER_SAMPLE_RATE = 48000  # Native rate for most Bluetooth A2DP, WASAPI, HDMI & DACs
MASTER_CHANNELS = 2         # Stereo
BYTES_PER_SAMPLE = 4        # float32 (pcm_f32le)

CHUNK_FRAMES = 1024         # ~21.3 ms per chunk at 48 kHz
CHUNK_BYTES = CHUNK_FRAMES * MASTER_CHANNELS * BYTES_PER_SAMPLE

# Sliding history retained so faster wired/speaker devices can delay to match Bluetooth
HISTORY_SECONDS = 5.0
MAX_HISTORY_CHUNKS = int((HISTORY_SECONDS * MASTER_SAMPLE_RATE) / CHUNK_FRAMES) + 10
DEFAULT_PREBUFFER_CHUNKS = 8  # ~170 ms prebuffer before releasing all outputs together

MAX_DELAY_MS = 1000
SEARCH_LIMIT = 20
QUEUE_LIMIT = 15