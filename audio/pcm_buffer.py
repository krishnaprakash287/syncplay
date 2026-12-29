from collections import deque
import threading
import numpy as np


class SharedPCMBuffer:
    def __init__(self, max_chunks: int) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._chunks: deque[np.ndarray] = deque()
        self._first_id = 0
        self._next_id = 0
        self._max_chunks = max_chunks
        self._eof = False
        self._generation = 0

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def reset(self) -> int:
        with self._cond:
            self._chunks.clear()
            self._first_id = 0
            self._next_id = 0
            self._eof = False
            self._generation += 1
            gen = self._generation
            self._cond.notify_all()
            return gen

    def push(self, chunk: np.ndarray) -> None:
        with self._cond:
            self._chunks.append(chunk)
            self._next_id += 1
            while len(self._chunks) > self._max_chunks:
                self._chunks.popleft()
                self._first_id += 1
            self._cond.notify_all()

    def mark_eof(self) -> None:
        with self._cond:
            self._eof = True
            self._cond.notify_all()

    def latest_id(self) -> int:
        with self._lock:
            return self._next_id - 1

    def read(
        self, chunk_id: int, expected_gen: int, timeout: float = 0.05
    ) -> tuple[str, np.ndarray | None, int]:
        """Returns (status, chunk_or_none, info):
        - ("OK", ndarray, generation)
        - ("WAIT", None, generation)
        - ("TOO_OLD", None, first_available_id)
        - ("RESET", None, new_generation)
        - ("EOF", None, generation)
        """
        with self._cond:
            if (
                self._generation == expected_gen
                and chunk_id >= self._next_id
                and not self._eof
            ):
                self._cond.wait(timeout=timeout)

            if self._generation != expected_gen:
                return "RESET", None, self._generation

            if chunk_id < self._first_id:
                return "TOO_OLD", None, self._first_id

            if chunk_id < self._next_id:
                return "OK", self._chunks[chunk_id - self._first_id], self._generation

            if self._eof:
                return "EOF", None, self._generation

            return "WAIT", None, self._generation