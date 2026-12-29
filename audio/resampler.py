import numpy as np


class StreamResampler:
    """Phase-continuous linear resampler with dynamic clock-drift trim."""

    def __init__(self, in_rate: int, out_rate: int, out_channels: int) -> None:
        self.in_rate = in_rate
        self.out_rate = out_rate
        self.out_channels = out_channels
        self.ratio = in_rate / out_rate
        self._phase = 1.0
        self._prev_frame: np.ndarray | None = None

    def reset(self) -> None:
        self._phase = 1.0
        self._prev_frame = None

    def process(self, chunk: np.ndarray, rate_trim: float = 1.0) -> np.ndarray:
        """chunk shape: (N, 2) float32 -> output shape: (M, out_channels) float32."""
        if chunk.shape[0] == 0:
            return np.empty((0, self.out_channels), dtype=np.float32)

        if self.out_channels == 1:
            data = chunk.mean(axis=1, keepdims=True)
        else:
            data = chunk

        # Bypass interpolation only when sample rates match, trim is neutral,
        # and there is no fractional phase state left from prior trimming.
        if (
            self.in_rate == self.out_rate
            and abs(rate_trim - 1.0) < 1e-7
            and self._prev_frame is None
        ):
            return np.ascontiguousarray(data, dtype=np.float32)

        ratio = (self.in_rate / self.out_rate) * rate_trim

        if self._prev_frame is None:
            self._prev_frame = data[0:1]
            self._phase = 1.0

        buf = np.vstack((self._prev_frame, data))
        n_frames = data.shape[0]
        max_pos = float(n_frames)

        num_out = int(np.ceil((max_pos - self._phase) / ratio))
        if num_out <= 0:
            self._phase = max(0.0, self._phase - max_pos)
            self._prev_frame = data[-1:]
            return np.empty((0, self.out_channels), dtype=np.float32)

        pos = self._phase + np.arange(num_out, dtype=np.float64) * ratio
        pos = pos[pos < max_pos]
        if pos.size == 0:
            self._phase = max(0.0, self._phase - max_pos)
            self._prev_frame = data[-1:]
            return np.empty((0, self.out_channels), dtype=np.float32)

        idx = np.clip(np.floor(pos).astype(np.int64), 0, n_frames - 1)
        frac = (pos - idx)[:, None].astype(np.float32)
        out = buf[idx] * (1.0 - frac) + buf[idx + 1] * frac

        self._phase = max(0.0, float(pos[-1] + ratio - max_pos))
        self._prev_frame = data[-1:]
        return np.ascontiguousarray(out, dtype=np.float32)